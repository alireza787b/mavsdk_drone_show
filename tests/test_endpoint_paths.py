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
