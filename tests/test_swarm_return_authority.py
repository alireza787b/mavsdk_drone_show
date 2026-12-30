"""Return must use today's native owner without erasing unresolved history."""
import asyncio
import copy
import time

import pytest
from fastapi import HTTPException

from command_tracker import CommandTracker
from src.smart_swarm_contract import SwarmRuntimeReport
from tests.test_swarm_return_service import make_service, request


@pytest.mark.asyncio
@pytest.mark.parametrize('leader_jog', [False, True])
@pytest.mark.parametrize('stale_third', [False, True])
async def test_return_after_persisted_unreleased_previous_flight(tmp_path, monkeypatch, leader_jog, stale_third):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    snapshot = copy.deepcopy(service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]['params']['smart_swarm'])
    tracker = CommandTracker(state_dir=str(tmp_path / 'journal'))
    old = await tracker.create_command(2, ids, {'smart_swarm': snapshot})
    tracker._commands[old].timeout_at = int(time.time() * 1000) - 1
    await tracker.check_timeouts()
    tracker.close()
    tracker = CommandTracker(state_dir=str(tmp_path / 'journal'))
    try:
        # A previous operation remains retained after restart. New native proof,
        # not deletion of its audit record, establishes the current owner.
        if stale_third:
            ids = ids[:2]
            rows['3'].update(last_control_command_id=old, global_position_timestamp_ms=1)
        await asyncio.sleep(.002)
        current = await tracker.create_command(2, ids, {'smart_swarm': snapshot})
        await tracker.mark_submitted(current)
        capabilities = await tracker.get_callback_capabilities(current)
        for hw in ids:
            await tracker.record_swarm_runtime(SwarmRuntimeReport(
                command_id=current, hw_id=hw, runtime_id='process-' + hw,
                sequence=1, phase='ready', role='leader' if hw == '1' else 'follower',
                follow='0' if hw == '1' else '1', revision=snapshot['revision'],
            ), capabilities[hw])
        for hw in ids:
            await tracker.record_swarm_runtime(SwarmRuntimeReport(
                command_id=current, hw_id=hw, runtime_id='process-' + hw,
                sequence=2, phase='active' if hw == '1' else 'tracking',
                role='leader' if hw == '1' else 'follower',
                follow='0' if hw == '1' else '1', revision=snapshot['revision'],
            ), capabilities[hw])
            rows[hw]['last_control_command_id'] = current
        service.deps.get_command_tracker().get_control_relevant_commands.side_effect = tracker.get_control_relevant_commands
        assert {c['command_id'] for c in await tracker.get_control_relevant_commands()} == {old, current}
        if leader_jog:
            jog = await tracker.create_command(112, ['1'], {})
            await tracker.mark_submitted(jog)
            capability = (await tracker.get_callback_capabilities(jog))['1']
            await tracker.record_ack(jog, '1', category='accepted')
            await tracker.record_execution(jog, '1', success=True, callback_capability=capability)
            assert (await tracker.get_status(jog))['phase'] == 'terminal'
            rows['1']['last_control_command_id'] = jog
            for row in rows.values():
                row['heartbeat_timestamp_ms'] = int(time.time() * 1000)
        plan = await service.preview(ids)
        assert plan['target_drone_ids'] == ids
        assert plan['omitted_follower_ids'] == (['3'] if stale_third else [])
        assert await tracker.get_status(old) is not None
        assert not calls
    finally:
        tracker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['takeover', 'stopped', 'failed', 'review_required'])
async def test_native_active_flag_cannot_override_an_explicit_session_end(tmp_path, monkeypatch, phase):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['swarm_runtime']['nodes']['1']['phase'] = phase
    with pytest.raises(HTTPException):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
async def test_missing_ack_requires_an_engaged_matching_configuration(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['swarm_runtime']['nodes'].clear()
    command['params']['_swarm_engaged'] = False
    with pytest.raises(HTTPException):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
async def test_pending_override_invalidates_a_return_review(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    review = await request(service, ids)
    commands = service.deps.get_command_tracker().get_control_relevant_commands.return_value
    commands.append(dict(command_id='new-rtl', mission_type=104, target_drones=['2'],
                         phase='awaiting_ack', created_at=int(time.time() * 1000)))
    with pytest.raises(HTTPException):
        await service.start(review)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_proof', ['not_engaged', 'changed_revision', 'changed_assignment'])
async def test_missing_ack_does_not_infer_applied_configuration(tmp_path, monkeypatch, bad_proof):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['swarm_runtime']['nodes'].clear()
    command['params']['_swarm_engaged'] = bad_proof != 'not_engaged'
    if bad_proof == 'changed_revision':
        command['params']['smart_swarm']['revision'] = '0' * 64
    elif bad_proof == 'changed_assignment':
        command['params']['smart_swarm']['assignments'] = [{'hw_id': '1', 'follow': '0'}]
    with pytest.raises(HTTPException):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize('gap', ['missing', 'expired'])
async def test_engaged_pinned_session_tolerates_callback_gap(tmp_path, monkeypatch, gap):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['params']['_swarm_engaged'] = True
    if gap == 'missing':
        command['swarm_runtime']['nodes'].clear()
    else:
        for report in command['swarm_runtime']['nodes'].values():
            report['received_at_ms'] -= 16000
    assert (await service.preview(ids))['target_drone_ids'] == ids
    assert not calls


@pytest.mark.asyncio
async def test_three_aircraft_complete_return_with_fourth_saved_but_not_started(tmp_path, monkeypatch):
    from src.smart_swarm_contract import topology_revision
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    assignments = service.deps.load_swarm()
    assignments.append(dict(hw_id='4', follow='1', offset_x=-10, frame='body'))
    service.deps.load_config = lambda: [dict(hw_id=hw) for hw in [*ids, '4']]
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['params']['smart_swarm']['revision'] = topology_revision(assignments)
    for report in command['swarm_runtime']['nodes'].values():
        report['revision'] = topology_revision(assignments)
    accepted = await service.start(await request(service, ids))
    while not service.task.done():
        freshen()
        await asyncio.sleep(.002)
    await service.task
    final = service.get(accepted['return_id'])
    assert final['state'] == 'completed' and set(final['landed_hw_ids']) == set(ids)
    assert all('4' not in call.target_drone_ids for call in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['HOLD', 'POSITION', 'OFFBOARD'])
async def test_return_waits_for_active_jog_even_before_mode_changes(tmp_path, monkeypatch, mode):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    commands = service.deps.get_command_tracker().get_control_relevant_commands.return_value
    jog = dict(command_id='leader-jog', mission_type=112, target_drones=['1'],
               phase='executing', status='executing', created_at=int(time.time() * 1000))
    commands.append(jog)
    rows['1'].update(last_control_command_id='leader-jog', flight_mode=mode)
    freshen()
    with pytest.raises(HTTPException, match='Finishing movement'):
        await service.preview(ids)
    jog.update(phase='terminal', status='completed', completed_at=int(time.time() * 1000))
    rows['1']['flight_mode'] = 'HOLD'
    freshen()
    assert (await service.preview(ids))['target_drone_ids'] == ids
    assert not calls


@pytest.mark.asyncio
async def test_return_waits_for_the_heartbeat_after_a_completed_leader_jog(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    commands = service.deps.get_command_tracker().get_control_relevant_commands.return_value
    completed = int(time.time() * 1000)
    commands.append(dict(command_id='leader-jog', mission_type=112, target_drones=['1'],
        phase='terminal', status='completed', created_at=completed-500, completed_at=completed))
    rows['1'].update(last_control_command_id='leader-jog', flight_mode='OFFBOARD',
                     heartbeat_timestamp_ms=completed-200)
    pending = asyncio.create_task(service.preview(ids))
    await asyncio.sleep(.02)
    assert not pending.done() and not calls
    rows['1']['flight_mode'] = 'HOLD'
    freshen()
    assert (await asyncio.wait_for(pending, .3))['target_drone_ids'] == ids
    assert not calls


@pytest.mark.asyncio
async def test_completed_jog_observation_wait_has_a_fixed_deadline(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    commands = service.deps.get_command_tracker().get_control_relevant_commands.return_value
    completed = int(time.time() * 1000)
    commands.append(dict(command_id='leader-jog', mission_type=112, target_drones=['1'],
        phase='terminal', status='completed', created_at=completed-500, completed_at=completed))
    rows['1'].update(last_control_command_id='leader-jog', flight_mode='OFFBOARD',
                     heartbeat_timestamp_ms=completed-200)
    service.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC = .06
    with pytest.raises(HTTPException, match='flight data stale'):
        await asyncio.wait_for(service.preview(ids), .3)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize('installed', [False, True])
async def test_live_formation_revision_requires_installation_acknowledgment(tmp_path, monkeypatch, caplog, installed):
    from src.smart_swarm_contract import topology_revision
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['params']['smart_swarm'] = copy.deepcopy(command['params']['smart_swarm'])
    assignments = service.deps.load_swarm()
    assignments[0]['frame'] = 'body'
    revision = topology_revision(assignments)
    for report in command['swarm_runtime']['nodes'].values():
        report.update(revision=revision, applied_revision=revision if installed else None)
    if installed:
        assert (await service.preview(ids))['target_drone_ids'] == ids
    else:
        with pytest.raises(HTTPException):
            await service.preview(ids)
        event = next(record.mds_extra for record in caplog.records if getattr(record, 'mds_extra', None))
        assert event['session_evidence']['reason'] == 'configuration_changed'
    assert not calls
