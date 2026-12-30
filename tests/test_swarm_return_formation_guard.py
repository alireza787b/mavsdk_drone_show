"""Formation return preserves following; automatic Land still yields to takeover."""
import time
import os
from contextlib import contextmanager
from types import SimpleNamespace
import pytest
from pydantic import ValidationError
from src.swarm_return_guard import ReturnGuard, require_control, admit_return_guard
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


@contextmanager
def native_follower_record(hw='2', follow='1', mode='HOLD', command_id='swarm'):
    from src.swarm_runtime_state import create_swarm_reentry_context, publish_swarm_follower_mode
    with create_swarm_reentry_context() as context:
        publish_swarm_follower_mode(context.fileno(), hw_id=hw, follow=follow,
            mode=mode, observed_at=time.monotonic())
        yield SimpleNamespace(command_id=command_id, mission_type=2, superseded=False,
            control_release=None, process=SimpleNamespace(pid=os.getpid(), returncode=None),
            swarm_reentry_context=context)


@pytest.mark.parametrize('actual,cached', [('HOLD','OFFBOARD'), ('OFFBOARD','HOLD'), ('HOLD','HOLD'), ('OFFBOARD','OFFBOARD')])
def test_native_mode_binding_handles_owned_transitions_without_mutating_the_request(actual, cached):
    received = guard()
    state = dict(hw_id='2', follow_mode=1, last_control_command_id='swarm', flight_mode=cached)
    with native_follower_record(mode=actual) as record:
        admitted = admit_return_guard(state, '2', received, records=[record])
    assert admitted.expected_mode == actual
    assert received.expected_mode == 'OFFBOARD' and state['flight_mode'] == cached


@pytest.mark.parametrize('changed', [dict(flight_mode='POSITION'), dict(flight_mode='RETURN'),
    dict(last_control_command_id='newer'), dict(hw_id='3'), dict(follow_mode=0)])
def test_current_native_proof_cannot_override_a_pilot_identity_or_role_change(changed):
    state=dict(hw_id='2', follow_mode=1, last_control_command_id='swarm', flight_mode='OFFBOARD')
    with native_follower_record() as record, pytest.raises(ValueError):
        admit_return_guard({**state, **changed}, '2', guard(), records=[record])


def test_missing_or_ambiguous_follower_proof_cannot_admit_an_automatic_land():
    state=dict(hw_id='2', follow_mode=1, last_control_command_id='swarm', flight_mode='HOLD')
    with pytest.raises(ValueError):
        admit_return_guard(state, '2', guard())
    with native_follower_record() as record, pytest.raises(ValueError):
        admit_return_guard(state, '2', guard(), records=[record, record])


@pytest.mark.asyncio
@pytest.mark.parametrize('native_mode,accepted', [('HOLD',True), ('POSITION',False)])
async def test_land_checks_fresh_px4_mode_after_release_instead_of_cached_heartbeat(monkeypatch, native_mode, accepted):
    import importlib
    from unittest.mock import AsyncMock
    runner=importlib.import_module('src.action_runners.precision_move')
    monkeypatch.setattr(runner, '_local_get_json', lambda route: dict(hw_id='2',
        last_control_command_id='land', flight_mode='OFFBOARD'))
    monkeypatch.setattr(runner, '_observed_mode', AsyncMock(return_value=native_mode))
    step=dict(hw_id='2', command_id='land', guard={**guard().model_dump(), 'expected_mode':'HOLD'})
    if accepted:
        await runner.verify_return_step(step, releasing=True, drone=object())
    else:
        with pytest.raises(ValueError):
            await runner.verify_return_step(step, releasing=True, drone=object())


@pytest.mark.parametrize("transit_ms", [None, 40, 350])
def test_api_keeps_wire_identity_and_installs_the_locally_admitted_mode(
    test_client, api_server, mock_drone_config, mock_drone_communicator, monkeypatch, transit_ms,
):
    from src import swarm_return_timing
    from tests.test_drone_api_http import _set_fresh_airborne_state
    from src.drone_setup import DroneSetup
    import json
    _set_fresh_airborne_state(mock_drone_config)
    hw=str(mock_drone_config.hw_id)
    follow='2' if hw != '2' else '1'
    state=dict(hw_id=hw, follow_mode=follow, last_control_command_id='swarm', flight_mode='HOLD')
    mock_drone_communicator.get_drone_state.return_value=state
    payload=dict(command_id='owned-land', target_hw_id=hw, mission_type=101, trigger_time=0,
        swarm_return_guards={hw:guard().model_dump()})
    if transit_ms is not None:
        now = time.time_ns() // 1_000_000
        payload["swarm_return_guards"][hw]["land_timing"] = dict(
            issued_at_ms=now, target_at_ms=now+3500, max_wait_ms=2000,
        )
        wall, mono = now + transit_ms, 10000
        monkeypatch.setattr(swarm_return_timing, "time", SimpleNamespace(
            time_ns=lambda: wall * 1_000_000, monotonic_ns=lambda: mono * 1_000_000,
        ))
        evaluate = api_server._evaluate_launch_commit_admission

        async def delayed_admission(*args):
            nonlocal wall, mono
            wall += 500
            mono += 500
            return await evaluate(*args)

        monkeypatch.setattr(api_server, "_evaluate_launch_commit_admission", delayed_admission)
    with native_follower_record(hw=hw, follow=follow) as record:
        mock_drone_config.drone_setup=SimpleNamespace(running_processes={'swarm':record})
        result=test_client.post('/api/v1/drone/commands', json=payload)
        assert result.status_code == 200 and result.json()['status'] == 'accepted', result.text
        installed=mock_drone_communicator.process_command.call_args.args[0]
        assert installed['swarm_return_guards'][hw]['expected_mode'] == 'OFFBOARD'
        step=mock_drone_config.swarm_return_step
        assert step['guard']['expected_mode'] == 'HOLD'
        if transit_ms is not None:
            assert step["guard"]["land_timing"] == payload["swarm_return_guards"][hw]["land_timing"]
            # Slow local processing consumes the wait. Slow ingress skips timing.
            expected = 13460 if transit_ms == 40 else None
            assert step["land_deadline_monotonic_ms"] == expected
            # A duplicate that now appears timely must not refresh either result.
            wall = now + 5
        else:
            assert "land_deadline_monotonic_ms" not in step
            assert "land_timing" not in installed["swarm_return_guards"][hw]
        setup=SimpleNamespace(drone_config=mock_drone_config)
        args=DroneSetup._conditional_return_args(setup,'land')
        assert json.loads(args[2])['swarm_return_step']==step
        retry=test_client.post('/api/v1/drone/commands',json=payload)
        assert retry.status_code == 200 and retry.json()['status'] == 'accepted'
        assert mock_drone_communicator.process_command.call_count == 1
        assert mock_drone_config.swarm_return_step is step
        if transit_ms is not None:
            assert step["land_deadline_monotonic_ms"] == expected


@pytest.mark.asyncio
async def test_native_pending_transition_waits_briefly_then_rechecks_current_owner():
    import asyncio
    from src.swarm_return_guard import settle_follower_land_guard
    from src.swarm_runtime_state import publish_swarm_follower_mode
    state=dict(hw_id='2', follow_mode=1, last_control_command_id='swarm', flight_mode='HOLD')
    with native_follower_record(mode=None) as record:
        async def settle():
            await asyncio.sleep(.02)
            publish_swarm_follower_mode(record.swarm_reentry_context.fileno(),
                hw_id='2', follow='1', mode='HOLD', observed_at=time.monotonic())
        publisher=asyncio.create_task(settle())
        await settle_follower_land_guard(guard(), '2', lambda:state, lambda:[record])
        await publisher
        assert admit_return_guard(state,'2',guard(),records=[record]).expected_mode=='HOLD'


@pytest.mark.asyncio
async def test_pending_transition_never_blocks_a_new_pilot_command():
    import asyncio
    from src.swarm_return_guard import settle_follower_land_guard
    state=dict(hw_id='2', follow_mode=1, last_control_command_id='swarm', flight_mode='HOLD')
    with native_follower_record(mode=None) as record:
        async def override():
            await asyncio.sleep(.02)
            state.update(last_control_command_id='pilot-command', flight_mode='POSITION')
        newer=asyncio.create_task(override())
        started=time.monotonic()
        await settle_follower_land_guard(guard(), '2', lambda:state, lambda:[record])
        await newer
        assert time.monotonic()-started < .5
        with pytest.raises(ValueError):
            admit_return_guard(state,'2',guard(),records=[record])


@pytest.mark.asyncio
async def test_pending_transition_has_a_bounded_existing_mode_observation_deadline(monkeypatch):
    from src.swarm_return_guard import settle_follower_land_guard
    import smart_swarm_src.control_authority as authority
    monkeypatch.setattr(authority,'MODE_OBSERVATION_TIMEOUT_SEC',.03)
    state=dict(hw_id='2', follow_mode=1, last_control_command_id='swarm', flight_mode='HOLD')
    with native_follower_record(mode=None) as record:
        started=time.monotonic()
        await settle_follower_land_guard(guard(),'2',lambda:state,lambda:[record])
        assert .02 <= time.monotonic()-started < .5
        with pytest.raises(ValueError):
            admit_return_guard(state,'2',guard(),records=[record])


@pytest.mark.asyncio
async def test_land_rechecks_owner_after_px4_await_and_never_uses_an_old_owner(monkeypatch):
    import importlib
    runner=importlib.import_module('src.action_runners.precision_move')
    state=dict(hw_id='2', last_control_command_id='land', flight_mode='HOLD')
    async def override_during_read(drone):
        state['last_control_command_id']='pilot-command'
        return 'HOLD'
    monkeypatch.setattr(runner,'_local_get_json',lambda route:dict(state))
    monkeypatch.setattr(runner,'_observed_mode',override_during_read)
    step=dict(hw_id='2',command_id='land',guard={**guard().model_dump(),'expected_mode':'HOLD'})
    with pytest.raises(ValueError,match='control changed'):
        await runner.verify_return_step(step,releasing=True,drone=object())


@pytest.mark.asyncio
@pytest.mark.parametrize('observed,accepted', [('POSCTL',True), ('HOLD',False)])
async def test_leader_already_home_keeps_its_exact_position_mode(monkeypatch, observed, accepted):
    import importlib
    from unittest.mock import AsyncMock
    from src.px4_flight_modes import canonical_px4_mode_name
    runner=importlib.import_module('src.action_runners.precision_move')
    monkeypatch.setattr(runner,'_local_get_json',lambda route:dict(hw_id='1',
        last_control_command_id='land', flight_mode='POSITION'))
    monkeypatch.setattr(runner,'_observed_mode',AsyncMock(return_value=canonical_px4_mode_name(observed)))
    step=dict(hw_id='1',command_id='land',guard={**guard().model_dump(),'expected_mode':'POSITION'})
    if accepted:
        await runner.verify_return_step(step,releasing=True,drone=object())
    else:
        with pytest.raises(ValueError):
            await runner.verify_return_step(step,releasing=True,drone=object())
