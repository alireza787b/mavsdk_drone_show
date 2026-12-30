import asyncio
import sys
import types
from unittest.mock import MagicMock

import pytest

sys.modules.setdefault("psutil", MagicMock())

mavsdk_module = types.ModuleType("mavsdk_grpc")
mavsdk_module.System = MagicMock()
mavsdk_system_module = types.ModuleType("mavsdk_grpc.system")
mavsdk_system_module.System = MagicMock()
mavsdk_telemetry_module = types.ModuleType("mavsdk_grpc.telemetry")
mavsdk_telemetry_module.FlightMode = types.SimpleNamespace(HOLD=types.SimpleNamespace(name="HOLD"))
mavsdk_telemetry_module.LandedState = types.SimpleNamespace(LANDING="LANDING", ON_GROUND="ON_GROUND")
mavsdk_module.telemetry = mavsdk_telemetry_module
mavsdk_module.action = MagicMock()
sys.modules.setdefault("mavsdk_grpc", mavsdk_module)
sys.modules.setdefault("mavsdk_grpc.system", mavsdk_system_module)
sys.modules.setdefault("mavsdk_grpc.telemetry", mavsdk_telemetry_module)
sys.modules.setdefault("mavsdk_grpc.action", types.SimpleNamespace(ActionError=Exception))

from src.action_runners.base import ActionExecutionContext, ActionInvocation
from src.action_runners.precision_move import (
    LocalMoveSnapshot,
    _body_to_ned_translation,
    _build_velocity_vector,
    _wait_until_hold_mode,
    precision_move,
)


class _DummyPositionNedYaw:
    def __init__(self, north_m, east_m, down_m, yaw_deg):
        self.north_m = north_m
        self.east_m = east_m
        self.down_m = down_m
        self.yaw_deg = yaw_deg


class _DummyVelocityNedYaw:
    def __init__(self, north_m_s, east_m_s, down_m_s, yaw_deg):
        self.north_m_s = north_m_s
        self.east_m_s = east_m_s
        self.down_m_s = down_m_s
        self.yaw_deg = yaw_deg


class _DummyOffboardError(Exception):
    pass


class _DummyOffboard:
    def __init__(self):
        self.commands = []
        self.started = False
        self.stopped = False

    async def set_position_velocity_ned(self, position, velocity):
        self.commands.append((position, velocity))

    async def set_velocity_ned(self, velocity):
        self.commands.append((None, velocity))

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True


class _DummyTelemetry:
    async def flight_mode(self):
        yield types.SimpleNamespace(name="HOLD")


class _DummyDrone:
    def __init__(self):
        self.offboard = _DummyOffboard()
        self.telemetry = _DummyTelemetry()


class _NeverYieldingFlightModeStream:
    def __init__(self):
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.Event().wait()

    async def aclose(self):
        self.closed = True


def test_body_to_ned_translation_respects_heading():
    north_m, east_m = _body_to_ned_translation(2.0, 4.0, 90.0)

    assert north_m == pytest.approx(-4.0)
    assert east_m == pytest.approx(2.0)


@pytest.mark.asyncio
async def test_precision_move_hold_wait_times_out_and_closes_silent_stream():
    stream = _NeverYieldingFlightModeStream()
    drone = types.SimpleNamespace(
        telemetry=types.SimpleNamespace(flight_mode=lambda: stream),
    )

    with pytest.raises(TimeoutError, match="PX4 Hold mode"):
        await _wait_until_hold_mode(drone, timeout_sec=0.02)

    assert stream.closed is True


@pytest.mark.asyncio
async def test_precision_move_converges_and_hands_off_to_hold(monkeypatch):
    snapshots = iter(
        [
            LocalMoveSnapshot(0.0, 0.0, -2.0, 90.0, True, True, "HOLD"),
            LocalMoveSnapshot(0.0, 0.0, -2.0, 90.0, True, True, "HOLD"),
            LocalMoveSnapshot(-4.0, 2.0, -3.0, 120.0, True, True, "OFFBOARD"),
            LocalMoveSnapshot(-4.0, 2.0, -3.0, 120.0, True, True, "OFFBOARD"),
            LocalMoveSnapshot(-4.0, 2.0, -3.0, 120.0, True, True, "OFFBOARD"),
        ]
    )
    monkeypatch.setattr(
        "src.action_runners.precision_move._read_local_move_snapshot",
        lambda timeout=1.0: next(snapshots),
    )
    monkeypatch.setattr(
        "src.action_runners.precision_move._read_local_relative_altitude",
        lambda timeout=1.0: 2.0,
    )
    monkeypatch.setattr(
        "src.action_runners.precision_move._load_offboard_types",
        lambda: (_DummyOffboardError, _DummyPositionNedYaw, _DummyVelocityNedYaw),
    )

    drone = _DummyDrone()
    context = ActionExecutionContext(drone=drone, hw_id="1", logger=MagicMock())
    invocation = ActionInvocation(
        action="precision_move",
        request_payload={
            "frame": "body",
            "translation_m": {"forward": 2.0, "right": 4.0, "up": 1.0},
            "yaw": {"mode": "relative_delta", "degrees": 30.0},
            "speed_m_s": 1.0,
            "position_tolerance_m": 0.15,
            "yaw_tolerance_deg": 5.0,
            "settle_time_sec": 0.01,
            "timeout_sec": 5.0,
        },
    )

    await precision_move(context, invocation)

    assert drone.offboard.started is True
    assert drone.offboard.stopped is True
    final_position, final_velocity = drone.offboard.commands[-1]
    assert final_position is None
    # Only the initial local hold carries a position reference; translation
    # never sends the final target into PX4's parallel position correction.
    assert all(position is None for position, _ in drone.offboard.commands[1:])
    assert final_velocity.yaw_deg == pytest.approx(120.0)
    assert final_velocity.north_m_s == pytest.approx(0.0)
    assert final_velocity.east_m_s == pytest.approx(0.0)
    assert final_velocity.down_m_s == pytest.approx(0.0)


@pytest.mark.parametrize("speed", [1.0, 3.0, 5.0])
def test_precision_move_speed_bounds_long_and_diagonal_requests(speed):
    import math
    velocity = _build_velocity_vector(100, -40, 25, speed)
    assert math.sqrt(sum(v*v for v in velocity)) == pytest.approx(speed)


def test_precision_move_has_no_minimum_speed_oscillation_near_target():
    assert _build_velocity_vector(.01, 0, 0, 5) == pytest.approx((.005, 0, 0))
    assert _build_velocity_vector(0, 0, 0, 5) == (0, 0, 0)


def test_precision_move_damping_brakes_existing_motion_before_arrival():
    assert _build_velocity_vector(5, 0, 0, 5, (5, 0, 0))[0] == pytest.approx(.75)
    assert _build_velocity_vector(0, 0, 0, 5, (1, 0, 0))[0] < 0
    with pytest.raises(ValueError, match="finite"):
        _build_velocity_vector(1, 0, 0, 5, (float('nan'), 0, 0))


@pytest.mark.asyncio
async def test_precision_move_requires_payload():
    context = ActionExecutionContext(drone=_DummyDrone(), hw_id="1", logger=MagicMock())
    invocation = ActionInvocation(action="precision_move", request_payload=None)

    with pytest.raises(ValueError, match="requires --request-json or --request-file"):
        await precision_move(context, invocation)


@pytest.mark.asyncio
async def test_precision_move_cancellation_stops_offboard(monkeypatch):
    monkeypatch.setattr("src.action_runners.precision_move._read_local_move_snapshot",
                        lambda: LocalMoveSnapshot(0, 0, -2, 0, True, True, "OFFBOARD"))
    monkeypatch.setattr("src.action_runners.precision_move._read_local_relative_altitude", lambda: 2)
    monkeypatch.setattr("src.action_runners.precision_move._load_offboard_types",
                        lambda: (_DummyOffboardError, _DummyPositionNedYaw, _DummyVelocityNedYaw))
    drone = _DummyDrone()
    async def cancel(_velocity):
        raise asyncio.CancelledError()
    drone.offboard.set_velocity_ned = cancel
    invocation = ActionInvocation(action="precision_move", request_payload={
        "frame": "ned", "translation_m": {"north": 40}, "speed_m_s": 5})
    with pytest.raises(asyncio.CancelledError):
        await precision_move(ActionExecutionContext(drone=drone, hw_id="1", logger=MagicMock()), invocation)
    assert drone.offboard.stopped


@pytest.mark.parametrize('threshold,observed,blocked', [
    (0.8, 0.5, True), (0.2, 0.25, False), (0.3, 0.3, True), (0.3, 0.31, False),
])
@pytest.mark.asyncio
async def test_native_airborne_check_uses_the_threshold_advertised_by_gcs(monkeypatch, threshold, observed, blocked):
    from unittest.mock import AsyncMock
    import importlib
    runner = importlib.import_module('src.action_runners.precision_move')
    from api_routes.commands import _build_precision_move_policy_payload

    monkeypatch.setattr(runner.Params, 'PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M', threshold)
    policy = _build_precision_move_policy_payload(runner.Params)
    assert policy['limits']['min_airborne_altitude_m'] == threshold
    monkeypatch.setattr(runner, '_read_local_move_snapshot',
                        lambda: LocalMoveSnapshot(0, 0, -observed, 0, True, True, 'HOLD'))
    monkeypatch.setattr(runner, '_read_local_relative_altitude', lambda: observed)
    reached_offboard = AsyncMock(side_effect=RuntimeError('test stopped before Offboard'))
    monkeypatch.setattr(runner, '_start_offboard_with_retry', reached_offboard)
    drone = _DummyDrone()
    invocation = ActionInvocation(action='precision_move', request_payload={
        'frame': 'ned', 'translation_m': {'north': 1},
    })
    context = ActionExecutionContext(drone=drone, hw_id='1', logger=MagicMock())
    if blocked:
        with pytest.raises(ValueError, match='requires the drone to be airborne'):
            await precision_move(context, invocation)
        reached_offboard.assert_not_called()
    else:
        with pytest.raises(RuntimeError, match='test stopped before Offboard'):
            await precision_move(context, invocation)
        reached_offboard.assert_awaited_once()
    assert not drone.offboard.started and not drone.offboard.commands


@pytest.mark.asyncio
@pytest.mark.parametrize("stalled", [False, True])
async def test_managed_return_brakes_inside_pad_without_precise_altitude_or_yaw(monkeypatch, stalled):
    from unittest.mock import AsyncMock
    import importlib
    runner = importlib.import_module("src.action_runners.precision_move")
    inside = (LocalMoveSnapshot(3.2, 0, -7.5, 107, True, True, "OFFBOARD"), (.8, 0))
    centered = (LocalMoveSnapshot(3.9, 0, -7.5, 107, True, True, "OFFBOARD"), (.1, 0))
    # A finite stream inside the outer radius must suffice even if progress stops.
    snapshots = iter([
        (LocalMoveSnapshot(0, 0, -7, 90, True, True, "HOLD"), (4, 0)),
        inside, *([inside] * 80 if stalled else [centered]),
    ])
    monkeypatch.setattr(runner, "_launch_snapshot", lambda state, step: next(snapshots))
    monkeypatch.setattr(runner, "_local_get_json", lambda route: {})
    monkeypatch.setattr(runner, "verify_return_step", AsyncMock())
    release = AsyncMock()
    monkeypatch.setattr(runner, "_release_launch_move", release)
    monkeypatch.setattr(runner, "_load_offboard_types",
                        lambda: (_DummyOffboardError, _DummyPositionNedYaw, _DummyVelocityNedYaw))
    drone = _DummyDrone()
    context = ActionExecutionContext(drone=drone, hw_id="1", logger=MagicMock())
    await precision_move(context, ActionInvocation(action="precision_move", request_payload={
        "precision_move": {"frame": "launch", "translation_m": {}, "speed_m_s": 1.0, "position_tolerance_m": 1.0},
        "swarm_return_step": {"hw_id": "1", "guard": {"formation_phase": "leader_home"}},
    }))
    release.assert_awaited_once()
    assert all(v.east_m_s == v.down_m_s == 0 for _, v in drone.offboard.commands)
    assert any(v.north_m_s > 0 for _, v in drone.offboard.commands)
    assert abs(drone.offboard.commands[-1][1].north_m_s) <= runner.Params.PRECISION_MOVE_SETTLE_SPEED_MPS
