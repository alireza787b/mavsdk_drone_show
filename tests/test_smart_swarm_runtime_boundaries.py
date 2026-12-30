"""Focused integration tests for Smart Swarm's runtime safety boundaries."""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import types
from contextlib import asynccontextmanager
from unittest.mock import Mock
from unittest.mock import AsyncMock

import pytest
from smart_swarm_src.control_authority import ControlAuthority
from smart_swarm_src.assignment_recovery import LocalRecoveryOverride


REPO_ROOT = Path(__file__).resolve().parents[1]
SIGNAL_HARNESS = REPO_ROOT / "tests" / "helpers" / "smart_swarm_signal_harness.py"


def test_server_path_follows_installed_checkout_not_home(swarm_runtime, monkeypatch, tmp_path):
    checkout = tmp_path / 'custom-installation' / 'software'
    monkeypatch.setattr(swarm_runtime, '__file__', str(checkout / 'smart_swarm.py'))
    monkeypatch.setenv('HOME', str(tmp_path / 'operator-home'))
    assert swarm_runtime.get_mavsdk_server_path() == str(checkout / 'mavsdk_server')


@pytest.mark.asyncio
async def test_native_leader_reader_receives_numeric_closed_ledger_identity(swarm_runtime, monkeypatch):
    runtime = swarm_runtime
    looked_up = []
    def native_policy(hw_id):
        assert type(hw_id) is int
        looked_up.append(hw_id)
        return None
    class Supervisor:
        def __init__(self, *args, endpoint_policy, **kwargs):
            assert endpoint_policy('1') is None
        async def run(self):
            return None
    monkeypatch.setattr(runtime, 'NATIVE_CONTEXT', types.SimpleNamespace(peer_endpoint_policy=native_policy))
    monkeypatch.setattr(runtime, 'LeaderStateSupervisor', Supervisor)
    await runtime.update_leader_state()
    assert looked_up == [1]


@pytest.mark.asyncio
async def test_formation_installs_reference_before_starting_new_follower(swarm_runtime, monkeypatch):
    runtime = swarm_runtime
    target = [{'hw_id': 1, 'follow': 0},
              {'hw_id': 2, 'follow': 1, 'offset_x': 12, 'offset_y': -3, 'offset_z': 2, 'frame': 'body'}]

    class Subscription:
        def __init__(self, *_args, **_kwargs):
            pass
        @asynccontextmanager
        async def run(self):
            yield self
        async def updates(self):
            yield target

    monkeypatch.setattr(runtime, 'FormationSubscription', Subscription)
    monkeypatch.setattr(runtime, 'HW_ID', 2)
    monkeypatch.setattr(runtime, 'DRONE_CONFIG', {'2': {'ip': 'node2'}})
    monkeypatch.setattr(runtime, 'SWARM_CONFIG', {})
    monkeypatch.setattr(runtime, 'IS_LEADER', True)
    monkeypatch.setattr(runtime, 'LEADER_FAILOVER_IN_PROGRESS', False)
    monkeypatch.setattr(runtime, 'RECOVERY_OVERRIDE', LocalRecoveryOverride())
    monkeypatch.setattr(runtime, 'OFFSETS', {'x': 1, 'y': 0, 'z': 0})
    monkeypatch.setattr(runtime, 'FRAME', 'ned')
    publish = Mock()
    monkeypatch.setattr(runtime, 'publish_runtime_assignment', publish)

    async def become_follower(*_args):
        assert runtime.OFFSETS == {'x': 12, 'y': -3, 'z': 2}
        assert runtime.FRAME == 'body'
        publish.assert_not_called()
        await asyncio.sleep(0)
        runtime.IS_LEADER = False
        runtime.LEADER_HW_ID = '1'
        return True

    monkeypatch.setattr(runtime, 'transition_to_follower_mode', become_follower)
    await runtime.update_swarm_config_periodically(object())
    publish.assert_called_once_with()


@pytest.mark.asyncio
async def test_subscription_preserves_local_recovery_override(swarm_runtime, monkeypatch):
    runtime = swarm_runtime
    target = runtime.parse_swarm_entries(runtime.normalize_topology([
        {'hw_id': 1, 'follow': 0}, {'hw_id': 2, 'follow': 1, 'offset_x': 6}]))
    recovery = LocalRecoveryOverride()
    recovery.remember(target['2'], {**target['2'], 'follow': 0})
    class Subscription:
        def __init__(self, *_args, **_kwargs):
            pass
        @asynccontextmanager
        async def run(self):
            yield self
        async def updates(self):
            yield list(target.values())
    monkeypatch.setattr(runtime, 'FormationSubscription', Subscription)
    monkeypatch.setattr(runtime, 'HW_ID', 2)
    monkeypatch.setattr(runtime, 'DRONE_CONFIG', {'2': {"ip": "node2"}})
    monkeypatch.setattr(runtime, 'SWARM_CONFIG', {})
    monkeypatch.setattr(runtime, 'RECOVERY_OVERRIDE', recovery)
    monkeypatch.setattr(runtime, 'LEADER_FAILOVER_IN_PROGRESS', False)
    monkeypatch.setattr(runtime, 'IS_LEADER', True)
    monkeypatch.setattr(runtime, 'OFFSETS', {'x': 6, 'y': 0, 'z': 0})
    monkeypatch.setattr(runtime, 'FRAME', 'ned')
    monkeypatch.setattr(runtime, 'publish_runtime_assignment', Mock())
    transition = AsyncMock()
    monkeypatch.setattr(runtime, 'transition_to_follower_mode', transition)
    await runtime.update_swarm_config_periodically(object())
    transition.assert_not_awaited()
    assert runtime.SWARM_CONFIG['2']['follow'] == 0


def test_portable_shaping_values_reach_the_actual_follower_factory(swarm_runtime, monkeypatch):
    runtime = swarm_runtime
    from src.settings.swarm_policy import resolve_swarm_settings
    from src.settings.env_registry import load_env_registry
    proposed = {'LEADER_VELOCITY_FEEDFORWARD': 0, 'MAX_YAW_RATE_DEG_S': 20,
        'CAPTURE_HORIZONTAL_M': 3, 'CAPTURE_VERTICAL_M': 2, 'CAPTURE_STABLE_SEC': 2,
        'TRACKING_HORIZONTAL_M': 8, 'TRACKING_VERTICAL_M': 4,
        'POSITION_DEADBAND_M': 0, 'VERTICAL_DEADBAND_M': 0,
        'POSITION_FILTER_TIME_CONSTANT_SEC': 0.5, 'POSITION_SOFTENING_M': 5,
        'VERTICAL_SOFTENING_M': 3}
    values = resolve_swarm_settings({'MDS_SMART_SWARM_' + key: value for key, value in proposed.items()})
    registry = load_env_registry()
    for suffix in proposed:
        key = 'MDS_SMART_SWARM_' + suffix
        monkeypatch.setattr(runtime.Params, registry.require(key).params_attribute, float(values[key]))
    controller = runtime._build_follower_motion_controller(0)
    assert controller.leader_velocity_feedforward == 0
    assert controller.max_yaw_rate_deg_s == 20
    assert controller.position_deadband_m == controller.vertical_deadband_m == 0
    assert controller.position_filter_time_constant_s == 0.5
    assert controller.position_softening_m == 5
    assert controller.vertical_softening_m == 3
    guard = controller.formation_guard
    assert (guard.capture_horizontal_m, guard.capture_vertical_m, guard.capture_stable_sec) == (3, 2, 2)
    assert (guard.tracking_horizontal_m, guard.tracking_vertical_m) == (8, 4)
    assert guard.evaluate((3, 0, 0), (0, 0, 0), now_s=0).status == 'settling'
    assert guard.evaluate((3, 0, 0), (0, 0, 0), now_s=2).status == 'tracking'
    assert guard.evaluate((7, 0, 0), (0, 0, 0), now_s=3).status == 'tracking'


@pytest.fixture(scope="module")
def swarm_runtime():
    """Import the runtime with light doubles for optional node dependencies."""

    module_names = (
        "smart_swarm",
        "psutil",
        "tenacity",
    )
    saved_modules = {name: sys.modules.get(name) for name in module_names}

    psutil_stub = types.ModuleType("psutil")
    tenacity_stub = types.ModuleType("tenacity")
    tenacity_stub.retry = lambda *_args, **_kwargs: lambda function: function
    tenacity_stub.stop_after_attempt = lambda *_args, **_kwargs: object()
    tenacity_stub.wait_fixed = lambda *_args, **_kwargs: object()

    sys.modules["psutil"] = psutil_stub
    sys.modules["tenacity"] = tenacity_stub
    sys.modules.pop("smart_swarm", None)

    runtime = importlib.import_module("smart_swarm")
    try:
        yield runtime
    finally:
        for name, previous in saved_modules.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


@pytest.fixture(autouse=True)
def reset_swarm_runtime_state(swarm_runtime, monkeypatch):
    """Keep module globals and timing policy isolated between boundary tests."""

    swarm_runtime.LEADER_STATE.clear()
    swarm_runtime.LEADER_HW_ID = "1"
    swarm_runtime.REFERENCE_POS = {
        "latitude": 47.397742,
        "longitude": 8.545594,
        "altitude": 488.0,
    }
    swarm_runtime.LAST_LEADER_SAMPLE_REJECTION_CODE = None
    swarm_runtime.IS_LEADER = False
    swarm_runtime.OWN_STATE.clear()
    swarm_runtime.FOLLOWER_TASKS.clear()
    monkeypatch.setattr(swarm_runtime, 'CONTROL_AUTHORITY', None)
    monkeypatch.setattr(swarm_runtime, 'RECOVERY_ENTRY_DEADLINE', None)
    monkeypatch.setattr(swarm_runtime, 'RECOVERY_ENTRY_VERSION', None)
    monkeypatch.setattr(swarm_runtime, 'RUNTIME_PHASE', 'ready')
    monkeypatch.setattr(
        swarm_runtime.Params,
        "SMART_SWARM_USE_LOCAL_NED_WHEN_VALID",
        False,
    )
    yield
    swarm_runtime.FOLLOWER_TASKS.clear()


@pytest.fixture
async def reporting_aircraft(swarm_runtime, monkeypatch):
    mode = ["OFFBOARD"]
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.expect("OFFBOARD")
    authority.accept_offboard_request()
    authority.update_mode(mode[0], leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)

    async def heartbeat():
        while True:
            authority.update_mode(mode[0], leader=False)
            await asyncio.sleep(0.001)

    task = asyncio.create_task(heartbeat())
    try:
        yield authority, mode
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['HOLD', 'RETURN_TO_LAUNCH', 'LAND'])
async def test_shutdown_without_follower_authority_preserves_pilot_mode(swarm_runtime, monkeypatch, mode):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.update_mode(mode, leader=True)
    monkeypatch.setattr(swarm_runtime, 'CONTROL_AUTHORITY', authority)
    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(stop=AsyncMock()),
                                  action=types.SimpleNamespace(hold=AsyncMock()))
    result = await swarm_runtime.execute_failsafe(drone, reason='startup rejected')
    assert result.control_preserved
    drone.offboard.stop.assert_not_awaited()
    drone.action.hold.assert_not_awaited()


@pytest.mark.asyncio
async def test_pilot_takeover_during_zero_seed_prevents_offboard_start(swarm_runtime, monkeypatch):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.update_mode('HOLD', leader=False)
    monkeypatch.setattr(swarm_runtime, 'CONTROL_AUTHORITY', authority)
    async def seed(_value):
        authority.update_mode('RETURN_TO_LAUNCH', leader=False)
    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(set_velocity_body=seed, start=AsyncMock()))
    assert not await swarm_runtime.ensure_offboard_active_for_follower(drone, logging.getLogger(__name__), 'test')
    drone.offboard.start.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [None, "UNKNOWN", "TAKEOFF", "RETURN_TO_LAUNCH", "LAND", "OFFBOARD"])
async def test_follower_requires_fresh_eligible_px4_mode_before_seed_or_start(swarm_runtime, monkeypatch, mode):
    authority = ControlAuthority()
    if mode is not None:
        authority.update_mode(mode, leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(
        set_velocity_body=AsyncMock(), start=AsyncMock(),
    ))

    assert not await swarm_runtime.ensure_offboard_active_for_follower(drone, logging.getLogger(__name__), "test")

    drone.offboard.set_velocity_body.assert_not_awaited()
    drone.offboard.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_mode_that_expires_during_seed_fences_offboard_request(swarm_runtime, monkeypatch, unused_tcp_port):
    monkeypatch.setattr(swarm_runtime.Params, "DEFAULT_GRPC_PORT", unused_tcp_port)
    monkeypatch.setattr(swarm_runtime, "FOLLOWER_MOTION_LEASE", None)
    authority = ControlAuthority()
    authority.update_mode("HOLD", leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    async def seed(_value):
        authority.mode_at -= 5
    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(set_velocity_body=seed, start=AsyncMock()))
    try:
        assert not await swarm_runtime.ensure_offboard_active_for_follower(drone, logging.getLogger(__name__), "test")
        assert authority.never_requested_follower_control()
        drone.offboard.start.assert_not_awaited()
    finally:
        await swarm_runtime.cancel_follower_tasks(logging.getLogger(__name__))


@pytest.mark.asyncio
async def test_follower_handover_waits_for_action_motion_lease(swarm_runtime, monkeypatch, unused_tcp_port, reporting_aircraft):
    from src.mavsdk_server_ownership import MotionControlLease
    monkeypatch.setattr(swarm_runtime.Params, "DEFAULT_GRPC_PORT", unused_tcp_port)
    monkeypatch.setattr(swarm_runtime, 'FOLLOWER_MOTION_LEASE', None)
    borrowed = MotionControlLease.acquire(swarm_runtime.Params.DEFAULT_GRPC_PORT)
    assert borrowed is not None
    authority, mode = reporting_aircraft
    authority.follower_owned = False
    mode[0] = "HOLD"
    authority.update_mode(mode[0], leader=False)
    async def start():
        mode[0] = "OFFBOARD"
    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(
        set_velocity_body=AsyncMock(), start=AsyncMock(side_effect=start)))
    try:
        assert not await swarm_runtime.ensure_offboard_active_for_follower(
            drone, logging.getLogger(__name__), 'role change')
        drone.offboard.set_velocity_body.assert_not_awaited()
        drone.offboard.start.assert_not_awaited()
        borrowed.release()
        assert await swarm_runtime.ensure_offboard_active_for_follower(
            drone, logging.getLogger(__name__), 'role change retry')
        drone.offboard.start.assert_awaited_once()
    finally:
        borrowed.release()
        await swarm_runtime.cancel_follower_tasks(logging.getLogger(__name__))


def _valid_global_sample(now_ms: int) -> dict:
    return {
        "hw_id": 1,
        "position_lat": 47.397742,
        "position_long": 8.545594,
        "position_alt": 498.0,
        "velocity_north": 1.0,
        "velocity_east": -0.5,
        "velocity_down": 0.1,
        "yaw_deg": 25.0,
        "yaw_rate_deg_s": 2.0,
        "attitude_timestamp_ms": now_ms - 100,
        "global_position_valid": True,
        "global_position_timestamp_ms": now_ms - 100,
        "telemetry_timestamp_ms": now_ms - 50,
        "emitted_at_ms": now_ms - 20,
        "stream_seq": 7,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("origin_source", ["px4", "local_api", "unavailable", "stalled_origin", "invalid_origin", "invalid_fallback"])
async def test_follower_start_uses_local_origin_without_reading_leader_home(swarm_runtime, monkeypatch, origin_source):
    runtime = swarm_runtime
    coords = {"latitude": 47.397742, "longitude": 8.545594, "altitude": 488.0}
    origin = AsyncMock(return_value=types.SimpleNamespace(
        latitude_deg=coords["latitude"], longitude_deg=coords["longitude"], altitude_m=coords["altitude"]))
    if origin_source == "stalled_origin":
        async def stall():
            await asyncio.Future()
        origin.side_effect = stall
        monkeypatch.setattr(runtime.Params, "LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC", 0.02)
    elif origin_source == "invalid_origin":
        origin.return_value.altitude_m = float("nan")
    elif origin_source != "px4":
        origin.side_effect = RuntimeError("origin telemetry unavailable")
    drone = types.SimpleNamespace(telemetry=types.SimpleNamespace(get_gps_global_origin=origin))
    fallback = coords if origin_source in {"local_api", "stalled_origin", "invalid_origin"} else None
    if origin_source == "invalid_fallback":
        fallback = dict(coords, latitude=91)
    local_api = Mock(return_value=fallback)
    monkeypatch.setattr(runtime, "fetch_home_position", local_api)
    monkeypatch.setattr(runtime.ConfigLoader, "get_hw_id", lambda: 2)
    monkeypatch.setattr(runtime, "DRONE_CONFIG", {"1": {"ip": "leader.invalid"}, "2": {"ip": "follower.invalid"}})
    monkeypatch.setattr(runtime, "SWARM_CONFIG", {"2": {"follow": 1, "offset_x": 0, "offset_y": 0, "offset_z": 0, "frame": "ned"}})
    monkeypatch.setattr(runtime, "read_config", Mock())
    monkeypatch.setattr(runtime, "read_swarm", Mock())
    monkeypatch.setattr(runtime, "refresh_swarm_config_from_gcs", AsyncMock())
    monkeypatch.setattr(runtime, "publish_runtime_assignment", Mock())
    monkeypatch.setattr(runtime, "start_mavsdk_server", AsyncMock(return_value=Mock()))
    monkeypatch.setattr(runtime, "initialize_drone", AsyncMock(return_value=drone))
    monkeypatch.setattr(runtime, "watch_control_authority", AsyncMock())
    monkeypatch.setattr(runtime.asyncio, "sleep", AsyncMock())

    class StartupObserved(Exception):
        pass

    async def accept_motion(_drone, _logger, reason):
        assert reason == "startup"
        assert runtime.REFERENCE_POS == coords
        assert runtime.apply_leader_state_sample(_valid_global_sample(int(time.time() * 1000)), "ws")
        raise StartupObserved

    monkeypatch.setattr(runtime, "ensure_follower_runtime", accept_motion)
    lifecycle = types.SimpleNamespace()
    with pytest.raises(SystemExit if origin_source in {"unavailable", "invalid_fallback"} else StartupObserved):
        async with asyncio.timeout(1):
            await runtime.run_smart_swarm(lifecycle)
    await lifecycle.authority_task
    if origin_source == "px4":
        local_api.assert_not_called()
    else:
        local_api.assert_called_once_with("127.0.0.1", runtime.Params.drone_api_port, runtime.Params.get_drone_gps_origin_URI)


def test_apply_leader_state_sample_accepts_fresh_authoritative_global_motion(
    swarm_runtime,
    monkeypatch,
):
    now_ms = 1_800_000_000_000
    monkeypatch.setattr(
        swarm_runtime,
        "time",
        types.SimpleNamespace(time=lambda: now_ms / 1000.0, monotonic=lambda: 42.0),
    )

    accepted = swarm_runtime.apply_leader_state_sample(
        _valid_global_sample(now_ms),
        "websocket",
    )

    assert accepted is True
    assert swarm_runtime.LEADER_STATE["source_frame"] == "global_lla_ned"
    # Runtime prediction and freshness share the producer's motion timestamp.
    assert swarm_runtime.LEADER_STATE["update_time"] == pytest.approx(41.9)
    assert swarm_runtime.LEADER_STATE["received_monotonic"] == pytest.approx(42.0)
    assert swarm_runtime.LEADER_STATE["stream_seq"] == 7
    assert swarm_runtime.LEADER_STATE["source_age_sec"] == pytest.approx(0.1)


def test_apply_leader_state_sample_rejects_frozen_motion_timestamp_on_fresh_packet(
    swarm_runtime,
    monkeypatch,
):
    now_ms = 1_800_000_000_000
    clock = {"epoch_ms": now_ms, "monotonic": 42.0}
    monkeypatch.setattr(
        swarm_runtime,
        "time",
        types.SimpleNamespace(
            time=lambda: clock["epoch_ms"] / 1000.0,
            monotonic=lambda: clock["monotonic"],
        ),
    )
    first = _valid_global_sample(now_ms)
    assert swarm_runtime.apply_leader_state_sample(first, "websocket") is True

    clock.update(epoch_ms=now_ms + 100, monotonic=42.1)
    repeated = dict(first)
    repeated.update(
        stream_seq=8,
        telemetry_timestamp_ms=now_ms + 100,
        emitted_at_ms=now_ms + 100,
        position_lat=47.5,
    )

    assert swarm_runtime.apply_leader_state_sample(repeated, "websocket") is False
    assert swarm_runtime.LEADER_STATE["stream_seq"] == 7
    assert swarm_runtime.LEADER_STATE["pos_n"] == pytest.approx(0.0, abs=1e-6)


@pytest.mark.asyncio
async def test_pending_http_reply_cannot_undo_newer_stream_motion_during_handover(
    swarm_runtime, monkeypatch,
):
    from smart_swarm_src.leader_transport import LeaderStateSupervisor, LeaderTransportPolicy

    now_ms = 1_800_000_000_200
    monkeypatch.setattr(swarm_runtime, "time", types.SimpleNamespace(
        time=lambda: now_ms / 1000.0, monotonic=lambda: 42.2))
    started, release, offered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    old_http = _valid_global_sample(now_ms - 200)
    newer_ws = _valid_global_sample(now_ms)
    newer_ws.update(stream_seq=8, position_lat=47.397752)
    accepted = []

    class Client:
        @asynccontextmanager
        async def get(self, *_args, **_kwargs):
            async def json():
                started.set()
                await release.wait()
                return old_http
            yield types.SimpleNamespace(raise_for_status=lambda: None, json=json)

    def apply(sample, source):
        result = swarm_runtime.apply_leader_state_sample(sample, source)
        accepted.append((source, result))
        if source == "http-fallback":
            offered.set()
        return result

    target = (1, "1", "leader")
    policy = LeaderTransportPolicy(port=7070, poll_interval=100, request_timeout=1,
        connect_timeout=1, sample_idle_timeout=0.75, backoff_initial=0.25, backoff_max=2)
    supervisor = LeaderStateSupervisor(lambda: target, asyncio.Event(), apply, policy, client=Client())
    fallback_needed = asyncio.Event()
    fallback_needed.set()
    pending = asyncio.create_task(supervisor._http(target, fallback_needed))
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert supervisor._offer(target, newer_ws, "ws")
        fallback_needed.clear()  # stream became healthy while HTTP was in flight
        latest = dict(swarm_runtime.LEADER_STATE)
        release.set()
        await asyncio.wait_for(offered.wait(), 1)
        assert accepted == [("ws", True), ("http-fallback", False)]
        assert swarm_runtime.LEADER_STATE == latest
        assert swarm_runtime.LEADER_STATE["stream_seq"] == 8
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


def test_new_source_motion_replaces_sample_after_intervening_prediction(
    swarm_runtime,
    monkeypatch,
):
    now_ms = 1_800_000_000_000
    clock = {"epoch_ms": now_ms, "monotonic": 42.0}
    monkeypatch.setattr(
        swarm_runtime,
        "time",
        types.SimpleNamespace(
            time=lambda: clock["epoch_ms"] / 1000.0,
            monotonic=lambda: clock["monotonic"],
        ),
    )
    assert swarm_runtime.apply_leader_state_sample(
        _valid_global_sample(now_ms),
        "websocket",
    )
    swarm_runtime.project_leader_motion(swarm_runtime.LEADER_STATE, now_s=42.1, max_prediction_s=1)

    clock.update(epoch_ms=now_ms + 200, monotonic=42.2)
    newer = _valid_global_sample(now_ms + 200)
    newer.update(stream_seq=8, position_lat=47.397752)

    assert swarm_runtime.apply_leader_state_sample(newer, "websocket")
    assert swarm_runtime.LEADER_STATE['stream_seq'] == 8
    assert swarm_runtime.LEADER_STATE['update_time'] == pytest.approx(42.1)


def test_heading_projection_uses_its_own_source_clock_after_runtime_normalization(
    swarm_runtime, monkeypatch,
):
    now_ms = 1_800_000_000_000
    monkeypatch.setattr(swarm_runtime, 'time', types.SimpleNamespace(
        time=lambda: now_ms / 1000.0, monotonic=lambda: 42.0))
    sample = _valid_global_sample(now_ms)
    sample.update(attitude_timestamp_ms=now_ms - 300, yaw_deg=359.0, yaw_rate_deg_s=20.0)
    assert swarm_runtime.apply_leader_state_sample(sample, 'websocket')
    assert swarm_runtime.LEADER_STATE['update_time'] == pytest.approx(41.9)
    assert swarm_runtime.LEADER_STATE['attitude_update_time'] == pytest.approx(41.7)
    assert swarm_runtime.project_leader_heading(
        swarm_runtime.LEADER_STATE, now_s=42.1, max_prediction_s=1.0,
    ) == pytest.approx(7.0)
    assert swarm_runtime.LEADER_STATE['yaw'] == 359.0


@pytest.mark.parametrize('frame', ['ned', 'body'])
@pytest.mark.parametrize('new_leader', ['1', '3'])
@pytest.mark.parametrize('local_height_bias_m', [0.0, 1.25])
def test_capture_runtime_reconstruction_with_independent_origins_and_local_height_bias(
    swarm_runtime, monkeypatch, frame, new_leader, local_height_bias_m,
):
    import navpy
    from swarm_capture_service import captured_assignments, planned_heights

    # Three physical aircraft, chained parent links and independent headings.
    # Absolute MSL height and each aircraft's EKF origin are deliberately unequal.
    reference = (47.397742, 8.545594, 488.0)
    physical_ned = {'1': (0.0, 0.0, -20.0), '2': (6.0, -2.0, -22.0),
                    '3': (1.0, 5.0, -23.5)}
    positions = {hw: navpy.ned2lla(ned, *reference, latlon_unit='deg', alt_unit='m', model='wgs84')
                 for hw, ned in physical_ned.items()}
    draft = [{'hw_id': '1', 'follow': '0'},
             {'hw_id': '2', 'follow': '1', 'offset_z': 2.0},
             {'hw_id': '3', 'follow': '2', 'offset_z': 1.5}]
    heights = planned_heights(draft)
    headings = {'1': 37.0, '2': 248.0, '3': 115.0}
    common_reference = positions['1']
    observations = {}
    for hw, lla in positions.items():
        north, east, _ = navpy.lla2ned(*lla, *common_reference,
                                      latlon_unit='deg', alt_unit='m', model='wgs84')
        observations[hw] = dict(north_m=float(north), east_m=float(east),
                                planned_up_m=heights[hw], heading_deg=headings[hw])
    candidate = captured_assignments(draft, observations, list(positions), new_leader, frame, 'keep')
    for hw, relative_up in planned_heights(candidate).items():
        assert relative_up == pytest.approx(heights[hw] - heights[new_leader])
    for member in candidate:
        hw, parent = str(member['hw_id']), str(member['follow'])
        if parent == '0':
            continue
        origin = navpy.ned2lla([11.0 * int(hw), -7.0 * int(hw), 4.0 * int(hw)], *reference,
                               latlon_unit='deg', alt_unit='m', model='wgs84')
        monkeypatch.setattr(swarm_runtime, 'REFERENCE_POS', dict(
            latitude=float(origin[0]), longitude=float(origin[1]), altitude=float(origin[2])))
        parent_lla = positions[parent]
        measurement = swarm_runtime.build_leader_measurement_from_sample(dict(
            position_lat=float(parent_lla[0]), position_long=float(parent_lla[1]),
            position_alt=float(parent_lla[2]), velocity_north=0.0, velocity_east=0.0, velocity_down=0.0))
        own = navpy.lla2ned(*positions[hw], *origin, latlon_unit='deg', alt_unit='m', model='wgs84')
        x, y = member['offset_x'], member['offset_y']
        if frame == 'body':
            x, y = swarm_runtime.transform_body_to_nea(x, y, headings[parent])
        target = (measurement['pos_n'] + x, measurement['pos_e'] + y,
                  measurement['pos_d'] - member['offset_z'])
        # Tangent-frame rotations differ by microradians across this local site;
        # allow millimetres, never hide metres of origin/altitude disagreement.
        assert target[:2] == pytest.approx(tuple(own[:2]), abs=0.001)
        # Capture is not an estimator calibration: an inconsistent local height
        # still produces that error, even when captured global geometry is exact.
        reported_own_down = own[2] - local_height_bias_m
        assert target[2] - reported_own_down == pytest.approx(local_height_bias_m, abs=0.001)


def test_capture_keeps_planned_height_instead_of_claiming_zero_vertical_error(
    swarm_runtime, monkeypatch,
):
    import navpy
    from swarm_capture_service import captured_assignments

    origin = (47.397742, 8.545594, 488.0)
    monkeypatch.setattr(swarm_runtime, 'REFERENCE_POS', dict(
        latitude=origin[0], longitude=origin[1], altitude=origin[2]))
    parent = navpy.ned2lla([0.0, 0.0, -20.0], *origin,
                           latlon_unit='deg', alt_unit='m', model='wgs84')
    own = (6.0, 0.0, -24.0)  # Actually 4 m above parent, planned difference is 2 m.
    draft = [{'hw_id': '1', 'follow': '0'}, {'hw_id': '2', 'follow': '1', 'offset_z': 2.0}]
    candidate = captured_assignments(draft, {
        '1': dict(north_m=0.0, east_m=0.0, planned_up_m=0.0),
        '2': dict(north_m=6.0, east_m=0.0, planned_up_m=2.0),
    }, ['1', '2'], '1', 'ned', 'keep')
    leader = swarm_runtime.build_leader_measurement_from_sample(dict(
        position_lat=float(parent[0]), position_long=float(parent[1]), position_alt=float(parent[2]),
        velocity_north=0.0, velocity_east=0.0, velocity_down=0.0))
    follower = next(member for member in candidate if member['hw_id'] == '2')
    target_down = leader['pos_d'] - follower['offset_z']
    assert target_down - own[2] == pytest.approx(2.0, abs=0.001)


@pytest.mark.parametrize(
    ("case", "expected_code"),
    (
        ("wrong_leader", "leader_mismatch"),
        ("invalid_global_position", "global_position_invalid"),
        ("stale_global_position", "source_timestamp_stale"),
    ),
)
def test_apply_leader_state_sample_rejects_untrusted_motion_without_mutating_state(
    swarm_runtime,
    monkeypatch,
    case,
    expected_code,
):
    now_ms = 1_800_000_000_000
    monkeypatch.setattr(
        swarm_runtime,
        "time",
        types.SimpleNamespace(time=lambda: now_ms / 1000.0, monotonic=lambda: 42.0),
    )
    sample = _valid_global_sample(now_ms)
    if case == "wrong_leader":
        sample["hw_id"] = 2
    elif case == "invalid_global_position":
        sample["global_position_valid"] = False
    else:
        sample["global_position_timestamp_ms"] = now_ms - int(
            (float(swarm_runtime.Params.SMART_SWARM_SOURCE_MAX_AGE_SEC) + 0.1) * 1000
        )

    swarm_runtime.LEADER_STATE.update({"sentinel": "unchanged"})
    accepted = swarm_runtime.apply_leader_state_sample(sample, "websocket")

    assert accepted is False
    assert swarm_runtime.LEADER_STATE == {"sentinel": "unchanged"}
    assert swarm_runtime.LAST_LEADER_SAMPLE_REJECTION_CODE == expected_code


def test_leader_motion_confidence_holds_full_until_2_5_then_ramp_to_hard_timeout(
    swarm_runtime,
    monkeypatch,
):
    monkeypatch.setattr(swarm_runtime.Params, "SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC", 2.5)
    monkeypatch.setattr(swarm_runtime.Params, "SMART_SWARM_HARD_STALE_TIMEOUT_SEC", 5.0)

    assert swarm_runtime._leader_motion_confidence(0.75) == pytest.approx(1.0)
    assert swarm_runtime._leader_motion_confidence(2.5) == pytest.approx(1.0)
    assert swarm_runtime._leader_motion_confidence(3.75) == pytest.approx(0.5)
    assert swarm_runtime._leader_motion_confidence(5.0) == pytest.approx(0.0)
    assert swarm_runtime._leader_motion_confidence(10.0) == pytest.approx(0.0)


def test_yaw_rate_fallback_uses_attitude_clock_and_wraps_heading(swarm_runtime):
    swarm_runtime.LEADER_STATE.update(yaw=359.0, attitude_timestamp_ms=1000,
                                     update_time=99.0)
    sample = dict(yaw_deg=1.0, attitude_timestamp_ms=1200, yaw_rate_deg_s=float('nan'))
    assert swarm_runtime.estimate_yaw_rate_deg_s(sample, 200.0) == pytest.approx(10.0)
    sample['attitude_timestamp_ms'] = 1000
    assert swarm_runtime.estimate_yaw_rate_deg_s(sample, 201.0) == 0.0


def test_fresh_position_with_old_heading_does_not_replace_leader(swarm_runtime, monkeypatch):
    now_ms = 1_800_000_000_000
    monkeypatch.setattr(swarm_runtime, 'time', types.SimpleNamespace(
        time=lambda: now_ms / 1000.0, monotonic=lambda: 42.0))
    sample = _valid_global_sample(now_ms)
    assert swarm_runtime.apply_leader_state_sample(sample, 'websocket')
    previous = dict(swarm_runtime.LEADER_STATE)
    sample.update(attitude_timestamp_ms=now_ms - 10_000, stream_seq=8)
    assert not swarm_runtime.apply_leader_state_sample(sample, 'http')
    assert swarm_runtime.LEADER_STATE == previous


@pytest.mark.asyncio
async def test_handoff_brakes_then_requests_native_hold_once(swarm_runtime, monkeypatch, reporting_aircraft):
    led = Mock()
    monkeypatch.setattr(swarm_runtime.LEDController, "get_instance", staticmethod(lambda: led))
    zeros = Mock()
    monkeypatch.setattr(swarm_runtime, "VelocityBodyYawspeed", zeros)
    offboard = types.SimpleNamespace(set_velocity_body=AsyncMock(), stop=AsyncMock())
    drone = types.SimpleNamespace(offboard=offboard, action=types.SimpleNamespace(hold=AsyncMock()))
    result = await swarm_runtime.execute_failsafe(drone, reason="test leader loss")
    zeros.assert_called_once_with(0.0, 0.0, 0.0, 0.0)
    offboard.set_velocity_body.assert_awaited_once_with(zeros.return_value)
    offboard.stop.assert_awaited_once()
    drone.action.hold.assert_not_awaited()
    assert result.completed and result.hold_requested
    led.set_color.assert_called_once_with(255, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode_age, preserved", [(0.01, True), (3.0, False)])
async def test_expired_rejoin_shutdown_preserves_confirmed_hold_without_another_mode_request(
    swarm_runtime, monkeypatch, mode_age, preserved,
):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.follower_owned = True
    authority.expect("HOLD")
    authority.update_mode("HOLD", leader=False, now=time.monotonic() - mode_age)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    offboard = types.SimpleNamespace(set_velocity_body=AsyncMock(), stop=AsyncMock())
    drone = types.SimpleNamespace(offboard=offboard, action=types.SimpleNamespace(hold=AsyncMock()))
    result = await swarm_runtime.execute_failsafe(drone, operation_timeout_sec=0.01)
    assert result.completed is preserved
    assert result.control_preserved is preserved
    assert authority.handoff_unconfirmed is (not preserved)
    offboard.stop.assert_not_awaited()
    offboard.set_velocity_body.assert_not_awaited()
    drone.action.hold.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_stop_never_retries_hold_or_reenters(swarm_runtime, monkeypatch, reporting_aircraft):
    authority, mode = reporting_aircraft
    monkeypatch.setattr(swarm_runtime.LEDController, "get_instance", staticmethod(Mock))
    stop_sender = Mock()
    authority._stop_setpoint_sender = stop_sender
    async def hang():
        await asyncio.Event().wait()
    offboard = types.SimpleNamespace(set_velocity_body=AsyncMock(), stop=AsyncMock(side_effect=hang),
                                     start=AsyncMock())
    drone = types.SimpleNamespace(offboard=offboard, action=types.SimpleNamespace(hold=AsyncMock()))
    result = await swarm_runtime.execute_failsafe(drone, operation_timeout_sec=0.02)
    assert authority.handoff_unconfirmed and not result.completed
    stop_sender.assert_called_once()
    mode[0] = "HOLD"
    assert not await swarm_runtime.ensure_offboard_active_for_follower(drone, logging.getLogger(), "retry")
    offboard.start.assert_not_awaited()
    drone.action.hold.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["RETURN_TO_LAUNCH", "LAND"])
async def test_pilot_takes_over_between_heartbeats_at_hard_stale_boundary(swarm_runtime, monkeypatch, terminal):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.expect("OFFBOARD")
    authority.accept_offboard_request()
    authority.update_mode("OFFBOARD", leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    offboard = types.SimpleNamespace(stop=AsyncMock(), start=AsyncMock(), set_velocity_body=AsyncMock())
    drone = types.SimpleNamespace(offboard=offboard, action=types.SimpleNamespace(hold=AsyncMock()))
    task = asyncio.create_task(swarm_runtime.execute_failsafe(drone, reason="control-loop stale leader motion"))
    await asyncio.sleep(0.005)
    assert not task.done()
    authority.update_mode(terminal, leader=False)
    authority.update_mode("HOLD", leader=False)  # brief report before this coroutine resumes
    result = await task
    assert result.control_preserved and not authority.handoff_unconfirmed
    offboard.stop.assert_not_awaited()
    drone.action.hold.assert_not_awaited()
    assert not await swarm_runtime.ensure_offboard_active_for_follower(drone, logging.getLogger(), "recovery")
    offboard.start.assert_not_awaited()


@pytest.mark.asyncio
async def test_authority_watchdog_stops_repeating_sender_even_while_control_rpc_is_busy():
    stop_sender = Mock()
    authority = ControlAuthority(stop_setpoint_sender=stop_sender)
    authority.update_armed(True)
    authority.expect("OFFBOARD")
    authority.accept_offboard_request()
    authority.update_mode("OFFBOARD", leader=False, now=time.monotonic() - 3)
    async with authority.setpoint_lock:
        await asyncio.wait_for(authority.watch_owned_mode(), 0.1)
    assert authority.handoff_unconfirmed and not authority.expect("OFFBOARD")
    stop_sender.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("neutral_delivered", [True, False])
async def test_silent_mode_during_own_state_loss_ends_cached_sender(swarm_runtime, monkeypatch, neutral_delivered):
    stop_sender = Mock()
    authority = ControlAuthority(stop_setpoint_sender=stop_sender)
    authority.update_armed(True)
    authority.expect("OFFBOARD")
    authority.accept_offboard_request()
    authority.update_mode("OFFBOARD", leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    async def neutral(_):
        if not neutral_delivered:
            await asyncio.Event().wait()
    offboard = types.SimpleNamespace(set_velocity_body=AsyncMock(side_effect=neutral), stop=AsyncMock())
    drone = types.SimpleNamespace(offboard=offboard, action=types.SimpleNamespace(hold=AsyncMock()))
    result = await asyncio.wait_for(swarm_runtime.execute_failsafe(
        drone, reason="own motion state remained stale", operation_timeout_sec=0.02), 0.2)
    offboard.set_velocity_body.assert_awaited_once()
    stop_sender.assert_called_once()
    assert authority.handoff_unconfirmed and not result.completed and result.observed_mode is None
    offboard.stop.assert_not_awaited()
    drone.action.hold.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_boundary_repeats_authoritative_airborne_observation(
    swarm_runtime,
    monkeypatch,
):
    observation = types.SimpleNamespace(airborne=True)

    async def observe(_drone):
        return observation

    monkeypatch.setattr(swarm_runtime, "observe_authoritative_vehicle_state", observe)

    assert (
        await swarm_runtime.require_authoritative_airborne_state(object())
        is observation
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("silent", [True, False])
async def test_connection_must_confirm_before_airborne_probe(swarm_runtime, monkeypatch, silent):
    closed = asyncio.Event()
    async def states():
        try:
            yield types.SimpleNamespace(is_connected=False)
            if silent:
                await asyncio.Future()
        finally:
            closed.set()
    drone = types.SimpleNamespace(connect=AsyncMock(), core=types.SimpleNamespace(connection_state=states))
    monkeypatch.setattr(swarm_runtime, "System", lambda **kwargs: drone)
    monkeypatch.setattr(swarm_runtime.Params, "LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC", 0.02)
    monkeypatch.setattr(swarm_runtime.LEDController, "get_instance", staticmethod(Mock))
    airborne = AsyncMock()
    monkeypatch.setattr(swarm_runtime, "require_authoritative_airborne_state", airborne)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(1):
            await swarm_runtime.initialize_drone(Mock())
    assert closed.is_set()
    airborne.assert_not_awaited()


@pytest.mark.asyncio
async def test_swarm_initialization_uses_airborne_evidence_without_health_probe(swarm_runtime, monkeypatch):
    async def connected():
        yield types.SimpleNamespace(is_connected=True)

    drone = types.SimpleNamespace(
        connect=AsyncMock(), core=types.SimpleNamespace(connection_state=connected),
        telemetry=types.SimpleNamespace(health=Mock(side_effect=AssertionError("health is advisory"))),
    )
    monkeypatch.setattr(swarm_runtime, "System", lambda **_kwargs: drone)
    monkeypatch.setattr(swarm_runtime.LEDController, "get_instance", staticmethod(Mock))
    airborne = AsyncMock()
    monkeypatch.setattr(swarm_runtime, "require_authoritative_airborne_state", airborne)

    assert await swarm_runtime.initialize_drone(Mock(), start_offboard=False) is drone
    airborne.assert_awaited_once_with(drone)
    drone.telemetry.health.assert_not_called()


@pytest.mark.asyncio
async def test_runtime_boundary_rejects_non_airborne_authoritative_state(
    swarm_runtime,
    monkeypatch,
):
    observation = types.SimpleNamespace(
        airborne=False,
        as_dict=lambda: {
            "armed": True,
            "landed_state": "ON_GROUND",
            "relative_altitude_m": 0.1,
        },
    )

    async def observe(_drone):
        return observation

    monkeypatch.setattr(swarm_runtime, "observe_authoritative_vehicle_state", observe)

    with pytest.raises(RuntimeError, match="armed IN_AIR vehicle"):
        await swarm_runtime.require_authoritative_airborne_state(object())


@pytest.mark.asyncio
async def test_own_yaw_stream_requests_control_rate_and_updates_monotonic_state(
    swarm_runtime,
    monkeypatch,
):
    rate_calls = []
    sample_seen = asyncio.Event()

    class _Telemetry:
        async def set_rate_attitude_euler(self, rate_hz):
            rate_calls.append(rate_hz)

        async def attitude_euler(self):
            yield types.SimpleNamespace(yaw_deg=37.5)
            sample_seen.set()
            await asyncio.Event().wait()

    swarm_runtime.OWN_STATE.clear()
    task = asyncio.create_task(
        swarm_runtime.update_own_attitude(types.SimpleNamespace(telemetry=_Telemetry()))
    )
    await sample_seen.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert rate_calls == [float(swarm_runtime.Params.SMART_SWARM_CONTROL_RATE_HZ)]
    assert swarm_runtime.OWN_STATE["yaw_deg"] == pytest.approx(37.5)
    assert swarm_runtime.OWN_STATE["yaw_updated_monotonic"] > 0


@pytest.mark.asyncio
async def test_control_loop_fails_over_when_initial_leader_lock_never_arrives(
    swarm_runtime,
    monkeypatch,
):
    real_sleep = swarm_runtime.asyncio.sleep
    clock = {"now": 100.0}
    failover_calls = []

    async def advancing_sleep(seconds):
        clock["now"] += seconds
        await real_sleep(0)

    async def failover(_drone, _logger, reason):
        failover_calls.append(reason)
        assert swarm_runtime.RUNTIME_DETAIL == "Waiting for fresh leader position"
        swarm_runtime.IS_LEADER = True

    class _Offboard:
        async def set_velocity_ned(self, _command):
            return None

    swarm_runtime.IS_LEADER = False
    swarm_runtime.LEADER_STATE.clear()
    swarm_runtime.OWN_STATE.clear()
    swarm_runtime.OWN_STATE.update({
        "pos_n": 0.0,
        "pos_e": 0.0,
        "pos_d": -5.0,
        "vel_n": 0.0,
        "vel_e": 0.0,
        "vel_d": 0.0,
        "updated_monotonic": 100.0,
        "yaw_deg": 0.0,
        "yaw_updated_monotonic": 100.0,
    })
    monkeypatch.setattr(swarm_runtime.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(swarm_runtime.asyncio, "sleep", advancing_sleep)
    monkeypatch.setattr(swarm_runtime, "handle_leader_unavailability", failover)
    monkeypatch.setattr(
        swarm_runtime.Params,
        "SMART_SWARM_HARD_STALE_TIMEOUT_SEC",
        0.15,
    )
    monkeypatch.setattr(
        swarm_runtime.Params,
        "SMART_SWARM_OWN_STATE_MAX_AGE_SEC",
        10.0,
    )
    monkeypatch.setattr(
        swarm_runtime.LEDController,
        "get_instance",
        staticmethod(lambda: Mock()),
    )

    await swarm_runtime.control_loop(
        types.SimpleNamespace(offboard=_Offboard())
    )

    assert failover_calls == ["initial leader motion unavailable"]


@pytest.mark.asyncio
@pytest.mark.parametrize('scenario', ['recover', 'lost', 'own_stale', 'takeover', 'changed_mode', 'election', 'late_recover', 'flapping', 'override', 'minute_loss', 'leader_landed', 'frozen_heading'])
async def test_leader_recovery_holds_without_rewriting_roles(swarm_runtime, monkeypatch, scenario):
    runtime = swarm_runtime
    clock = {'now': 100.0}
    original_sleep = asyncio.sleep
    authority = ControlAuthority()
    authority.follower_owned = True
    authority.armed = True
    authority.landed = 'IN_AIR'
    authority.internal_hold = True
    authority.update_mode('HOLD', leader=False, now=100)
    monkeypatch.setattr(runtime, 'CONTROL_AUTHORITY', authority)
    monkeypatch.setattr(runtime, 'LEADER_FAILOVER_IN_PROGRESS', False)
    monkeypatch.setattr(runtime.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(runtime.Params, 'SMART_SWARM_LEADER_RECOVERY_WAIT_SEC', 3.0)
    monkeypatch.setattr(runtime.Params, 'SMART_SWARM_LEADER_RECOVERY_STABLE_SEC', 1.0)
    monkeypatch.setattr(runtime.Params, 'SMART_SWARM_LEADER_LOSS_STRATEGY',
                        'upstream_or_hold' if scenario == 'election' else 'hold_recover')
    hold, elect = AsyncMock(), AsyncMock()
    monkeypatch.setattr(runtime, 'execute_failsafe', hold)
    monkeypatch.setattr(runtime, 'elect_new_leader', elect)
    runtime.LEADER_STATE.update(update_time=95., attitude_update_time=95.,
        motion_source_timestamp_ms=95000, attitude_timestamp_ms=95000)
    def samples():
        now = clock['now']
        runtime.LEADER_STATE.update(activity_received_monotonic=now, activity_received_epoch_ms=now*1000,
            capture_activity=dict(heartbeat_timestamp_ms=now*1000, landed_state_timestamp_ms=now*1000,
                is_armed=True, landed_state=1 if scenario == 'leader_landed' else 2, flight_mode=3 << 16))
        runtime.OWN_STATE.update(pos_n=0, pos_e=0, pos_d=-5,
            vel_n=0, vel_e=0, vel_d=0, yaw_deg=0,
            updated_monotonic=0 if scenario == 'own_stale' else now,
            yaw_updated_monotonic=now)
        authority.update_mode('HOLD', leader=False, now=now)
        if now >= (104 if scenario in {'late_recover', 'flapping', 'override'} else 100.5) and scenario not in {'lost', 'election', 'minute_loss'}:
            runtime.LEADER_STATE['update_time'] = now
            runtime.LEADER_STATE['attitude_update_time'] = now
            runtime.LEADER_STATE['motion_source_timestamp_ms'] = now*1000
            if scenario != 'frozen_heading':
                runtime.LEADER_STATE['attitude_timestamp_ms'] = now*1000
        if scenario == 'flapping' and 104.5 <= now < 106:
            runtime.LEADER_STATE['update_time'] = 0
        if now >= 104 and scenario in {'lost', 'own_stale', 'override'}:
            authority.preserve_external('Newer local Hold')
        if now >= 100.8 and scenario in {'takeover', 'changed_mode'}:
            authority.update_mode('RTL' if scenario == 'takeover' else 'POSITION', leader=False, now=now)
    async def sleep(seconds):
        clock['now'] += seconds
        samples()
        await original_sleep(0)
    samples()
    monkeypatch.setattr(runtime.asyncio, 'sleep', sleep)
    result = await runtime.handle_leader_unavailability(object(), logging.getLogger(__name__), 'test loss')
    assert result is (scenario in {'recover', 'election', 'late_recover', 'flapping'})
    hold.assert_awaited_once()
    assert elect.await_count == (1 if scenario == 'election' else 0)
    assert runtime.LEADER_HW_ID == '1'
    assert runtime.IS_LEADER is False
    assert not runtime.LEADER_FAILOVER_IN_PROGRESS
    if scenario in {'minute_loss', 'leader_landed', 'frozen_heading'}:
        assert runtime.RUNTIME_PHASE == 'review_required'
        assert clock['now'] <= 110.2
    if scenario in {'lost', 'own_stale'}:
        assert runtime.RUNTIME_PHASE == 'holding'
        assert 'waiting' in runtime.RUNTIME_DETAIL.lower() or 'stability' in runtime.RUNTIME_DETAIL


@pytest.mark.asyncio
@pytest.mark.parametrize('during_entry', ['new_sample', 'expired', 'own_expired', 'takeover', 'assignment'])
async def test_control_rechecks_inputs_after_offboard_entry(swarm_runtime, monkeypatch, during_entry):
    runtime = swarm_runtime
    clock = {'now': 100.0}
    entered, recovered, sent, decisions = [], [], [], []
    authority = ControlAuthority()
    authority.follower_owned = True
    authority.armed = True
    authority.landed = 'IN_AIR'
    authority.update_mode('OFFBOARD', leader=False, now=100)
    monkeypatch.setattr(runtime, 'CONTROL_AUTHORITY', authority)
    monkeypatch.setattr(runtime, 'LINK_EVIDENCE', None)
    monkeypatch.setattr(runtime.time, 'monotonic', lambda: clock['now'])
    monkeypatch.setattr(runtime.LEDController, 'get_instance', staticmethod(Mock))
    runtime.OWN_STATE.update(pos_n=0., pos_e=0., pos_d=-5., vel_n=0., vel_e=0., vel_d=0.,
                             updated_monotonic=100., yaw_deg=0., yaw_updated_monotonic=100.)
    runtime.LEADER_STATE.update(pos_n=0., pos_e=0., pos_d=-5., vel_n=0., vel_e=0., vel_d=0.,
                                update_time=90., attitude_update_time=90., yaw=0., stream_seq=1)
    monkeypatch.setattr(runtime, 'OFFSETS', {'x': 0., 'y': 0., 'z': 0.})
    monkeypatch.setattr(runtime, 'FRAME', 'ned')
    factory = runtime._build_follower_motion_controller

    def controller(seed):
        value = factory(seed)
        compute = value.compute
        def capture(**kwargs):
            decisions.append(kwargs)
            return compute(**kwargs)
        value.compute = capture
        return value

    async def recover(*_):
        if recovered:
            raise asyncio.CancelledError()
        recovered.append(True)
        runtime.LEADER_STATE.update(update_time=clock['now'], attitude_update_time=clock['now'])
        return True

    async def enter(*_):
        entered.append(True)
        clock['now'] += 6. if during_entry == 'expired' else .5
        runtime.OWN_STATE.update(pos_n=10., updated_monotonic=clock['now'], yaw_updated_monotonic=clock['now'])
        authority.update_mode('OFFBOARD', leader=False, now=clock['now'])
        if during_entry == 'new_sample':
            runtime.LEADER_STATE.update(pos_n=10., update_time=clock['now'],
                                        attitude_update_time=clock['now'], stream_seq=2)
        elif during_entry == 'own_expired':
            runtime.OWN_STATE['updated_monotonic'] = 1.
        elif during_entry == 'takeover':
            authority.preserve_external('Pilot Return')
        elif during_entry == 'assignment':
            runtime.LEADER_STATE.clear()
            runtime.bump_formation_config_version('test assignment during entry')
        return True

    async def sleep(_):
        if entered and during_entry in {'own_expired', 'assignment'}:
            raise asyncio.CancelledError()

    async def send(command):
        sent.append(command)
        raise asyncio.CancelledError()

    monkeypatch.setattr(runtime, '_build_follower_motion_controller', controller)
    monkeypatch.setattr(runtime, 'handle_leader_unavailability', recover)
    monkeypatch.setattr(runtime, 'ensure_offboard_active_for_follower', enter)
    monkeypatch.setattr(runtime.asyncio, 'sleep', sleep)
    await runtime.control_loop(types.SimpleNamespace(offboard=types.SimpleNamespace(set_velocity_ned=send)))
    assert entered
    if during_entry == 'new_sample':
        assert len(decisions) == 1
        assert decisions[0]['own_position_ned'][0] == 10.
        assert decisions[0]['now_s'] == 100.5
        assert decisions[0]['desired_position_ned'][0] == 10.
    else:
        assert not decisions
        assert not sent or all(command.north_m_s == command.east_m_s == command.down_m_s == 0 for command in sent)


class _AwaitableTaskProbe:
    def __init__(self):
        self.cancel_count = 0
        self.await_count = 0

    def done(self):
        return False

    def cancel(self):
        self.cancel_count += 1

    def __await__(self):
        self.await_count += 1
        if False:
            yield None
        return None


@pytest.mark.asyncio
async def test_cancel_follower_tasks_does_not_cancel_or_await_calling_task(
    swarm_runtime,
    monkeypatch,
):
    current = _AwaitableTaskProbe()
    sibling = _AwaitableTaskProbe()
    monkeypatch.setattr(swarm_runtime.asyncio, "current_task", lambda: current)
    swarm_runtime.FOLLOWER_TASKS.update(
        {"control_task": current, "leader_update_task": sibling}
    )

    await swarm_runtime.cancel_follower_tasks(logging.getLogger(__name__))

    assert current.cancel_count == 0
    assert current.await_count == 0
    assert sibling.cancel_count == 1
    assert sibling.await_count == 1
    assert swarm_runtime.FOLLOWER_TASKS == {}


@pytest.mark.asyncio
async def test_runtime_shutdown_is_ordered_bounded_and_idempotent(
    swarm_runtime,
    monkeypatch, reporting_aircraft,
):
    events = []

    async def background_task(name):
        try:
            await asyncio.Event().wait()
        finally:
            events.append(f"{name}.cancelled")

    update_task = asyncio.create_task(background_task("config"))
    leader_task = asyncio.create_task(background_task("leader"))
    control_task = asyncio.create_task(background_task("control"))
    await asyncio.sleep(0)
    swarm_runtime.FOLLOWER_TASKS.update(
        leader_update_task=leader_task,
        control_task=control_task,
    )

    class _Offboard:
        async def set_velocity_body(self, _):
            events.append("brake")

        async def stop(self):
            events.append("offboard.stop")

    class _Action:
        async def hold(self):
            events.append("action.hold")

    monkeypatch.setattr(
        swarm_runtime.LEDController,
        "get_instance",
        staticmethod(lambda: Mock()),
    )
    monkeypatch.setattr(
        swarm_runtime,
        "stop_mavsdk_server",
        lambda _server, timeout_sec: events.append("mavsdk.stop"),
    )

    lifecycle = swarm_runtime.SmartSwarmRuntimeLifecycle(
        logging.getLogger(__name__),
        cancel_follower_tasks=swarm_runtime.cancel_follower_tasks,
        vehicle_handoff=swarm_runtime.execute_failsafe,
        stop_mavsdk_server=swarm_runtime.stop_mavsdk_server,
        shutdown_budget_sec=1.0,
    )
    lifecycle.drone = types.SimpleNamespace(offboard=_Offboard(), action=_Action())
    lifecycle.mavsdk_server = object()
    lifecycle.swarm_update_task = update_task

    first_result = await lifecycle.shutdown("test SIGTERM")
    second_result = await lifecycle.shutdown("duplicate shutdown")

    assert first_result is True
    assert second_result is True
    assert events.count("offboard.stop") == 1
    assert events.count("action.hold") == 0
    assert events.count("mavsdk.stop") == 1
    assert events.index("leader.cancelled") < events.index("offboard.stop")
    assert events.index("control.cancelled") < events.index("offboard.stop")
    assert events.index("brake") < events.index("offboard.stop") < events.index("mavsdk.stop")
    assert swarm_runtime.FOLLOWER_TASKS == {}


@pytest.mark.asyncio
async def test_runtime_process_returns_false_when_hold_handoff_is_unconfirmed(
    swarm_runtime,
    monkeypatch,
):
    class _Offboard:
        async def stop(self):
            return None

    class _Action:
        async def hold(self):
            raise RuntimeError("injected HOLD failure")

    async def fake_runtime(lifecycle):
        lifecycle.drone = types.SimpleNamespace(
            offboard=_Offboard(),
            action=_Action(),
        )

    monkeypatch.setattr(
        swarm_runtime.LEDController,
        "get_instance",
        staticmethod(lambda: Mock()),
    )
    monkeypatch.setattr(swarm_runtime, "run_smart_swarm", fake_runtime)

    completed = await swarm_runtime.run_smart_swarm_process(
        logging.getLogger(__name__)
    )

    assert completed is False


def test_shutdown_signal_handler_uses_first_signal_and_cancels_once(swarm_runtime):
    callbacks = {}

    class _Loop:
        def add_signal_handler(self, handled_signal, callback, *args):
            callbacks[handled_signal] = (callback, args)

    class _Task:
        cancel_count = 0

        def cancel(self):
            self.cancel_count += 1

    task = _Task()
    state, installed = swarm_runtime.install_shutdown_signal_handlers(
        _Loop(),
        task,
        logging.getLogger(__name__),
    )

    callback, args = callbacks[signal.SIGTERM]
    callback(*args)
    repeated_callback, repeated_args = callbacks[signal.SIGINT]
    repeated_callback(*repeated_args)

    assert state.received_signal == "SIGTERM"
    assert installed == [signal.SIGTERM, signal.SIGINT]
    assert task.cancel_count == 1


def test_real_sigterm_stops_setpoints_then_hands_vehicle_to_hold(tmp_path):
    process = subprocess.Popen(
        [sys.executable, str(SIGNAL_HARNESS), str(tmp_path)],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    deadline = time.monotonic() + 5.0
    while not (tmp_path / "started").exists() and time.monotonic() < deadline:
        if process.poll() is not None:
            break
        time.sleep(0.01)

    assert (tmp_path / "started").exists(), process.communicate(timeout=1)
    process.send_signal(signal.SIGTERM)
    stdout, stderr = process.communicate(timeout=5)

    assert process.returncode == 0, (stdout, stderr)
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert result["events"] == [
        "control.cancelled",
        "brake",
        "offboard.stop",
    ]


@pytest.mark.asyncio
async def test_link_observer_attributes_sample_and_mode_without_changing_results(swarm_runtime, monkeypatch):
    sink = Mock()
    observer = swarm_runtime.LinkEvidence("test-command", logger=sink)
    monkeypatch.setattr(swarm_runtime, "LINK_EVIDENCE", observer)
    monkeypatch.setattr(swarm_runtime, "HW_ID", 2)
    now_ms = int(time.time() * 1000)
    try:
        sample = _valid_global_sample(now_ms)
        assert swarm_runtime.apply_leader_state_sample(sample, "ws")
        assert not swarm_runtime.apply_leader_state_sample(sample, "http-fallback")
        assert not swarm_runtime.apply_leader_state_sample({**sample, "hw_id": 99}, "ws")
        assert (observer.accepted, observer.duplicate, observer.rejected) == (1, 1, 1)
        assert observer.last_rejection.endswith("leader_mismatch")
        assert await swarm_runtime._observe_mode_request("hold", "test", asyncio.sleep(0, result=42)) == 42
        with pytest.raises(asyncio.TimeoutError):
            await swarm_runtime._observe_mode_request("hold", "test", AsyncMock(side_effect=asyncio.TimeoutError)())
        with pytest.raises(asyncio.CancelledError):
            await swarm_runtime._observe_mode_request("hold", "test", AsyncMock(side_effect=asyncio.CancelledError)())
    finally:
        observer.close()
    rows = [call.kwargs["extra"]["mds_extra"] for call in sink.info.call_args_list]
    assert [row["outcome"] for row in rows if row["event"] == "mode_result"] == ["accepted", "timeout", "cancelled"]
    assert all(row["event"] != "mode_observed" for row in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(("age", "expected"), [(0.3, "HOLD"), (20, None)])
async def test_terminal_evidence_survives_loss_of_gcs_and_omits_old_mode(swarm_runtime, monkeypatch, age, expected):
    sink = Mock()
    observer = swarm_runtime.LinkEvidence("command", logger=sink)
    monkeypatch.setattr(swarm_runtime, "LinkEvidence", lambda _: observer)
    monkeypatch.setattr(swarm_runtime, "HW_ID", 2)
    monkeypatch.setattr(swarm_runtime, "SWARM_CONFIG", {"2": {"hw_id": 2, "follow": 0}})
    monkeypatch.setattr(swarm_runtime, "clear_runtime_swarm_assignment", Mock())

    async def simulate_px4(lifecycle):
        authority = ControlAuthority()
        authority.update_mode("HOLD", leader=True, now=time.monotonic() - age)
        swarm_runtime.CONTROL_AUTHORITY = authority
        lifecycle.drone = object()

    monkeypatch.setattr(swarm_runtime, "run_smart_swarm", simulate_px4)
    monkeypatch.setattr(swarm_runtime.SwarmSessionRuntime, "report", AsyncMock(side_effect=ConnectionError("offline")))
    with pytest.raises(ConnectionError):
        await swarm_runtime.run_smart_swarm_process(logging.getLogger(__name__))
    terminal = sink.info.call_args.kwargs["extra"]["mds_extra"]
    assert terminal["event"] == "session_end" and terminal.get("mode") == expected
    assert (terminal.get("mode_age_ms") is None) == (expected is None)


@pytest.mark.parametrize("ack_first", [True, False])
def test_follower_ownership_needs_timely_local_ack_and_offboard_readback(ack_first):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.update_mode("HOLD", leader=False, now=9)
    authority.expect("OFFBOARD", now=10)
    if ack_first:
        assert authority.accept_offboard_request(now=11)
    else:
        authority.update_mode("OFFBOARD", leader=False, now=11)
    assert not authority.owns_fresh_offboard(now=11)
    if ack_first:
        authority.update_mode("OFFBOARD", leader=False, now=12)
    else:
        assert authority.accept_offboard_request(now=12)
    assert authority.owns_fresh_offboard(now=12)


@pytest.mark.parametrize("late", ["ack", "mode"])
def test_late_offboard_cannot_grant_ownership(late):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.update_mode("HOLD", leader=False, now=9)
    authority.expect("OFFBOARD", now=10)
    if late == "mode":
        assert authority.accept_offboard_request(now=10.5)
        authority.update_mode("OFFBOARD", leader=False, now=40)
    else:
        authority.update_mode("OFFBOARD", leader=False, now=11)
        assert not authority.accept_offboard_request(now=40)
    assert not authority.owns_fresh_offboard(now=40)
    assert authority.handoff_unconfirmed and authority.pending_mode is None


def test_external_mode_wins_during_pending_start_even_if_rpc_later_succeeds():
    stop_sender = Mock()
    authority = ControlAuthority(stop_setpoint_sender=stop_sender)
    authority.update_armed(True)
    authority.update_mode("HOLD", leader=False)
    authority.expect("OFFBOARD")
    authority.update_mode("OFFBOARD", leader=False)
    authority.update_mode("MANUAL", leader=False)
    authority.update_mode("OFFBOARD", leader=False)
    assert not authority.accept_offboard_request()
    assert not authority.owns_fresh_offboard() and authority.pending_mode is None
    assert authority.takeover_reason and not authority.handoff_unconfirmed
    stop_sender.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["already", "timeout", "changed_while_priming"])
async def test_inflight_or_ambiguous_offboard_cannot_take_over(swarm_runtime, monkeypatch, outcome):
    import smart_swarm_src.control_authority as authority_module

    monkeypatch.setattr(authority_module, "ENTRY_TIMEOUT_SEC", 0.02)
    monkeypatch.setattr(swarm_runtime, "FOLLOWER_MOTION_LEASE", Mock())
    stop_sender = Mock()
    authority = ControlAuthority(stop_setpoint_sender=stop_sender)
    authority.update_armed(True)
    authority.update_mode("HOLD", leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    def publish(mode):
        authority.update_mode(mode, leader=False)
    async def seed(_):
        if outcome == "changed_while_priming":
            publish("MANUAL")
            publish("HOLD")
        asyncio.get_running_loop().call_later(0.005, publish, "HOLD")
    async def start():
        publish("OFFBOARD")
        assert not authority.owns_fresh_offboard()
        if outcome == "already":
            raise RuntimeError("already in Offboard")
        await asyncio.Event().wait()
    offboard = types.SimpleNamespace(set_velocity_body=AsyncMock(side_effect=seed), start=AsyncMock(side_effect=start))
    result = await asyncio.wait_for(swarm_runtime.ensure_offboard_active_for_follower(
        types.SimpleNamespace(offboard=offboard), logging.getLogger(), "start or recovery"), 0.3)
    assert not result
    assert authority.takeover_reason and authority.pending_mode is None and not authority.owns_fresh_offboard()
    if outcome == "changed_while_priming":
        offboard.start.assert_not_awaited()
    else:
        stop_sender.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "supersession",
    ["before_seed", "during_seed", "before_rpc", "during_rpc", "during_confirmation", "none"],
)
async def test_committed_local_supersession_at_offboard_reentry_boundaries(
    swarm_runtime, monkeypatch, reporting_aircraft, supersession,
):
    from smart_swarm_src.session_runtime import SwarmSessionRuntime
    from src.swarm_runtime_state import create_swarm_reentry_context, supersede_swarm_reentry

    authority, mode = reporting_aircraft
    authority.follower_owned = False
    authority.internal_hold = True
    mode[0] = "HOLD"
    authority.update_mode(mode[0], leader=False)
    monkeypatch.setattr(swarm_runtime, "FOLLOWER_MOTION_LEASE", Mock())

    with create_swarm_reentry_context() as context:
        context_fd, context_writer = os.pipe()
        with os.fdopen(context_writer, "w") as stream:
            json.dump({"reentry_fd": os.dup(context.fileno())}, stream)
        monkeypatch.setenv("MDS_SWARM_CONTEXT_FD", str(context_fd))
        runtime_session = SwarmSessionRuntime(swarm_runtime.Params, logging.getLogger(__name__))
        monkeypatch.setattr(swarm_runtime, "RUNTIME_SESSION", runtime_session)

        def supersede_at(boundary):
            if supersession == boundary:
                supersede_swarm_reentry(context, 0)

        async def seed(_value):
            supersede_at("during_seed")

        expect_mode = authority.expect

        def expect(mode_name, **kwargs):
            accepted = expect_mode(mode_name, **kwargs)
            if accepted and mode_name == "OFFBOARD":
                asyncio.get_running_loop().call_soon(supersede_at, "before_rpc")
            return accepted

        start_cancelled = asyncio.Event()

        async def start():
            if supersession == "during_rpc":
                supersede_at("during_rpc")
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    start_cancelled.set()
                    raise
            if supersession == "during_confirmation":
                # Return native acceptance first and then deliver confirmation
                # from a later heartbeat.
                def confirm():
                    supersede_at("during_confirmation")
                    mode[0] = "OFFBOARD"

                asyncio.get_running_loop().call_later(0.01, confirm)
            else:
                mode[0] = "OFFBOARD"

        monkeypatch.setattr(authority, "expect", expect)
        offboard = types.SimpleNamespace(
            set_velocity_body=AsyncMock(side_effect=seed),
            start=AsyncMock(side_effect=start),
            stop=AsyncMock(),
        )
        drone = types.SimpleNamespace(offboard=offboard, action=types.SimpleNamespace(hold=AsyncMock()))
        try:
            supersede_at("before_seed")
            result = await asyncio.wait_for(
                swarm_runtime.ensure_offboard_active_for_follower(
                    drone, logging.getLogger(__name__), "leader recovery",
                ),
                timeout=1,
            )

            assert result is (supersession == "none")
            assert authority.owns_fresh_offboard() is result
            assert authority.pending_mode is None
            assert offboard.set_velocity_body.await_count == (supersession != "before_seed")
            assert offboard.start.await_count == (
                supersession not in {"before_seed", "during_seed", "before_rpc"}
            )
            assert start_cancelled.is_set() is (supersession == "during_rpc")
            offboard.stop.assert_not_awaited()
            drone.action.hold.assert_not_awaited()
        finally:
            runtime_session.close_reentry_context()


@pytest.mark.asyncio
async def test_old_takeover_latch_does_not_claim_pilot_mode_after_late_offboard(swarm_runtime, monkeypatch):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.update_mode("LAND", leader=False)
    authority.update_mode("OFFBOARD", leader=False)
    monkeypatch.setattr(swarm_runtime, "CONTROL_AUTHORITY", authority)
    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(stop=AsyncMock()))
    result = await swarm_runtime.execute_failsafe(drone, reason="late transported request")
    assert result.observed_mode == "OFFBOARD"
    assert not result.control_preserved and not result.completed
    drone.offboard.stop.assert_not_awaited()


@pytest.mark.parametrize("failure", ["terminate", "kill_wait"])
def test_real_sender_stop_failure_remains_unconfirmed_and_waits_are_bounded(swarm_runtime, failure):
    import subprocess
    server = Mock()
    server.poll.return_value = None
    if failure == "terminate":
        server.terminate.side_effect = OSError("cannot terminate")
    else:
        server.wait.side_effect = subprocess.TimeoutExpired("mavsdk", .1)
    from src.mavsdk_server_ownership import OwnedMavsdkServer
    owned = OwnedMavsdkServer(server, (), [], ())
    authority = ControlAuthority(stop_setpoint_sender=lambda: swarm_runtime.stop_mavsdk_server(owned, timeout_sec=.1))
    authority.prime_sender()
    authority.update_mode("LAND", leader=False)
    assert authority.takeover_reason and authority.handoff_unconfirmed
    assert not authority.can_request_offboard()
    if failure == "kill_wait":
        assert server.wait.call_count == 2
        assert all(call.kwargs["timeout"] == .1 for call in server.wait.call_args_list)


def test_heading_only_progress_keeps_original_position_age(swarm_runtime, monkeypatch):
    runtime = swarm_runtime
    stamp = 1800000000000
    clock = {'epoch': stamp, 'mono': 100.}
    monkeypatch.setattr(runtime, 'time', types.SimpleNamespace(time=lambda: clock['epoch']/1000,
                                                            monotonic=lambda: clock['mono']))
    first = _valid_global_sample(stamp)
    assert runtime.apply_leader_state_sample(first, 'ws')
    position_clock = runtime.LEADER_STATE['update_time']
    clock.update(epoch=stamp+200, mono=100.2)
    assert runtime.apply_leader_state_sample({**first, 'attitude_timestamp_ms': stamp+200,
        'yaw_deg': 20, 'stream_seq': 8, 'telemetry_timestamp_ms': stamp+200}, 'ws')
    assert runtime.LEADER_STATE['update_time'] == position_clock
    assert runtime.LEADER_STATE['attitude_update_time'] == 100.2
    assert runtime.LEADER_STATE['yaw'] == 20


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [0.027, 0.699, 5.0])
async def test_auto_rejoin_must_fit_native_confirmation_before_deadline(
    swarm_runtime, monkeypatch, reporting_aircraft, remaining,
):
    runtime = swarm_runtime
    authority, mode = reporting_aircraft
    authority.expect("HOLD")
    mode[0] = "HOLD"
    authority.update_mode(mode[0], leader=False)
    authority.update_landed("IN_AIR")
    now = time.monotonic()
    monkeypatch.setattr(runtime, "FOLLOWER_MOTION_LEASE", object())
    monkeypatch.setattr(runtime, "RECOVERY_ENTRY_DEADLINE", now + remaining)
    monkeypatch.setattr(runtime, "RECOVERY_ENTRY_VERSION", runtime.FORMATION_CONFIG_VERSION)
    runtime.LEADER_STATE.update(
        update_time=now, attitude_update_time=now, activity_received_monotonic=now,
        activity_received_epoch_ms=114900,
        capture_activity=dict(heartbeat_timestamp_ms=114900, landed_state_timestamp_ms=114900,
                              is_armed=True, landed_state=2, flight_mode=3 << 16),
    )

    async def start():
        mode[0] = "OFFBOARD"

    drone = types.SimpleNamespace(offboard=types.SimpleNamespace(
        set_velocity_body=AsyncMock(), start=AsyncMock(side_effect=start), stop=AsyncMock()))
    entered = await runtime.ensure_offboard_active_for_follower(drone, logging.getLogger(), "recovered")
    assert authority.pending_mode is None
    if remaining == 5.0:
        assert entered and authority.owns_fresh_offboard()
        drone.offboard.start.assert_awaited_once()
    else:
        assert not entered
        drone.offboard.start.assert_not_awaited()
        drone.offboard.set_velocity_body.assert_not_awaited()
        receipt = await runtime.execute_failsafe(drone, reason="automatic rejoin deadline expired")
        assert receipt.completed and receipt.observed_mode == "HOLD"
        assert not authority.takeover_reason
    drone.offboard.stop.assert_not_awaited()


def test_freshness_after_offboard_wait_does_not_extend_rejoin_deadline(swarm_runtime, monkeypatch):
    runtime = swarm_runtime
    monkeypatch.setattr(runtime, 'RECOVERY_ENTRY_DEADLINE', 115.)
    monkeypatch.setattr(runtime, 'RECOVERY_ENTRY_VERSION', runtime.FORMATION_CONFIG_VERSION)
    runtime.LEADER_STATE.update(update_time=114.9, attitude_update_time=114.9)
    runtime.LEADER_STATE.update(activity_received_monotonic=114.9, activity_received_epoch_ms=114900,
        capture_activity=dict(heartbeat_timestamp_ms=114900, landed_state_timestamp_ms=114900,
                              is_armed=True, landed_state=2, flight_mode=3 << 16))
    assert runtime._recovery_entry_current(114.99)
    assert not runtime._recovery_entry_current(115.)
    runtime.LEADER_STATE.update(update_time=100., attitude_update_time=100.)
    assert not runtime._recovery_entry_current(114.)


@pytest.mark.asyncio
async def test_offset_only_edit_during_qualified_reentry_requires_review(swarm_runtime, monkeypatch):
    r=swarm_runtime
    monkeypatch.setattr(r, "execute_failsafe", AsyncMock())
    authority=ControlAuthority(); authority.follower_owned=True; authority.armed=True; authority.landed='IN_AIR'; authority.update_mode('OFFBOARD', leader=False)
    monkeypatch.setattr(r, 'CONTROL_AUTHORITY', authority)
    monkeypatch.setattr(r, 'LINK_EVIDENCE', None)
    monkeypatch.setattr(r.LEDController, 'get_instance', staticmethod(Mock))
    now=r.time.monotonic()
    r.OWN_STATE.update(pos_n=0.,pos_e=0.,pos_d=-5.,vel_n=0.,vel_e=0.,vel_d=0.,updated_monotonic=now,yaw_deg=0.,yaw_updated_monotonic=now)
    r.LEADER_STATE.update(pos_n=0.,pos_e=0.,pos_d=-5.,vel_n=0.,vel_e=0.,vel_d=0.,update_time=now-6,attitude_update_time=now-6,yaw=0.,stream_seq=1)
    original=[{'hw_id':1,'follow':0},{'hw_id':2,'follow':1,'offset_x':0,'frame':'ned'}]
    changed=[{'hw_id':1,'follow':0},{'hw_id':2,'follow':1,'offset_x':20,'frame':'ned'}]
    r.replace_swarm_config(r.normalize_topology(original), 'review original')
    monkeypatch.setattr(r, 'HW_ID', 2)
    monkeypatch.setattr(r, 'DRONE_CONFIG', {'2':{'ip':'node2'}})
    monkeypatch.setattr(r, 'OFFSETS', {'x':0.,'y':0.,'z':0.})
    monkeypatch.setattr(r, 'FRAME', 'ned')
    monkeypatch.setattr(r, 'RECOVERY_OVERRIDE', LocalRecoveryOverride())
    monkeypatch.setattr(r, 'publish_runtime_assignment', Mock())
    monkeypatch.setattr(r, 'LEADER_FAILOVER_IN_PROGRESS', False)
    r.FOLLOWER_TASKS['control_task']=asyncio.current_task()
    class Subscription:
        def __init__(self,*args,**kwargs): pass
        @asynccontextmanager
        async def run(self): yield self
        async def updates(self): yield changed
    monkeypatch.setattr(r, 'FormationSubscription', Subscription)
    async def recover(*args):
        n=r.time.monotonic(); epoch=int(r.time.time()*1000)
        r.LEADER_STATE.update(update_time=n,attitude_update_time=n,activity_received_monotonic=n,activity_received_epoch_ms=epoch,capture_activity=dict(heartbeat_timestamp_ms=epoch,landed_state_timestamp_ms=epoch,is_armed=True,landed_state=2,flight_mode=3<<16))
        r.RECOVERY_ENTRY_DEADLINE=n+10
        r.RECOVERY_ENTRY_VERSION=r.FORMATION_CONFIG_VERSION
        r.RUNTIME_PHASE='acquiring'
        return True
    async def enter(*args):
        await r.update_swarm_config_periodically(object())
        assert r.OFFSETS['x']==0
        assert not r._recovery_entry_current()
        return True
    sent=[]
    async def send(command):
        sent.append(command)
        raise asyncio.CancelledError()
    monkeypatch.setattr(r,'handle_leader_unavailability',recover)
    monkeypatch.setattr(r,'ensure_offboard_active_for_follower',enter)
    await r.control_loop(types.SimpleNamespace(offboard=types.SimpleNamespace(set_velocity_ned=send)))
    assert not sent
    assert r.RUNTIME_PHASE == 'review_required'


def test_native_follower_authority_survives_owned_mode_changes_only(swarm_runtime, monkeypatch):
    """No GCS report or assignment refresh is needed to observe the current owner."""
    from smart_swarm_src.session_runtime import SwarmSessionRuntime
    from src.drone_setup import RunningMissionProcess
    from src.enums import Mission
    from src.swarm_runtime_state import (
        create_swarm_reentry_context, owned_swarm_follower_mode, supersede_swarm_reentry,
    )

    with create_swarm_reentry_context() as context:
        reader, writer = os.pipe()
        with os.fdopen(writer, "w") as stream:
            json.dump({"command_id": "start", "reentry_fd": os.dup(context.fileno())}, stream)
        monkeypatch.setenv("MDS_SWARM_CONTEXT_FD", str(reader))
        session = SwarmSessionRuntime(swarm_runtime.Params, logging.getLogger(__name__))
        record = RunningMissionProcess("start", "smart_swarm.py", types.SimpleNamespace(
            pid=os.getpid(), returncode=None), command_id="start", mission_type=Mission.SMART_SWARM.value,
            swarm_reentry_context=context)
        for key, value in dict(RUNTIME_SESSION=session, RUNTIME_PHASE="tracking",
                               HW_ID=2, LEADER_HW_ID="1", IS_LEADER=False).items():
            monkeypatch.setattr(swarm_runtime, key, value)

        def read():
            return owned_swarm_follower_mode(record, command_id="start", hw_id="2", follow=1)

        try:
            a = ControlAuthority(publish_owned_mode=swarm_runtime.publish_owned_follower_mode)
            a.update_armed(True)
            a.update_landed("IN_AIR")
            a.update_mode("HOLD", leader=False)
            assert read() is None
            assert a.expect("OFFBOARD")
            a.update_mode("OFFBOARD", leader=False)
            assert read() is None  # an observation alone does not confirm entry
            assert a.accept_offboard_request()
            assert read() == "OFFBOARD"
            a.releasing = True
            assert read() is None
            assert a.expect("HOLD")
            a.update_mode("HOLD", leader=False)
            assert read() is None
            a.releasing = False
            assert read() == "HOLD"
            assert a.expect("OFFBOARD")
            assert read() is None
            assert a.accept_offboard_request()
            assert read() is None
            a.update_mode("OFFBOARD", leader=False)
            assert read() == "OFFBOARD"
            a.update_mode("HOLD", leader=False)  # pilot/autopilot, not the owning controller
            assert a.takeover_reason and read() is None
            a.update_mode("OFFBOARD", leader=False)
            assert read() is None
            assert session.allows_reentry()
            supersede_swarm_reentry(context, 0)
            assert not session.allows_reentry()
        finally:
            session.close_reentry_context()


def test_native_follower_mode_is_bound_to_child_and_reentry_deadline():
    from smart_swarm_src.control_authority import MODE_OBSERVATION_TIMEOUT_SEC
    from src.drone_setup import RunningMissionProcess
    from src.enums import Mission
    from src.swarm_runtime_state import (
        create_swarm_reentry_context, owned_swarm_follower_mode, publish_swarm_follower_mode,
        supersede_swarm_reentry, swarm_reentry_allowed,
    )

    with create_swarm_reentry_context() as context:
        child = types.SimpleNamespace(pid=os.getpid(), returncode=None)
        record = RunningMissionProcess("start", "smart_swarm.py", child, command_id="start",
                                       mission_type=Mission.SMART_SWARM.value, swarm_reentry_context=context)

        def read(command_id="start", hw_id=2, follow="1"):
            return owned_swarm_follower_mode(record, command_id=command_id, hw_id=hw_id, follow=follow)

        def publish(age=0):
            publish_swarm_follower_mode(context.fileno(), hw_id="2", follow=1, mode="HOLD",
                                        observed_at=time.monotonic() - age)

        assert read() is None
        publish(MODE_OBSERVATION_TIMEOUT_SEC + .1)
        assert read() is None
        publish(-10)
        assert read() is None
        publish()
        assert read() == "HOLD"
        assert not any([read("other"), read(hw_id=3), read(follow=4), read(follow=0)])
        for owner, attr, value in (
            (record, "mission_type", Mission.LAND.value), (record, "superseded", True),
            (record, "control_release", object()), (child, "returncode", 0), (child, "pid", 1),
        ):
            previous = getattr(owner, attr)
            setattr(owner, attr, value)
            assert read() is None
            setattr(owner, attr, previous)
        assert read() == "HOLD"
        assert owned_swarm_follower_mode(types.SimpleNamespace(command_id="start"),
                                         command_id="start", hw_id=2, follow=1) is None
        for invalid in ({"hw_id": 1 << 64}, {"follow": 1 << 64}, {"follow": 0},
                        {"observed_at": 0}, {"observed_at": float("nan")}, {"mode": "POSITION"}):
            publish()
            data = dict(hw_id=2, follow=1, mode="HOLD", observed_at=time.monotonic())
            publish_swarm_follower_mode(context.fileno(), **{**data, **invalid})
            assert read() is None
            assert swarm_reentry_allowed(context.fileno())
        publish()
        os.ftruncate(context.fileno(), 9)
        assert read() is None and swarm_reentry_allowed(context.fileno())
        supersede_swarm_reentry(context, 0)
        publish()
        assert not swarm_reentry_allowed(context.fileno())
        assert read() is None
    assert read() is None


@pytest.mark.parametrize("event", ["aligned", "landing", "uncaptured_landing", "lost", "reset", "withheld"])
async def test_return_projects_fixed_slot_in_existing_follower_then_brakes_for_land(
    swarm_runtime, monkeypatch, reporting_aircraft, event,
):
    from smart_swarm_src.return_alignment import LocalSlot
    from smart_swarm_src.session_runtime import SwarmSessionRuntime

    r = swarm_runtime
    entries = r.normalize_topology([
        dict(hw_id=1), dict(hw_id=2, follow=1, offset_x=5., frame="body", ground_capture={
            "capture_id": "bundle", "follow": "1", "frame": "body", "heading_deg": 0., "north_m": 5., "east_m": 0.,
        }),
    ])
    parsed = r.parse_swarm_entries(entries)
    assert r.topology_revision(list(parsed.values())) == r.topology_revision(entries)
    monkeypatch.setattr(r, "LINK_EVIDENCE", None)
    monkeypatch.setattr(r, "OFFSETS", {"x": 5., "y": 0., "z": 1.})
    monkeypatch.setattr(r, "FRAME", "body")
    monkeypatch.setattr(r.LEDController, "get_instance", staticmethod(Mock))
    now = time.monotonic()
    r.OWN_STATE.update(pos_n=3., pos_e=0., pos_d=-6., vel_n=0., vel_e=0., vel_d=0.,
                       updated_monotonic=now, yaw_deg=90., yaw_updated_monotonic=now)
    r.LEADER_STATE.update(pos_n=0., pos_e=0., pos_d=-5., vel_n=0., vel_e=1., vel_d=0.,
                          update_time=now, attitude_update_time=now, yaw=90., stream_seq=1)
    session = SwarmSessionRuntime(r.Params, logging.getLogger(__name__))
    session.return_alignment_id = "return"
    session.return_slot = LocalSlot((5., 0.), (3., 0.), now + 1, r.FORMATION_CONFIG_VERSION, "1", "return", now)
    if event in {"landing", "uncaptured_landing"}:
        r.LEADER_STATE.update(pos_d=-3., vel_d=1.)
        if event == "uncaptured_landing":
            session.return_alignment_id = None
        session.return_landing_id = "return"
        session.return_slot = None
    elif event == "lost":
        session.return_slot.expires = now - .1
    elif event == "reset":
        r.OWN_STATE["pos_n"] += 3.
    elif event == "withheld":
        session.return_slot = None
    monkeypatch.setattr(r, "RUNTIME_SESSION", session)
    commands = []

    async def send(command):
        commands.append(command)
        raise asyncio.CancelledError()

    await asyncio.wait_for(r.control_loop(types.SimpleNamespace(
        offboard=types.SimpleNamespace(set_velocity_ned=send))), 1.)
    assert len(commands) == 1
    velocity = commands[0]
    assert velocity.east_m_s == velocity.down_m_s == 0
    assert velocity.north_m_s > 0 if event == "aligned" else velocity.north_m_s == 0
