"""Deterministic full-window and make-before-break application handover."""
import asyncio
from types import SimpleNamespace

import aiohttp
import pytest

import smart_swarm_src.leader_transport as transport
from smart_swarm_src.path_quality import motion_frame_key
from src.endpoint_paths import EndpointPaths
from src.enrollment_endpoints import ControlPolicy


def sample(stamp):
    return dict(hw_id='1', node_uuid='node', runtime_mode='sitl', process_boot_id='boot',
                global_position_timestamp_ms=stamp, attitude_timestamp_ms=stamp)


@pytest.mark.asyncio
@pytest.mark.parametrize('candidate_fails', [False, True])
async def test_window_timeout_compares_and_only_accepted_candidate_can_replace_incumbent(monkeypatch, candidate_fails):
    clock = [10.]
    monkeypatch.setattr(transport, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    policy = ControlPolicy(hw_id='1', node_uuid='node', runtime_mode='sitl',
                           primary_ip='192.0.2.1', backup_ip='192.0.2.2', revision='1'*64, incarnation='a'*64)
    paths = EndpointPaths(policy, active_address=policy.primary_ip)
    events, offered = [], []
    class Socket:
        index = 0
        closed = False
        async def receive(self):
            self.index += 1
            if self.index <= 7:
                clock[0] = 10.2 + (self.index-1)*.4
                return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, json=lambda: sample(self.index))
            if self.index == 8:
                clock[0] = 13.
                raise asyncio.TimeoutError
            clock[0] = 13.1
            assert supervisor._stream_address == policy.primary_ip
            assert paths.requested_address is None  # incumbent is still retained
            if candidate_fails:
                raise aiohttp.ClientConnectionError('candidate disappeared')
            return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, json=lambda: sample(8))
        async def close(self):
            self.closed = True
    socket = Socket()
    client = SimpleNamespace(ws_connect=lambda *a, **k: asyncio.sleep(0, result=socket))
    def apply(data, _source):
        offered.append(data)
        assert not socket.closed
        # Simulate the independent incumbent watcher accepting the handover.
        supervisor._stream_address = policy.backup_ip
        return True
    supervisor = transport.LeaderStateSupervisor(lambda: (1, '1', policy.primary_ip), asyncio.Event(),
        apply, transport.LeaderTransportPolicy(7070, .3, 1, .1, 1.5, .25, 2),
        client=client, observe=lambda reason: events.append(reason),
        endpoint_policy=lambda _: policy, validate_sample=lambda _: True, follower_id=2)
    supervisor._stream_address = policy.primary_ip
    supervisor._arrivals['primary'] = {motion_frame_key(sample(i)): 10.3+(i-1)*.4 for i in range(1,8)}
    await supervisor._observe_candidate(supervisor.current_target(), paths)
    assert 'path_quality_qualified' in events
    assert bool(offered) is not candidate_fails
    assert paths.active_address == (policy.primary_ip if candidate_fails else policy.backup_ip)
    assert socket.closed


def test_stagger_uses_consumer_identity_not_shared_leader():
    values = []
    for follower in range(2, 102):
        s = transport.LeaderStateSupervisor(lambda: (1, '1', 'leader'), asyncio.Event(),
            lambda *a: True, None, follower_id=follower)
        values.append(s._probe_stagger())
    assert len(set(values)) == 100
    assert min(values) >= 0 and max(values) < 30


@pytest.mark.asyncio
async def test_healthy_elective_backup_is_not_undone_by_preferred_http_probe():
    policy = ControlPolicy(hw_id='1', node_uuid='node', runtime_mode='sitl',
        primary_ip='192.0.2.1', backup_ip='192.0.2.2', revision='1'*64, incarnation='a'*64)
    async def forbidden(*args):
        raise AssertionError('equivalent quality evidence is required')
    supervisor = transport.LeaderStateSupervisor(lambda: (1, '1', policy.primary_ip), asyncio.Event(),
        lambda *a: True, transport.LeaderTransportPolicy(7070, .3, 1, .1, 1.5, .25, 2),
        endpoint_policy=lambda _: policy)
    supervisor._elective_address = policy.backup_ip
    supervisor._stream_address = policy.backup_ip
    supervisor._read_approved = forbidden
    await supervisor._read_paths(supervisor.current_target(), EndpointPaths(policy), recovering=True)
