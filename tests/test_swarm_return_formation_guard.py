"""Formation return preserves following; automatic Land still yields to takeover."""
import time
import pytest
from pydantic import ValidationError
from src.swarm_return_guard import ReturnGuard, require_control
from src.action_runners.precision_move import _launch_snapshot


def guard(**changes):
    return ReturnGuard(formation_phase='land', expected_control_command_id='swarm',
        expected_mode='OFFBOARD', expires_at_ms=int(time.time()*1000)+30000, **changes)


def test_formation_land_needs_no_global_fix_or_follower_position():
    require_control(dict(hw_id='2', last_control_command_id='swarm', flight_mode='OFFBOARD'), '2', guard())


@pytest.mark.parametrize('change', [dict(last_control_command_id='pilot'), dict(flight_mode='POSITION'), dict(hw_id='3')])
def test_formation_land_yields_to_new_owner_or_pilot_mode(change):
    state=dict(hw_id='2', last_control_command_id='swarm', flight_mode='OFFBOARD')
    with pytest.raises(ValueError):
        require_control({**state, **change}, '2', guard())


def test_legacy_and_home_move_still_require_a_real_launch_reference():
    with pytest.raises(ValidationError):
        ReturnGuard(expected_control_command_id='swarm', expected_mode='HOLD', expires_at_ms=100)
    with pytest.raises(ValidationError):
        ReturnGuard(formation_phase='leader_home', expected_control_command_id='swarm', expected_mode='HOLD', expires_at_ms=100)


def test_land_admission_and_actuation_bind_different_expected_command_ids():
    require_control(dict(hw_id='2', last_control_command_id='land-command', flight_mode='HOLD'),
        '2', guard(), command_id='land-command', modes={'HOLD'})


def test_guard_cannot_combine_formation_with_fallback_or_initial_hold():
    for flag in ('fallback','initial_hold'):
        with pytest.raises(ValidationError): guard(**{flag:True})


def test_leader_home_keeps_the_existing_swarm_role_during_native_move():
    from tests.test_swarm_return_contract import snapshot
    now = int(time.time() * 1000)
    state = snapshot(
        last_control_command_id='home-move', smart_swarm_active=True,
        follow_mode=0, flight_mode='OFFBOARD',
        local_position_timestamp_ms=now, attitude_timestamp_ms=now,
        local_position_north=3., local_position_east=0.,
        local_position_down=-4., yaw=45.,
    )
    step = dict(hw_id='1', command_id='home-move', guard=dict(
        flight_id='flight', formation_phase='leader_home',
        launch_north_m=0., launch_east_m=0.,
    ))
    actual, displacement = _launch_snapshot(state, step)
    assert actual.down_m == -4. and actual.yaw_deg == 45.
    assert displacement == pytest.approx((0., 0.))
    assert state['smart_swarm_active'] is True
    for changed in (dict(follow_mode=1), dict(last_control_command_id='pilot')):
        with pytest.raises(ValueError, match='superseded'):
            _launch_snapshot({**state, **changed}, step)


@pytest.mark.parametrize('mission', [102, 104, 112])
def test_formation_land_guard_cannot_be_reused_for_other_actions(mission):
    from src.command_contract import SubmitCommandRequest
    with pytest.raises(ValidationError):
        SubmitCommandRequest(mission_type=mission, target_drone_ids=['2'],
            swarm_return_guards={'2': guard()})
