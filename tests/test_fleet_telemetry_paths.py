import asyncio

import httpx
import pytest

from fleet_telemetry import FleetTelemetryPoller, _PeerState
from src.enrollment_endpoints import ControlPolicy
from tests.test_fleet_telemetry import StateSocket, no_stream, params, stop, until


PREFERRED = '192.0.2.1'
BACKUP = '192.0.2.2'
TARGET = {'hw_id': '1', 'ip': PREFERRED}


def policy(revision='a', backup=BACKUP):
    return ControlPolicy(hw_id='1', node_uuid='enrolled-1', runtime_mode='real',
                         incarnation='b' * 64, revision=revision * 64, primary_ip=PREFERRED, backup_ip=backup)


def state(timestamp, *, node='enrolled-1', boot='running-1', marker=None):
    return {'hw_id': '1', 'node_uuid': node, 'runtime_mode': 'real', 'process_boot_id': boot,
            'update_time': timestamp, 'marker': marker}


async def test_approved_http_fallback_keeps_configured_address_and_only_publishes_verified_useful_state(monkeypatch):
    outcomes, calls = [], []
    selected = policy()
    monkeypatch.setattr('fleet_telemetry.random.uniform', lambda *_: 1)
    replies = iter([state(100, node='other-board'), state(101), state(100, marker='delayed'),
                    state(102), state(103, boot='running-2'), state(104, boot='running-1', marker='retired')])

    async def request(req):
        calls.append(req.url.host)
        if req.url.host == PREFERRED:
            raise httpx.ConnectError('preferred unavailable')
        try:
            return httpx.Response(200, json=next(replies))
        except StopIteration:
            raise httpx.ReadTimeout('no new sample') from None

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        owner = FleetTelemetryPoller(params(), lambda: [TARGET], lambda drone, data, error: outcomes.append((drone, data)),
                                    policy_lookup=lambda *_: selected, client=client, ws_connect=no_stream)
        assert list(owner.current()) == [('1', PREFERRED, selected.revision)]
        task = asyncio.create_task(owner.run())
        try:
            await until(lambda: calls.count(BACKUP) >= 6)
        finally:
            await stop(task)
    accepted = [(drone, row) for drone, row in outcomes if row]
    assert [row['update_time'] for _, row in accepted] == [101, 102, 103]
    assert all(drone['ip'] == PREFERRED and row['connection']['path'] == 'backup'
               and row['connection']['address'] == BACKUP and row['connection']['revision'] == selected.revision
               and row['connection']['observed_at_ms'] > 0 for drone, row in accepted)
    # A rejected backup sample may check the other path immediately. The next
    # poll from a useful backup must start at that backup, before any recheck.
    assert calls[:4] == [PREFERRED, BACKUP, BACKUP, BACKUP]


async def test_retiring_stream_during_handshake_closes_the_socket():
    socket = StateSocket()

    async def connect(*_args, **_kwargs):
        worker.cancel()
        return socket

    owner = FleetTelemetryPoller(params(), lambda: [TARGET], lambda *_: None, ws_connect=connect)
    key = next(iter(owner.current()))
    worker = asyncio.create_task(owner._stream_worker(key, TARGET, _PeerState()))
    try:
        done, _ = await asyncio.wait({worker}, timeout=1)
        assert worker in done and worker.cancelled()
        assert socket.closed
    finally:
        await stop(worker)


async def test_approval_change_cancels_and_fences_old_reply():
    original = policy()
    current = original
    new_backup = '192.0.2.3'
    entered, finish = asyncio.Event(), asyncio.Event()
    observed = []

    async def request(req):
        if req.url.host == PREFERRED:
            raise httpx.ConnectError('preferred unavailable')
        if req.url.host == BACKUP:
            entered.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                pass  # Model a response delivered while cancellation is being reconciled.
            return httpx.Response(200, json=state(101, marker='old approval'))
        return httpx.Response(200, json=state(102, marker='current approval'))

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        owner = FleetTelemetryPoller(params(), lambda: [TARGET], lambda _, data, error: observed.append(data),
                                    policy_lookup=lambda *_: current, client=client, ws_connect=no_stream)
        task = asyncio.create_task(owner.run())
        try:
            await until(entered.is_set)
            current = policy('c', new_backup)
            finish.set()
            await until(lambda: any(row and row['marker'] == 'current approval' for row in observed))
        finally:
            await stop(task)
    assert all(row['marker'] == 'current approval' and row['connection']['revision'] == current.revision
               for row in observed if row)


async def test_primary_access_denial_does_not_activate_the_backup():
    hosts, outcomes = [], []

    async def request(req):
        hosts.append(req.url.host)
        return httpx.Response(403)

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        owner = FleetTelemetryPoller(params(), lambda: [TARGET], lambda _, data, error: outcomes.append((data, error)),
                                    policy_lookup=lambda *_: policy(), client=client, ws_connect=no_stream)
        task = asyncio.create_task(owner.run())
        try:
            await until(lambda: len(outcomes) >= 2)
        finally:
            await stop(task)
    assert hosts == [PREFERRED] * len(outcomes)
    assert all(data is None and '403' in error for data, error in outcomes)


async def test_worker_validates_only_its_indexed_target_after_one_fleet_snapshot():
    approved = policy()
    sampled = []
    lookups = []
    snapshots = []
    sweeps = []

    class IndexedTargets(dict):
        def items(self):
            sweeps.append(True)
            return super().items()

    targets = IndexedTargets({str(i): {'hw_id': str(i), 'ip': f'node-{i}'} for i in range(2, 102)})
    targets['1'] = TARGET

    def policy_lookup(hw_id, ip):
        lookups.append(hw_id)
        assert (hw_id, ip) == ('1', PREFERRED)
        return approved

    def snapshot():
        snapshots.append(True)
        return {'1': approved}

    def fetch(req):
        assert req.url.host == PREFERRED
        return httpx.Response(200, json=state(100))

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
        owner = FleetTelemetryPoller(params(), lambda: targets, lambda _, data, error: sampled.append(data),
                                    policy_lookup=policy_lookup, policy_snapshot=snapshot,
                                    client=client, ws_connect=no_stream)
        targets_in_sweep = owner.current()
        key = ('1', PREFERRED, approved.revision)
        assert len(targets_in_sweep) == 101 and key in targets_in_sweep
        task = asyncio.create_task(owner._worker(key, targets_in_sweep[key]))
        try:
            await until(lambda: bool(sampled))
        finally:
            await stop(task)
    assert snapshots == sweeps == [True] and lookups and set(lookups) == {'1'}
    assert sampled[0]['connection']['path'] == 'preferred'


async def test_backup_stream_keeps_publishing_during_preferred_recovery_probe(monkeypatch):
    backup_stream, preferred_stream = StateSocket(), StateSocket()
    samples, reads, dialled = [], [], []
    permit_probe, probe_started, release = False, asyncio.Event(), asyncio.Event()
    recovery_samples = []
    settings = params()
    settings.GCS_TELEMETRY_WS_IDLE_TIMEOUT_SEC = .5
    original_delay = FleetTelemetryPoller._retry_delay
    monkeypatch.setattr(FleetTelemetryPoller, '_retry_delay',
                        lambda self, failures, **kwargs: min(.03, original_delay(self, failures, **kwargs)))

    async def ws_connect(url, **_):
        host = httpx.URL(url).host
        dialled.append(host)
        if host == PREFERRED and not release.is_set():
            raise OSError('preferred stream unavailable')
        return backup_stream if host == BACKUP else preferred_stream

    async def request(req):
        reads.append(req.url.host)
        if req.url.host == BACKUP:
            return httpx.Response(200, json=state(100, marker='backup http'))
        if not permit_probe:
            raise httpx.ConnectError('preferred unavailable')
        probe_started.set()
        await release.wait()
        recovery_samples.append(103 if not recovery_samples else 104)
        return httpx.Response(200, json=state(recovery_samples[-1], marker='preferred recovered'))

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        owner = FleetTelemetryPoller(settings, lambda: [TARGET], lambda _, data, error: samples.append(data),
                                    policy_lookup=lambda *_: policy(), client=client, ws_connect=ws_connect)
        task = asyncio.create_task(owner.run())
        try:
            await backup_stream.messages.put(state(101, marker='backup stream'))
            await until(lambda: any(row and row['marker'] == 'backup stream' for row in samples))
            before = reads.count(BACKUP)
            permit_probe = True
            await until(probe_started.is_set)
            await backup_stream.messages.put(state(102, marker='backup stream during probe'))
            await until(lambda: any(row and row['marker'] == 'backup stream during probe' for row in samples))
            assert not backup_stream.closed and reads.count(BACKUP) == before
            release.set()
            await until(lambda: any(row and row['marker'] == 'preferred recovered' for row in samples))
            assert next(row['update_time'] for row in samples if row and row['marker'] == 'preferred recovered') == 104
            await backup_stream.messages.put(state(105, marker='old backup stream'))
            await until(lambda: backup_stream.closed and dialled[-1] == PREFERRED)
            await preferred_stream.messages.put(state(106, marker='preferred stream'))
            await until(lambda: any(row and row['marker'] == 'preferred stream' for row in samples))
        finally:
            await stop(task)
    accepted = {row['marker']: row['connection']['path'] for row in samples if row}
    assert accepted['backup stream during probe'] == 'backup'
    assert accepted['preferred recovered'] == accepted['preferred stream'] == 'preferred'
    assert 'old backup stream' not in accepted


async def test_http_frozen_preferred_telemetry_eventually_uses_advancing_backup_without_duplicate_fanout():
    hosts, accepted = [], []
    settings = params()
    settings.GCS_TELEMETRY_WS_IDLE_TIMEOUT_SEC = .05

    async def request(req):
        hosts.append(req.url.host)
        return httpx.Response(200, json=state(100 if req.url.host == PREFERRED else 101))

    async with httpx.AsyncClient(transport=httpx.MockTransport(request)) as client:
        owner = FleetTelemetryPoller(settings, lambda: [TARGET], lambda _, data, error: accepted.append(data) if data else None,
                                    policy_lookup=lambda *_: policy(), client=client, ws_connect=no_stream)
        task = asyncio.create_task(owner.run())
        try:
            await until(lambda: len(accepted) == 2 or len(hosts) > 14)
        finally:
            await stop(task)
    assert hosts[:2] == [PREFERRED, PREFERRED]
    assert [row['connection']['path'] for row in accepted] == ['preferred', 'backup']
    assert hosts.count(BACKUP) == 1
