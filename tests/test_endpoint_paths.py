"""Transport choice cannot extend deadlines, retirements or mutation authority."""
import asyncio
import time

import pytest

from src.endpoint_paths import EndpointChanged, EndpointPaths, EndpointUnavailable, matches_payload, verified_read
from src.enrollment_endpoints import ControlPolicy


def policy():
    return ControlPolicy(hw_id='1', node_uuid='node-1', runtime_mode='sitl', incarnation='b' * 64,
                         revision='a' * 64, primary_ip='192.0.2.1', backup_ip='10.1.1.1')


async def test_failed_preferred_uses_backup_and_does_not_probe_every_sample():
    paths = EndpointPaths(policy())
    called = []

    async def read(address, remaining):
        called.append(address)
        if address == paths.policy.primary_ip:
            raise EndpointUnavailable('preferred unavailable')
        return {'value': 1}

    for _ in range(3):
        address, data = await verified_read(paths, read, deadline=time.monotonic() + 1,
                                          current=lambda _: True, recheck_after=10)
        assert address == paths.policy.backup_ip and data == {'value': 1}
    assert called == [paths.policy.primary_ip] + [paths.policy.backup_ip] * 3


async def test_revoked_approval_rejects_a_late_success():
    paths = EndpointPaths(policy())
    current = True

    async def read(address, remaining):
        nonlocal current
        current = False
        return {'value': 1}

    with pytest.raises(EndpointChanged):
        await verified_read(paths, read, deadline=time.monotonic() + 1,
                            current=lambda _: current, recheck_after=10)
    assert paths.active_address is None


async def test_two_unresponsive_paths_share_the_absolute_deadline():
    paths = EndpointPaths(policy())
    started = time.monotonic()

    async def blocked(address, remaining):
        await asyncio.Event().wait()

    with pytest.raises(EndpointUnavailable):
        await verified_read(paths, blocked, deadline=started + .08,
                            current=lambda _: True, recheck_after=10)
    assert time.monotonic() - started < .18


async def test_access_denial_does_not_try_another_address():
    paths = EndpointPaths(policy())
    called = []

    async def read(address, remaining):
        called.append(address)
        raise PermissionError('denied')

    with pytest.raises(PermissionError):
        await verified_read(paths, read, deadline=time.monotonic() + 1,
                            current=lambda _: True, recheck_after=10)
    assert called == [paths.policy.primary_ip]


def test_wrong_board_or_unidentified_process_cannot_supply_a_verified_payload():
    expected = policy()
    payload = {'hw_id': 1, 'node_uuid': 'node-1', 'runtime_mode': 'sitl', 'process_boot_id': 'boot-1'}
    assert matches_payload(expected, payload)
    assert not matches_payload(expected, {**payload, 'node_uuid': 'node-2'})
    assert not matches_payload(expected, {**payload, 'hw_id': True})
    assert not matches_payload(expected, {**payload, 'process_boot_id': None})


def test_recovery_requires_spaced_advancing_probes_and_resets_after_duplicate_or_failure():
    paths = EndpointPaths(policy())
    primary, backup = paths.candidates()
    paths.accepted(backup, 1, recheck_after=2)
    assert not paths.confirm_preferred((100, 1), 3, recheck_after=2)
    assert not paths.confirm_preferred((101, 2), 4, recheck_after=2)
    assert not paths.confirm_preferred((100, 1), 5, recheck_after=2)
    assert not paths.confirm_preferred((102, 3), 7, recheck_after=2)
    paths.failed(primary, 9, recheck_after=2)
    assert not paths.confirm_preferred((103, 4), 11, recheck_after=2)
    assert paths.confirm_preferred((104, 5), 13, recheck_after=2)
    assert paths.active_address == backup and paths.last_accepted_at == 1


async def test_recurring_reader_keeps_slow_healthy_preferred_without_contacting_bad_backup():
    paths = EndpointPaths(policy())
    primary, backup = paths.candidates()
    calls = []

    async def read(address, remaining):
        calls.append(address)
        if address == backup:
            raise EndpointUnavailable('unreachable backup')
        await asyncio.sleep(.07)
        return 'advancing'

    def admit(address, data):
        assert data == 'advancing'
        paths.accepted(address, time.monotonic(), recheck_after=2)
        return True

    for _ in range(2):
        await verified_read(paths, read, deadline=time.monotonic() + .1,
                            current=lambda _: True, recheck_after=2, admit=admit)
    assert calls == [primary, primary]


async def test_recurring_reader_rotates_after_silence_without_extending_request_or_overlapping():
    paths = EndpointPaths(policy())
    primary, backup = paths.candidates()
    silent = {primary}
    calls = []
    pending = set()

    async def read(address, remaining):
        assert not pending
        calls.append(address)
        pending.add(address)
        try:
            if address in silent:
                await asyncio.Event().wait()
            return 'advancing'
        finally:
            pending.remove(address)

    def admit(address, data):
        paths.accepted(address, time.monotonic(), recheck_after=2)
        return True

    async def poll():
        return await verified_read(paths, read, deadline=time.monotonic() + .06,
                                   current=lambda _: True, recheck_after=2, admit=admit)

    for blocked, healthy in ((primary, backup), (backup, primary)):
        silent = {blocked}
        calls.clear()
        with pytest.raises(EndpointUnavailable):
            await poll()
        assert calls == [blocked] and not pending
        assert (await poll())[0] == healthy
        assert calls == [blocked, healthy] and not pending


async def test_generic_identity_probe_still_reserves_time_for_alternate():
    paths = EndpointPaths(policy())
    primary, backup = paths.candidates()
    attempts = []

    async def read(address, remaining):
        attempts.append((address, remaining))
        if address == primary:
            await asyncio.Event().wait()
        return 'verified'

    address, _ = await verified_read(paths, read, deadline=time.monotonic() + .1,
                                     current=lambda _: True, recheck_after=2)
    assert address == backup and [item[0] for item in attempts] == [primary, backup]
    assert attempts[0][1] <= .05


async def test_stop_during_read_completion_cannot_leave_the_poll_loop_running():
    paths = EndpointPaths(policy())

    async def read(address, remaining):
        asyncio.get_running_loop().call_soon(poll.cancel)
        return 'last sample'

    async def poll_once():
        await verified_read(paths, read, deadline=time.monotonic() + 1,
                            current=lambda _: True, recheck_after=2)
        await asyncio.Event().wait()

    poll = asyncio.create_task(poll_once())
    try:
        done, _ = await asyncio.wait([poll], timeout=1)
        assert poll in done and poll.cancelled()
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)
