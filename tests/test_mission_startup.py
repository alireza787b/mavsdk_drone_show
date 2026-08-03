import asyncio
import math
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.modules.setdefault("psutil", MagicMock())
sys.modules.setdefault("requests", MagicMock())
mavsdk_module = types.ModuleType("mavsdk_grpc")
mavsdk_module.System = MagicMock()
mavsdk_module.__path__ = []
sys.modules.setdefault("mavsdk_grpc", mavsdk_module)
sys.modules.setdefault("mavsdk_grpc.system", types.SimpleNamespace(System=MagicMock()))
offboard_module = types.ModuleType("mavsdk_grpc.offboard")
class _DummyOffboardError(Exception):
    pass

for name in (
    "PositionNedYaw",
    "VelocityBodyYawspeed",
    "PositionGlobalYaw",
    "VelocityNedYaw",
    "AccelerationNed",
):
    setattr(offboard_module, name, MagicMock())
offboard_module.OffboardError = _DummyOffboardError
sys.modules.setdefault("mavsdk_grpc.offboard", offboard_module)
telemetry_module = types.ModuleType("mavsdk_grpc.telemetry")
telemetry_module.FlightMode = types.SimpleNamespace(
    HOLD=types.SimpleNamespace(name="HOLD"),
    RETURN_TO_LAUNCH=types.SimpleNamespace(name="RETURN_TO_LAUNCH"),
)
telemetry_module.LandedState = types.SimpleNamespace(LANDING="LANDING", ON_GROUND="ON_GROUND")
sys.modules.setdefault("mavsdk_grpc.telemetry", telemetry_module)
class _DummyActionError(Exception):
    pass

sys.modules.setdefault("mavsdk_grpc.action", types.SimpleNamespace(ActionError=_DummyActionError))

from src import mission_startup  # noqa: E402 - dependency stubs must be installed first


def _health(**overrides):
    base = {
        "is_armable": True,
        "is_global_position_ok": True,
        "is_home_position_ok": True,
        "is_local_position_ok": True,
        "is_gyrometer_calibration_ok": True,
        "is_accelerometer_calibration_ok": True,
        "is_magnetometer_calibration_ok": True,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _health_stream(samples):
    async def _stream():
        for sample in samples:
            yield sample
    return _stream


def _battery(*, remaining_percent=80.0, voltage_v=16.0):
    return SimpleNamespace(
        remaining_percent=remaining_percent,
        voltage_v=voltage_v,
    )


def _battery_stream(samples):
    async def _stream():
        for sample in samples:
            yield sample
    return _stream


async def _connected_stream():
    yield SimpleNamespace(is_connected=True)
    await asyncio.Event().wait()


def _connected_drone():
    drone = MagicMock()
    drone.core.connection_state = _connected_stream
    return drone


@pytest.mark.asyncio
@pytest.mark.parametrize("armed,landed,ready", [(False, "ON_GROUND", True),
    (True, "ON_GROUND", False), (False, "IN_AIR", False), (False, "UNKNOWN", False)])
@pytest.mark.parametrize('mission_type', [10, 4])
async def test_takeoff_probe_requires_native_ground_without_altitude_stream(armed, landed, ready, mission_type):
    drone = _connected_drone()
    drone.telemetry.health = _health_stream([_health()])
    drone.telemetry.battery = _battery_stream([_battery()])
    drone.telemetry.armed = _health_stream([armed])
    drone.telemetry.landed_state = _health_stream([SimpleNamespace(name=landed)])
    result = await mission_startup.probe_offboard_armability(
        drone, require_global_position=False, mission_type=mission_type, timeout=0.02,
    )
    assert result["ready"] is ready
    assert result["observation"]["mission_type"] == mission_type
    assert result["observation"]["admission"]["ready"] is ready
    assert result["require_global_position"] is False
    drone.telemetry.position.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('armed,landed,connected', [(False, 'ON_GROUND', True),
    (True, 'ON_GROUND', True), (False, 'IN_AIR', True), (False, 'UNKNOWN', True),
    (None, 'ON_GROUND', True), (False, None, True), (False, 'ON_GROUND', False)])
async def test_native_ground_start_requires_coherent_native_proof_without_control(armed, landed, connected):
    drone = _connected_drone()
    async def connection():
        yield SimpleNamespace(is_connected=connected)
        await asyncio.Event().wait()
    drone.core.connection_state = connection
    drone.telemetry.armed = _health_stream([] if armed is None else [armed])
    drone.telemetry.landed_state = _health_stream([] if landed is None else [SimpleNamespace(name=landed)])
    if armed is False and landed == 'ON_GROUND' and connected:
        assert (await mission_startup.require_native_ground_start(drone, timeout=.02))['ready'] is True
    else:
        with pytest.raises(mission_startup.GroundStartRejected):
            await mission_startup.require_native_ground_start(drone, timeout=.02)
    assert drone.action.mock_calls == []
    assert drone.offboard.mock_calls == []
    drone.telemetry.position.assert_not_called()


@pytest.mark.asyncio
async def test_native_ground_observation_failure_is_preownership_rejection(monkeypatch):
    monkeypatch.setattr(mission_startup, 'observe_authoritative_vehicle_state',
        AsyncMock(side_effect=OSError('no telemetry')))
    drone = _connected_drone()
    with pytest.raises(mission_startup.GroundStartRejected, match='aircraft state is unavailable'):
        await mission_startup.require_native_ground_start(drone)
    assert drone.action.mock_calls == []
    assert drone.offboard.mock_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("remaining", [12.0, None, 80.0])
@pytest.mark.parametrize("health", [None, _health(is_armable=False, is_home_position_ok=False)])
async def test_diagnostics_cannot_veto_admission(remaining, health):
    drone = _connected_drone()
    drone.telemetry.health = _health_stream([] if health is None else [health])
    drone.telemetry.battery = _battery_stream([_battery(remaining_percent=remaining)])
    drone.telemetry.armed = _health_stream([False])
    drone.telemetry.landed_state = _health_stream([SimpleNamespace(name="ON_GROUND")])
    result = await mission_startup.probe_offboard_armability(
        drone, require_global_position=True, mission_type=10, timeout=0.1,
    )
    assert result["ready"] is True
    observation = result["observation"]
    assert observation["valid_until_ms"] > observation["observed_at_ms"]
    assert observation["launch_admission"]["status"] == "ready"
    assert observation["blockers"] == []
    assert result["battery"]["remaining_percent"] == remaining
    assert all(finding["source"] == "mds_observation" for finding in observation["findings"])
    if remaining != 80.0:
        assert any(finding["code"] == "battery_observation" for finding in observation["findings"])


@pytest.mark.asyncio
async def test_ground_admission_missing_state_is_unavailable():
    drone = _connected_drone()
    drone.telemetry.health = _health_stream([_health()])
    drone.telemetry.battery = _battery_stream([_battery()])
    drone.telemetry.armed = _health_stream([False])
    drone.telemetry.landed_state = _health_stream([])
    result = await mission_startup.probe_offboard_armability(
        drone, require_global_position=True, mission_type=10, timeout=0.03,
    )
    observation = result["observation"]
    assert observation["launch_admission"]["status"] == "unavailable"
    assert observation["valid_until_ms"] == 0


@pytest.mark.asyncio
async def test_px4_denial_retries_without_health_or_battery(monkeypatch):
    drone = _connected_drone()
    denied = _DummyActionError("COMMAND_DENIED")
    monkeypatch.setattr(mission_startup, "ActionError", _DummyActionError)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_RETRY_DELAY_SEC", 0)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_DENIAL_DIAGNOSTIC_SEC", 0)
    drone.action.arm = AsyncMock(side_effect=[denied, None])
    await mission_startup.arm_with_px4(drone)
    assert drone.action.arm.await_count == 2
    drone.telemetry.health.assert_not_called()
    drone.telemetry.battery.assert_not_called()


@pytest.mark.asyncio
async def test_px4_denial_is_source_labeled_and_only_current_attempt_text_is_used(monkeypatch):
    drone = _connected_drone()

    async def status_text():
        yield SimpleNamespace(text="Preflight Fail: EKF missing data", type="WARNING")
        await asyncio.Event().wait()

    drone.telemetry.status_text = status_text
    drone.action.arm = AsyncMock(side_effect=_DummyActionError("COMMAND_DENIED"))
    monkeypatch.setattr(mission_startup, "ActionError", _DummyActionError)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_MAX_ATTEMPTS", 1)
    with pytest.raises(mission_startup.LaunchPreflightError) as failure:
        await mission_startup.arm_with_px4(drone)
    assert failure.value.code == "ARM_COMMAND_DENIED"
    assert failure.value.source == "px4"
    assert "EKF missing data" in failure.value.evidence[0]["text"]


@pytest.mark.asyncio
async def test_ambiguous_arm_acknowledgement_is_never_replayed(monkeypatch):
    drone = _connected_drone()
    drone.action.arm = AsyncMock(side_effect=asyncio.TimeoutError)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_MAX_ATTEMPTS", 3)
    with pytest.raises(mission_startup.ArmOutcomeUnknown):
        await mission_startup.arm_with_px4(drone)
    drone.action.arm.assert_awaited_once()


@pytest.mark.asyncio
async def test_ground_state_checked_again_before_explicit_denial_retry(monkeypatch):
    drone = _connected_drone()
    monkeypatch.setattr(mission_startup, "ActionError", _DummyActionError)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_RETRY_DELAY_SEC", 0)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_DENIAL_DIAGNOSTIC_SEC", 0)
    ground = AsyncMock(side_effect=[None, mission_startup.GroundStartRejected()])
    monkeypatch.setattr(mission_startup, "require_native_ground_start", ground)
    drone.action.arm = AsyncMock(side_effect=_DummyActionError("COMMAND_DENIED"))
    with pytest.raises(mission_startup.GroundStartRejected):
        await mission_startup.arm_with_px4(drone, ground_start=True)
    assert ground.await_count == 2
    drone.action.arm.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("armed", "landed", "disarms"), [
    (True, "ON_GROUND", True),
    (False, "ON_GROUND", False),
    (True, "IN_AIR", False),
    (True, None, False),
])
async def test_uncertain_arm_ground_recovery_requires_fresh_armed_and_landed_state(monkeypatch, armed, landed, disarms):
    from src.action_safety import SafetySnapshot

    drone = _connected_drone()
    drone.action.disarm = AsyncMock()
    snapshot = SafetySnapshot.from_values(
        armed=armed, landed_state=landed, connection_live=True, relative_altitude_m=None,
    )
    monkeypatch.setattr(mission_startup, "observe_authoritative_vehicle_state", AsyncMock(return_value=snapshot))
    await mission_startup.disarm_after_unknown_arm(drone, MagicMock())
    assert drone.action.disarm.await_count == int(disarms)


def test_positive_finite_float_helper_rejects_nonfinite():
    assert mission_startup._positive_finite_float(float("nan"), 15.0) == 15.0
    assert mission_startup._positive_finite_float(float("inf"), 15.0) == 15.0
    assert mission_startup._positive_finite_float(-1.0, 15.0) == 15.0
    assert mission_startup._positive_finite_float("nope", 15.0) == 15.0
    assert mission_startup._positive_finite_float(3.5, 15.0) == 3.5


def test_non_negative_finite_float_helper_allows_zero():
    assert mission_startup._non_negative_finite_float(0.0, 2.0) == 0.0
    assert mission_startup._non_negative_finite_float(float("nan"), 2.0) == 2.0
    assert mission_startup._non_negative_finite_float(float("-inf"), 2.0) == 2.0


@pytest.mark.asyncio
async def test_probe_offboard_armability_falls_back_from_nonfinite_timeout(monkeypatch):
    drone = _connected_drone()
    drone.telemetry.health = _health_stream([_health()])
    drone.telemetry.battery = _battery_stream([_battery()])
    drone.telemetry.armed = _health_stream([])
    drone.telemetry.landed_state = _health_stream([])
    monkeypatch.setattr(mission_startup.Params, "LIVE_ARMABILITY_PROBE_TIMEOUT_SEC", float("inf"))

    original = mission_startup._positive_finite_float

    def _fast_default(value, default):
        result = original(value, default)
        try:
            parsed = float(value)
            bad = not (math.isfinite(parsed) and parsed > 0)
        except (TypeError, ValueError):
            bad = True
        if bad:
            return 0.05 if float(default) >= 1.0 else 0.01
        return result

    monkeypatch.setattr(mission_startup, "_positive_finite_float", _fast_default)

    result = await mission_startup.probe_offboard_armability(
        drone,
        require_global_position=True,
        mission_type=10,
    )
    assert result["timed_out"] is True
    assert result["ready"] is False


def test_arm_with_px4_uses_finite_arm_timeout_budget(monkeypatch):
    drone = MagicMock()
    drone.action.arm = AsyncMock(return_value=None)

    async def _status_text_stream():
        await asyncio.Event().wait()
        yield  # pragma: no cover

    drone.telemetry.status_text = _status_text_stream
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_RETRY_DELAY_SEC", float("nan"))
    monkeypatch.setattr(mission_startup.Params, "OFFBOARD_ARM_ACTION_TIMEOUT_SEC", float("inf"))
    captured = {}
    real_wait_for = asyncio.wait_for

    async def _capture(awaitable, timeout):
        captured["timeout"] = timeout
        return await real_wait_for(awaitable, timeout)

    monkeypatch.setattr(mission_startup.asyncio, "wait_for", _capture)
    asyncio.run(mission_startup.arm_with_px4(drone))
    assert math.isfinite(captured["timeout"])
    assert captured["timeout"] >= 1.0

