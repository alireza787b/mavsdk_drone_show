import time
import pytest
from pydantic import ValidationError

from src.command_contract import DroneCommandRequest, SubmitCommandRequest
from src.swarm_return_guard import ReturnGuard, require_control, horizontal_offset


def snapshot(**changes):
    now = int(time.time() * 1000)
    return dict(
        dict(
            hw_id=1,
            launch_reference=dict(flight_id="flight", hw_id=1, latitude=47.0, longitude=8.0),
            last_control_command_id="session",
            flight_mode="HOLD",
            landed_state=2,
            is_armed=True,
            system_status=4,
            smart_swarm_active=False,
            heartbeat_timestamp_ms=now,
            landed_state_timestamp_ms=now,
            global_position_timestamp_ms=now,
            global_position_valid=True,
            position_lat=47.0,
            position_long=8.0,
            velocity_north=0.0,
            velocity_east=0.0,
            velocity_down=0.0,
        ),
        **changes,
    )


def guard(**changes):
    return ReturnGuard(
        **dict(
            dict(
                flight_id="flight",
                expected_control_command_id="session",
                expected_mode="HOLD",
                expires_at_ms=int(time.time() * 1000) + 5000,
                latitude=47.0,
                longitude=8.0,
                radius_m=0.8,
            ),
            **changes,
        )
    )


def test_guard_bound_to_exact_command_and_aircraft():
    command = SubmitCommandRequest(
        mission_type=112,
        target_drone_ids=["1"],
        precision_move={"frame": "launch", "translation_m": {}},
        swarm_return_guards={"1": guard()},
    )
    wire = command.to_drone_payload(command_id="move")
    assert (
        DroneCommandRequest(**wire, target_hw_id="1").swarm_return_guards["1"]
        == command.swarm_return_guards["1"]
    )
    for changes in [
        dict(swarm_return_guards=None),
        dict(target_hw_id="2"),
        dict(precision_move={"frame": "launch", "translation_m": {"east": 3}}),
    ]:
        with pytest.raises(ValidationError):
            DroneCommandRequest(**{**wire, "target_hw_id": "1", **changes})
    with pytest.raises(ValidationError):
        SubmitCommandRequest(
            mission_type=101, target_drone_ids=["1", "2"], swarm_return_guards={"1": guard()}
        )


@pytest.mark.parametrize(
    "change",
    [
        dict(last_control_command_id="pilot"),
        dict(system_status=5),
        dict(system_status=None),
        dict(smart_swarm_active=True),
        dict(flight_mode="RETURN"),
        dict(flight_mode="LAND"),
        dict(flight_mode="POSITION"),
        dict(is_armed=False),
        dict(landed_state=4),
        dict(global_position_timestamp_ms=0),
        dict(launch_reference=None),
        dict(position_lat=float("nan")),
        dict(position_long=8.001),
        dict(velocity_east=2),
    ],
)
def test_conditional_native_command_fences_changed_evidence(change):
    require_control(snapshot(), "1", guard())
    with pytest.raises(ValueError):
        require_control(snapshot(**change), "1", guard())


def test_launch_target_direction_and_expiry():
    north, east = horizontal_offset(47.0001, 8.0001, 47, 8)
    assert 11 < north < 12 and 7 < east < 8
    with pytest.raises(ValueError, match="expired"):
        require_control(snapshot(), "1", guard(expires_at_ms=1))


def test_native_rejects_replaced_flight_before_install(
    test_client, mock_drone_config, mock_drone_communicator
):
    from tests.test_drone_api_http import _set_fresh_airborne_state

    _set_fresh_airborne_state(mock_drone_config)
    hw = str(mock_drone_config.hw_id)
    current = snapshot(last_control_command_id="newer", hw_id=int(hw))
    current["launch_reference"]["hw_id"] = int(hw)
    mock_drone_communicator.get_drone_state.return_value = current
    request = dict(
        command_id="reviewed-land",
        target_hw_id=hw,
        mission_type=101,
        trigger_time=0,
        swarm_return_guards={hw: guard().model_dump()},
    )
    result = test_client.post("/api/v1/drone/commands", json=request)
    assert result.status_code == 200 and result.json()["status"] == "rejected"
    assert "control changed" in result.json()["message"]
    mock_drone_communicator.process_command.assert_not_called()


@pytest.mark.asyncio
async def test_launch_rechecks_before_actuation_and_does_not_override_takeover(monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    import src.action_runners.precision_move as move

    step = dict(hw_id="1", command_id="move", guard=guard().model_dump())
    current = snapshot(last_control_command_id="move")
    monkeypatch.setattr(move, "_local_get_json", lambda _: current)
    await move.verify_return_step(step)
    current.update(flight_mode="RETURN")
    with pytest.raises(ValueError):
        await move.verify_return_step(step)
    drone = SimpleNamespace(offboard=AsyncMock())
    monkeypatch.setattr(move, "_observed_mode", AsyncMock(return_value="RETURN_TO_LAUNCH"))
    with pytest.raises(ValueError):
        await move._release_launch_move(drone, step, None, 0.0)
    drone.offboard.stop.assert_not_awaited()


def test_launch_target_uses_current_native_fix_not_review_delta():
    from src.action_runners.precision_move import _launch_snapshot

    now = int(time.time() * 1000)
    state = snapshot(
        last_control_command_id="move",
        position_lat=47.0001,
        yaw=12.0,
        attitude_timestamp_ms=now,
        local_position_timestamp_ms=now,
        local_position_north=100.0,
        local_position_east=0.0,
        local_position_down=-6.0,
    )
    step = dict(hw_id="1", command_id="move", guard=guard(launch_north_m=1.0).model_dump())
    native, delta = _launch_snapshot(state, step)
    assert native.north_m == 100 and -10.2 < delta[0] < -10.0
    state.update(position_lat=47.0)
    assert _launch_snapshot(state, step)[1] == pytest.approx((1.0, 0.0))


def test_fallback_requires_the_same_owner_and_no_failsafe_or_landing():
    fallback = guard(fallback=True, expected_mode="OFFBOARD")
    moving = snapshot(flight_mode="OFFBOARD", velocity_north=1.0, system_status=4)
    require_control(moving, "1", fallback)
    for change in (
        dict(last_control_command_id="new"),
        dict(landed_state=4),
        dict(flight_mode="RETURN"),
        dict(flight_mode="POSITION"),
        dict(system_status=5),
        dict(system_status=None),
    ):
        with pytest.raises(ValueError):
            require_control({**moving, **change}, "1", fallback)
    with pytest.raises(ValidationError):
        SubmitCommandRequest(mission_type=101, target_drone_ids=["1"], swarm_return_guards={"1": fallback})
    with pytest.raises(ValidationError):
        SubmitCommandRequest(mission_type=104, target_drone_ids=["1"], swarm_return_guards={"1": guard()})


def test_native_stages_guard_into_actual_action_args(mock_drone_config):
    import json
    from types import SimpleNamespace
    from src.drone_setup import DroneSetup

    mock_drone_config.current_command_id = "new"
    step = dict(command_id="new", hw_id="1", guard=guard().model_dump())
    mock_drone_config.swarm_return_step = step
    setup = SimpleNamespace(drone_config=mock_drone_config)
    args = DroneSetup._conditional_return_args(setup, "land")
    assert json.loads(args[2]) == {"swarm_return_step": step}
    mock_drone_config.current_command_id = "other"
    with pytest.raises(ValueError):
        DroneSetup._conditional_return_args(setup, "land")


@pytest.mark.asyncio
async def test_guarded_launch_pm_moves_towards_local_launch_then_releases_once(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from types import SimpleNamespace
    import src.action_runners.precision_move as move
    from src.action_runners.base import ActionInvocation, ActionExecutionContext
    from tests.test_precision_move_runner import _DummyPositionNedYaw, _DummyVelocityNedYaw, _DummyOffboard

    step = dict(hw_id="1", command_id="move", guard=guard().model_dump())
    drone = SimpleNamespace(offboard=_DummyOffboard())

    def observe(route):
        now = int(time.time() * 1000)
        return snapshot(
            last_control_command_id="move",
            flight_mode="OFFBOARD" if drone.offboard.started else "HOLD",
            position_lat=47.000004 if len(drone.offboard.commands) < 2 else 47.0,
            local_position_north=10.0,
            local_position_east=15.0,
            local_position_down=96.0 if drone.offboard.started else -4.0,
            position_alt=484.,
            yaw=45.0,
            local_position_timestamp_ms=now,
            attitude_timestamp_ms=now,
        )

    monkeypatch.setattr(move, "_local_get_json", observe)
    monkeypatch.setattr(
        move, "_load_offboard_types", lambda: (Exception, _DummyPositionNedYaw, _DummyVelocityNedYaw)
    )
    monkeypatch.setattr(move, "_observed_mode", AsyncMock(return_value="OFFBOARD"))
    monkeypatch.setattr(move, "_wait_until_hold_mode", AsyncMock())
    await move.precision_move(
        ActionExecutionContext(drone=drone, hw_id="1", logger=MagicMock()),
        ActionInvocation(
            action="precision_move",
            request_payload=dict(
                swarm_return_step=step,
                precision_move=dict(frame="launch", translation_m={}, timeout_sec=3.0, settle_time_sec=0.01),
            ),
        ),
    )
    assert drone.offboard.stopped
    assert drone.offboard.commands[1][1].north_m_s < 0
    assert all(v.down_m_s == 0 for _, v in drone.offboard.commands)
    move._wait_until_hold_mode.assert_awaited_once()


def test_only_initial_hold_can_stop_while_the_formation_moves():
    stop = guard(initial_hold=True, expected_mode="OFFBOARD")
    moving = snapshot(flight_mode="OFFBOARD", velocity_north=1.0, smart_swarm_active=True)
    require_control(moving, "1", stop)
    SubmitCommandRequest(mission_type=102, target_drone_ids=["1"], swarm_return_guards={"1": stop})
    for change in (
        dict(last_control_command_id="new"),
        dict(landed_state=4),
        dict(flight_mode="RETURN"),
        dict(flight_mode="POSITION"),
        dict(system_status=5),
        dict(system_status=None),
    ):
        with pytest.raises(ValueError):
            require_control({**moving, **change}, "1", stop)
    with pytest.raises(ValidationError):
        SubmitCommandRequest(mission_type=101, target_drone_ids=["1"], swarm_return_guards={"1": stop})


@pytest.mark.asyncio
async def test_fallback_does_not_override_hold_after_acceptance(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import actions
    import src.action_runners.precision_move as move

    step = dict(
        hw_id="1", command_id="rtl", guard=guard(expected_mode="OFFBOARD", fallback=True).model_dump()
    )
    monkeypatch.setattr(
        move, "_local_get_json", lambda _: snapshot(last_control_command_id="rtl", flight_mode="HOLD")
    )
    drone = SimpleNamespace(action=AsyncMock())
    drone.action.return_to_launch.side_effect = AssertionError("RTL would override Hold")
    with pytest.raises(ValueError, match="control changed"):
        await actions.return_rtl(drone, return_step=step)
    drone.action.return_to_launch.assert_not_awaited()
