"""Session coordination must not create flight authority or fake engagement."""
import logging
import time
from threading import Lock
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from command_tracker import CommandTracker, CommandCallbackAuthenticationError
from smart_swarm_service import build_preview, runtime_summary, start_cluster
from swarm_start_readiness import require_start_admissions
from smart_swarm_src.control_authority import ControlAuthority
from smart_swarm_src.session_runtime import SwarmSessionRuntime
from src.smart_swarm_contract import (
    SmartSwarmSession, SwarmStartRequest, SwarmRuntimeReport,
    normalize_topology, topology_revision,
)


def snapshot():
    members = normalize_topology([{'hw_id': 1, 'follow': 0}, {'hw_id': 2, 'follow': 1, 'offset_x': 6}])
    return SmartSwarmSession(assignments=members, revision=topology_revision(members), expected_hw_ids=['1', '2'])


@pytest.mark.asyncio
async def test_review_blocks_known_partial_start_before_any_dispatch():
    rpc = SimpleNamespace(review_swarm_start=AsyncMock(return_value={
        '1': {'hw_id':'1','status':'waiting','message':'Finishing takeoff'},
        '2': {'hw_id':'2','status':'ready','message':'Ready'},
    }))
    deps = SimpleNamespace(get_fleet_rpc_service=lambda:rpc)
    with pytest.raises(HTTPException) as caught:
        await require_start_admissions(deps, [{'hw_id':'1'},{'hw_id':'2'}])
    assert caught.value.detail['dispatched'] is False
    assert 'Finishing takeoff · Drone 1' in caught.value.detail['message']


@pytest.mark.asyncio
async def test_cluster_failure_cause_precedes_legacy_led_output():
    tracker, cid, report = await tracked_session()
    await tracker.record_ack(cid, '1', category='rejected', message='Finishing takeoff', error_code='E203')
    # A rejected required role blocks the existing barrier before Offboard.
    assert (await report('2'))['abort']
    status = await tracker.get_status(cid)
    assert 'Finishing takeoff · Drone 1' in status['error_summary']
    assert status['progress']['label'] == 'Swarm not started'


@pytest.mark.asyncio
async def test_lookup_lost_receipt_is_read_only_even_when_nothing_was_submitted():
    from fastapi import FastAPI
    import httpx
    from api_routes.commands import create_command_router
    tracker = CommandTracker()
    deps = SimpleNamespace(get_command_tracker=lambda: tracker)
    app = FastAPI()
    app.include_router(create_command_router(deps))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        missing = await client.get('/api/v1/commands/lookup', params={'idempotency_key':'lost'})
        assert missing.status_code == 404
        assert not tracker._commands
        created = await tracker.create_or_replay_command(2, ['1','2'], {}, idempotency_key='lost')
        found = await client.get('/api/v1/commands/lookup', params={'idempotency_key':'lost'})
        assert found.status_code == 200
        assert found.json()['command_id'] == created.command_id
        assert len(tracker._commands) == 1


async def tracked_session():
    tracker = CommandTracker()
    session = snapshot()
    command_id = await tracker.create_command(2, ['1', '2'], {'smart_swarm': session.model_dump()}, timeout_ms=45000)
    await tracker.mark_submitted(command_id)
    capabilities = await tracker.get_callback_capabilities(command_id)

    async def report(hw, phase='ready', sequence=1, **overrides):
        payload = dict(command_id=command_id, hw_id=hw, phase=phase, sequence=sequence,
                       follow='0' if hw == '1' else '1', role='leader' if hw == '1' else 'follower',
                       revision=session.revision)
        payload.update(overrides)
        return await tracker.record_swarm_runtime(SwarmRuntimeReport(**payload), capabilities[hw])

    return tracker, command_id, report


@pytest.mark.asyncio
async def test_all_roles_acknowledge_before_engagement_and_active_needs_real_reports():
    tracker, cid, report = await tracked_session()
    await tracker.record_execution_start(cid, '1', (await tracker.get_callback_capabilities(cid))['1'])
    assert (await report('1'))['engage'] is False
    assert runtime_summary(tracker._commands[cid].params, ['1', '2'])['state'] == 'starting'
    assert (await report('2'))['engage'] is True
    await report('1', 'active', 2)
    assert runtime_summary(tracker._commands[cid].params, ['1', '2'])['state'] == 'degraded'
    await report('2', 'active', 2)
    assert runtime_summary(tracker._commands[cid].params, ['1', '2'])['state'] == 'active'


@pytest.mark.asyncio
async def test_rejected_or_terminated_role_cannot_unlock_other_role():
    tracker, cid, report = await tracked_session()
    await report('2', 'failed')
    result = await report('1')
    assert result['abort'] and not result['engage']


@pytest.mark.asyncio
async def test_wrong_revision_and_replayed_sequence_do_not_replace_role_evidence():
    tracker, cid, report = await tracked_session()
    assert (await report('2', revision='0' * 64))['abort']
    await report('1', sequence=2)
    await report('1', 'failed', sequence=1)
    assert tracker._commands[cid].params['_swarm_runtime']['1']['phase'] == 'ready'
    assert (await report('2', runtime_id='child'))['engage']
    assert (await report('2', 'tracking', sequence=3, runtime_id='child'))['engage']
    for sequence in (2, 3):
        replay = await report('2', 'holding', sequence=sequence, runtime_id='child')
        assert not replay['engage'] and not replay['abort']
    assert tracker._commands[cid].params['_swarm_runtime']['2']['phase'] == 'tracking'
    with pytest.raises(CommandCallbackAuthenticationError):
        await tracker.record_swarm_runtime(SwarmRuntimeReport(
            command_id=cid, hw_id='2', sequence=1, role='follower', follow='1',
            revision=snapshot().revision, phase='ready'), 'incorrect')


def test_expired_tracking_is_unconfirmed_not_falsely_stopped():
    params = {'smart_swarm': snapshot().model_dump(), '_swarm_runtime': {
        '1': {'phase': 'active', 'received_at_ms': 1000},
        '2': {'phase': 'active', 'received_at_ms': 1000},
    }}
    assert runtime_summary(params, ['1', '2'], now_ms=20000)['state'] == 'degraded'
    assert runtime_summary(params, ['1', '2'], terminal=True)['state'] == 'unconfirmed'


@pytest.mark.parametrize('mode', ['RETURN_TO_LAUNCH', 'LAND', 'POSCTL', 'HOLD'])
def test_follower_pilot_takeover_latches_and_cannot_reengage(mode):
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.expect('OFFBOARD', now=10)
    authority.accept_offboard_request(now=10)
    authority.update_mode('OFFBOARD', leader=False, now=10)
    authority.update_mode(mode, leader=False, now=11)
    assert authority.takeover_reason
    assert not authority.expect('OFFBOARD', now=12)
    assert not authority.owns_fresh_offboard(now=12)


def test_leader_manual_modes_and_internal_failover_hold_are_not_takeover():
    authority = ControlAuthority()
    authority.update_armed(True)
    for mode in ['POSCTL', 'HOLD', 'MISSION']:
        authority.update_mode(mode, leader=True)
        assert authority.takeover_reason is None
    assert authority.never_requested_follower_control()
    authority.expect('OFFBOARD')
    authority.accept_offboard_request()
    authority.update_mode('OFFBOARD', leader=False)
    authority.expect('HOLD')
    authority.update_mode('HOLD', leader=False)
    assert authority.takeover_reason is None
    assert authority.expect('OFFBOARD')


def test_role_change_does_not_claim_an_action_offboard_session():
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.update_mode('OFFBOARD', leader=True)
    # Assignment changed, but the existing action is still finishing.
    authority.update_mode('OFFBOARD', leader=False)
    assert not authority.owns_fresh_offboard()
    authority.update_mode('HOLD', leader=False)
    assert authority.takeover_reason is None
    authority.expect('OFFBOARD')
    authority.accept_offboard_request()
    authority.update_mode('OFFBOARD', leader=False)
    assert authority.owns_fresh_offboard()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase, summary', [
    ('acquiring', 'acquiring'), ('settling', 'settling'),
    ('tracking', 'active'), ('tracking_degraded', 'tracking_degraded'),
    ('holding', 'holding'),
])
async def test_live_follower_progress_survives_report_contract(phase, summary):
    tracker, cid, report = await tracked_session()
    await report('1')
    await report('2')
    await report('1', 'active', 2)
    await report('2', phase, 2)
    assert runtime_summary(tracker._commands[cid].params, ['1', '2'])['state'] == summary


def test_stale_mode_cannot_authorize_follower_control():
    authority = ControlAuthority()
    authority.update_armed(True)
    authority.expect('OFFBOARD', now=10)
    authority.accept_offboard_request(now=10)
    authority.update_mode('OFFBOARD', leader=False, now=10)
    assert authority.owns_fresh_offboard(now=12)
    assert not authority.owns_fresh_offboard(now=13)


@pytest.mark.asyncio
async def test_takeover_during_start_barrier_never_reports_ready(monkeypatch):
    monkeypatch.delenv('MDS_SWARM_CONTEXT_FD', raising=False)
    runtime = SwarmSessionRuntime(SimpleNamespace(), logging.getLogger(__name__))
    runtime.report = AsyncMock(return_value={'engage': True})
    authority = ControlAuthority()
    authority.update_mode('LAND', leader=False)
    with pytest.raises(RuntimeError, match='cancelled'):
        await runtime.wait_for_cluster(2, 1, snapshot().revision, authority=authority)
    runtime.report.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_dashboard_preview_is_advisory_and_does_not_silently_exclude(monkeypatch):
    session = snapshot()
    deps = SimpleNamespace(load_swarm=lambda: [m.model_dump() for m in session.assignments],
                           telemetry_lock=Lock(), telemetry_data_all_drones={},
                           get_command_tracker=lambda: CommandTracker())
    preview = build_preview(deps)
    assert preview['clusters'][0]['available_hw_ids'] == []
    submit = AsyncMock(return_value='submitted')
    monkeypatch.setattr('command_submission.submit_tracked_command', submit)
    request = SwarmStartRequest(cluster_id='1', revision=session.revision, idempotency_key='test')
    assert await start_cluster(deps, request) == 'submitted'
    assert submit.call_args.args[1].target_drone_ids == ['1', '2']
    # Explicit omission is now a deliberate operator scope, not a subscription
    # to the cached availability list. The first start above still included all.
    assert await start_cluster(deps, request.model_copy(update={'excluded_hw_ids': ['2']})) == 'submitted'
    assert submit.call_args.args[1].target_drone_ids == ['1']


def _build_altitude_preview(now_ms, **follower_overrides):
    session = snapshot()
    row = {'telemetry_available': True, 'telemetry_timestamp_ms': now_ms,
           'global_position_valid': True, 'global_position_timestamp_ms': now_ms - 100,
           'position_alt': 100.0, 'landed_state': 1,
           'landed_state_timestamp_ms': now_ms}
    deps = SimpleNamespace(
        load_swarm=lambda: [m.model_dump() for m in session.assignments],
        load_config=lambda: [],
        telemetry_lock=Lock(),
        telemetry_data_all_drones={
            '1': row,
            '2': {**row, 'position_alt': 101.2, **follower_overrides},
        },
    )
    return build_preview(deps)['clusters'][0]


def test_preview_reports_altitude_spread_as_advisory_only():
    cluster = _build_altitude_preview(int(time.time() * 1000))
    warning = cluster['altitude_warning']
    assert warning['active'] is True
    assert warning['spread_m'] == 1.2
    assert warning['reference'] == 'fused_global_msl'
    assert cluster['available_hw_ids'] == ['1', '2']


@pytest.mark.parametrize('position_delta', [-120_000, 120_000, None])
def test_preview_needs_current_position_samples_even_with_fresh_telemetry(position_delta):
    now_ms = int(time.time() * 1000)
    cluster = _build_altitude_preview(now_ms, global_position_timestamp_ms=(
        now_ms + position_delta if position_delta is not None else None))
    assert cluster['altitude_warning']['spread_m'] is None
    assert cluster['altitude_warning']['active'] is False
    assert cluster['available_hw_ids'] == ['1', '2']


@pytest.mark.asyncio
async def test_start_retry_recovers_same_command_after_layout_changed():
    tracker = CommandTracker()
    session = snapshot()
    cid = (await tracker.create_or_replay_command(2, ['1', '2'],
        {'smart_swarm': session.model_dump()}, idempotency_key='retry')).command_id
    deps = SimpleNamespace(get_command_tracker=lambda: tracker,
                           load_swarm=lambda: [])
    request = SwarmStartRequest(cluster_id='1', revision=session.revision, idempotency_key='retry')
    result = await start_cluster(deps, request)
    assert result.command_id == cid and result.replayed
    with pytest.raises(HTTPException) as caught:
        await start_cluster(deps, request.model_copy(update={'excluded_hw_ids': ['2']}))
    assert caught.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize(('phase', 'label'), [
    ('active', 'Selected aircraft in formation'),
    ('review_required', 'Follower needs review'),
    ('holding', 'Following paused'),
])
async def test_selected_pair_progress_distinguishes_exclusion_from_missing_reports(phase, label):
    tracker, cid, report = await tracked_session()
    tracker._commands[cid].params['smart_swarm']['excluded_hw_ids'] = ['3']
    await report('1')
    await report('2')
    await report('1', 'active', 2)
    await report('2', phase, 2)
    progress = (await tracker.get_status(cid))['progress']
    assert progress['label'] == label
    assert 'Excluded: 3' in progress['message']


def test_preview_preserves_battery_observation_without_inventing_a_value():
    session = snapshot()
    deps = SimpleNamespace(load_swarm=lambda: [m.model_dump() for m in session.assignments],
                           telemetry_lock=Lock(), telemetry_data_all_drones={'1': {
                               'telemetry_timestamp_ms': int(time.time() * 1000),
                               'battery_remaining_percent': 0, 'battery_voltage': 13.2,
                               'battery_charge_state': 4, 'battery_fault_bitmask': 0, 'battery_age_ms': 1200,
                           }}, get_command_tracker=lambda: CommandTracker())
    members = {member['hw_id']: member for member in build_preview(deps)['clusters'][0]['members']}
    assert [members['1'][key] for key in ('battery_remaining', 'battery_voltage', 'battery_charge_state',
                                         'battery_fault_bitmask', 'battery_age_ms')] == [0, 13.2, 4, 0, 1200]
    assert members['2']['battery_remaining'] is None
    assert members['2']['battery_voltage'] is None
