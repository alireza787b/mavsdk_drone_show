"""Exercise approved leader reads without an SDK, aircraft or flight commands."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import aiohttp
from aiohttp import web
import pytest
from yarl import URL

from smart_swarm_src.leader_transport import LeaderStateSupervisor
from src.drone_api_routes import DRONE_SWARM_STATE_ROUTE, DRONE_WS_SWARM_STATE_ROUTE
from src.endpoint_paths import EndpointPaths
from tests.test_fleet_telemetry_paths import BACKUP, PREFERRED, policy as approval
from tests.test_leader_transport import policy, stop, until


TARGET = (17, 1, PREFERRED)


def motion(sequence, *, address=PREFERRED, node='enrolled-1', boot='running-1'):
    return {'hw_id': 1, 'node_uuid': node, 'runtime_mode': 'real', 'process_boot_id': boot,
            'sequence': sequence, 'address': address, 'global_position_timestamp_ms': sequence}


class LoopbackClient:
    """Use actual HTTP/WS bytes on loopback with two simulated destination IPs."""

    def __init__(self, client):
        self.client = client

    def _address(self, url):
        requested = URL(url)
        return requested.with_host('127.0.0.1'), {'X-Requested-Path': requested.host}

    def get(self, url, **options):
        local, headers = self._address(url)
        return self.client.get(local, headers=headers, **options)

    def ws_connect(self, url, **options):
        local, headers = self._address(url)
        return self.client.ws_connect(local, headers=headers, **options)


@pytest.mark.asyncio
async def test_loopback_preferred_loss_and_recovery_preserve_same_target_and_backup_stream():
    preferred_online, block_preferred_read, reject_backup = True, False, False
    primary_probe, release = asyncio.Event(), asyncio.Event()
    http, ws, samples = [], [], []
    sequence = 0

    def next_state(address):
        nonlocal sequence
        sequence += 1
        node = 'other-board' if address == BACKUP and reject_backup else 'enrolled-1'
        return motion(sequence, address=address, node=node)

    async def read(request):
        address = request.headers['X-Requested-Path']
        http.append(address)
        if address == PREFERRED:
            if not preferred_online:
                raise web.HTTPServiceUnavailable()
            if block_preferred_read:
                primary_probe.set()
                await release.wait()
        return web.json_response(next_state(address))

    async def stream(request):
        address = request.headers['X-Requested-Path']
        ws.append(address)
        if address == PREFERRED and not preferred_online:
            raise web.HTTPServiceUnavailable()
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        try:
            while not websocket.closed and (address == BACKUP or preferred_online):
                if address == BACKUP and reject_backup:
                    await websocket.pong()
                await websocket.send_json(next_state(address))
                await asyncio.sleep(.008)
        except ConnectionResetError:
            pass
        return websocket

    def accept(data, source):
        if samples and data['sequence'] <= samples[-1][0]['sequence']:
            return False
        samples.append((data, source))
        return True

    server = web.Application()
    server.router.add_get(DRONE_SWARM_STATE_ROUTE, read)
    server.router.add_get(DRONE_WS_SWARM_STATE_ROUTE, stream)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    port = runner.addresses[0][1]
    try:
        async with aiohttp.ClientSession() as client:
            supervisor = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), accept,
                policy(port=port, request_timeout=.12, sample_idle_timeout=.12),
                client=LoopbackClient(client), endpoint_policy=lambda _: approval())
            task = asyncio.create_task(supervisor.run())
            try:
                await until(lambda: any(source == 'ws' for _, source in samples))
                baseline = len(http)
                await asyncio.sleep(.045)
                assert len(http) == baseline and BACKUP not in http + ws
                reject_backup = True
                preferred_online = False
                await until(lambda: BACKUP in http and BACKUP in ws)
                assert all(data['address'] == PREFERRED for data, _ in samples)
                reject_backup = False
                await until(lambda: any(data['address'] == BACKUP and source == 'ws' for data, source in samples))
                preferred_online = True
                block_preferred_read = True
                await until(primary_probe.is_set)
                backup_reads = http.count(BACKUP)
                sample_count = len(samples)
                await until(lambda: len(samples) >= sample_count + 3)
                assert http.count(BACKUP) == backup_reads
                assert all(data['address'] == BACKUP and source == 'ws' for data, source in samples[sample_count:])
                release.set()
                await until(lambda: any(data['address'] == PREFERRED and source == 'http-fallback'
                                        for data, source in samples[sample_count:]))
                await until(lambda: samples[-1][0]['address'] == PREFERRED and samples[-1][1] == 'ws')
                assert supervisor.current_target() == TARGET
                assert all(data['node_uuid'] == 'enrolled-1' for data, _ in samples)
                assert all(a[0]['sequence'] < b[0]['sequence'] for a, b in zip(samples, samples[1:]))
            finally:
                release.set()
                await stop(task)
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_healthy_preferred_http_ignores_unsupported_ws_upgrade():
    reads, applied = [], []

    class Client:
        async def ws_connect(self, *_args, **_kwargs):
            raise aiohttp.ClientConnectionError('state stream unavailable')

        @asynccontextmanager
        async def get(self, url, **_kwargs):
            reads.append(URL(url).host)

            async def decode():
                return motion(len(reads))

            yield SimpleNamespace(status=200, json=decode, raise_for_status=lambda: None)

    supervisor = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(),
        lambda data, _: applied.append(data) or True, policy(), client=Client(), endpoint_policy=lambda _: approval())
    task = asyncio.create_task(supervisor.run())
    try:
        await until(lambda: len(applied) >= 8)
    finally:
        await stop(task)
    assert set(reads) == {PREFERRED}


@pytest.mark.asyncio
@pytest.mark.parametrize('invalidate', ['deadline', 'target', 'approval'])
async def test_decoded_read_must_survive_deadline_and_current_owner_fences(invalidate):
    applied = []
    target, approved = TARGET, approval()

    def invalidate_owner():
        nonlocal target, approved
        if invalidate == 'target':
            target = (TARGET[0] + 1, *TARGET[1:])
        elif invalidate == 'approval':
            approved = approval('c', '192.0.2.3')

    class Client:
        @asynccontextmanager
        async def get(self, _url, **_kwargs):
            async def decode():
                if invalidate == 'deadline':
                    try:
                        await asyncio.sleep(10)
                    except asyncio.CancelledError:
                        await asyncio.sleep(.04)
                else:
                    invalidate_owner()
                return motion(1)

            yield SimpleNamespace(status=200, json=decode, raise_for_status=lambda: None)

    supervisor = LeaderStateSupervisor(lambda: target, asyncio.Event(),
        lambda data, _: applied.append(data) or True, policy(), client=Client(), endpoint_policy=lambda _: approved)
    with pytest.raises(ValueError):
        await supervisor._read_paths(TARGET, EndpointPaths(approved), recovering=False)
    assert not applied


def test_native_boot_and_identity_are_shared_across_paths_without_admitting_retired_process():
    approved = approval()
    applied = []
    supervisor = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), lambda data, _: applied.append(data) or True,
                                       policy(), endpoint_policy=lambda _: approved)
    paths = EndpointPaths(approved)
    assert supervisor._offer(TARGET, motion(1), 'ws', paths, PREFERRED)
    assert not supervisor._offer(TARGET, {**motion(2), 'runtime_mode': 'sitl'}, 'ws', paths, BACKUP)
    assert not supervisor._offer(TARGET, {**motion(2), 'hw_id': 2}, 'ws', paths, BACKUP)
    assert not supervisor._offer(TARGET, {**motion(2), 'process_boot_id': None}, 'ws', paths, BACKUP)
    assert supervisor._offer(TARGET, motion(3, boot='running-2'), 'ws', paths, BACKUP)
    assert not supervisor._offer(TARGET, motion(4), 'ws', paths, PREFERRED)
    assert [sample['sequence'] for sample in applied] == [1, 3]
    assert paths.active_address == BACKUP


async def test_stalled_preferred_motion_yields_to_backup_without_probing_on_normal_duplicates():
    paths = EndpointPaths(approval())
    reads, applied = [], []

    async def read(address, *_):
        reads.append(address)
        return motion(1 if address == PREFERRED else 2, address=address)

    def accept(data, _):
        if applied and data['sequence'] <= applied[-1]:
            return False
        applied.append(data['sequence'])
        return True

    owner = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), accept, policy(), endpoint_policy=lambda _: approval())
    owner._read_approved = read
    await owner._read_paths(TARGET, paths, False)
    await owner._read_paths(TARGET, paths, False)
    assert reads == [PREFERRED, PREFERRED]
    await asyncio.sleep(owner.policy.sample_idle_timeout + .01)
    await owner._read_paths(TARGET, paths, False)
    assert reads == [PREFERRED, PREFERRED, PREFERRED, BACKUP]
    assert applied == [1, 2] and paths.active_address == BACKUP


async def test_preferred_failure_after_success_admits_first_backup_stream_without_redial_loop():
    from tests.test_leader_transport import Client, Socket, message
    accepted, dialled = [], []
    primary, backup = Socket(), Socket()
    primary.messages.put_nowait(message(motion(1)))
    primary.messages.put_nowait(SimpleNamespace(type=aiohttp.WSMsgType.CLOSED))
    backup.messages.put_nowait(message(motion(2, address=BACKUP)))

    async def connect(url):
        dialled.append(URL(url).host)
        if len(dialled) > 2:
            await asyncio.Event().wait()
        return primary if dialled[-1] == PREFERRED else backup

    owner = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), lambda data, _: accepted.append(data['address']) or True,
        policy(http_enabled=False), client=Client(connect), endpoint_policy=lambda _: approval())
    task = asyncio.create_task(owner.run())
    try:
        await until(lambda: len(accepted) == 2 or len(dialled) > 2)
        assert accepted == dialled == [PREFERRED, BACKUP]
    finally:
        await stop(task)


async def test_backup_stream_survives_one_good_preferred_probe_and_failed_recovery():
    import time
    from src.endpoint_paths import EndpointUnavailable
    paths = EndpointPaths(approval())
    observed = []
    owner = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), lambda data, _: True, policy(),
        endpoint_policy=lambda _: approval(), observe=observed.append)
    owner._stream_address = BACKUP
    assert owner._offer(TARGET, motion(1, address=BACKUP), 'ws', paths, BACKUP)
    results = iter([motion(2), None, motion(4), motion(6)])

    async def read(*_):
        data = next(results)
        if data is None:
            raise EndpointUnavailable('intermittent preferred')
        return data

    owner._read_approved = read
    for i in range(4):
        paths.preferred_retry_at = time.monotonic() - .01
        if i == 1:
            with pytest.raises(EndpointUnavailable):
                await owner._read_paths(TARGET, paths, True)
        else:
            await owner._read_paths(TARGET, paths, True)
        if i < 3:
            assert paths.active_address == BACKUP and paths.preferred_retry_at > time.monotonic()
            assert observed == ['path_backup']
    assert paths.active_address == PREFERRED and observed == ['path_backup', 'path_preferred']


@pytest.mark.asyncio
async def test_unconfirmed_preferred_probe_cannot_apply_motion_or_change_boot():
    import time
    paths = EndpointPaths(approval())
    applied = []
    owner = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(),
        lambda data, _: applied.append(data) or True, policy(), endpoint_policy=lambda _: approval(),
        validate_sample=lambda data: data.get('valid') is True)
    owner._stream_address = BACKUP
    assert owner._offer(TARGET, motion(1, address=BACKUP), 'ws', paths, BACKUP)
    response = {**motion(2, boot='new-process'), 'valid': True}
    async def read(*_):
        return response
    owner._read_approved = read
    paths.preferred_retry_at = time.monotonic() - .01
    await owner._read_paths(TARGET, paths, recovering=True)
    assert len(applied) == 1
    assert owner._serving_boot == 'running-1'
    assert not owner._retired_boots
    assert paths.active_address == BACKUP
    # An advancing but invalid probe cannot complete the recovery window.
    response.update(global_position_timestamp_ms=3, valid=False)
    paths.preferred_retry_at = time.monotonic() - .01
    await owner._read_paths(TARGET, paths, recovering=True)
    assert len(applied) == 1 and owner._serving_boot == 'running-1'
    assert paths.active_address == BACKUP
