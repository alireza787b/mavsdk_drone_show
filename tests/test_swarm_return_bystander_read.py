"""Formation landing reviews cannot add recipients or require follower GNSS."""

import asyncio

import pytest
import swarm_return_service as module

from tests.test_swarm_return_service import make_service, request, unused_slot


async def run(service, req, freshen):
    job = await service.start(req)
    async with asyncio.timeout(1):
        while not service.task.done():
            freshen()
            await asyncio.sleep(.002)
    await service.task
    return service.get(job['return_id'])


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['missing', 'new', 'moving'])
async def test_bystander_changes_after_review_never_expand_or_block_selected_return(monkeypatch, tmp_path, change):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    if change != 'new':
        rows['4'] = dict(rows['1'], position_lat=47.01)
    req = await request(service, ids)
    if change == 'missing':
        del rows['4']
    else:
        rows['4'] = dict(rows['1'], velocity_east=1)
    final = await run(service, req, freshen)
    assert final['state'] == 'completed'
    assert [c.target_drone_ids for c in calls] == [['1'], ids]


@pytest.mark.asyncio
@pytest.mark.parametrize('when', ['before_review', 'after_review', 'during_move'])
async def test_missing_selected_follower_needs_only_start_identity_to_guard_land(monkeypatch, tmp_path, when):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    original = module.submit_tracked_command
    row = rows['2']
    if when == 'before_review':
        rows['2'] = unused_slot()
    req = await asyncio.wait_for(request(service, ids), .2)
    if when == 'after_review':
        rows.pop('2')

    async def dispatch(deps, command):
        if command.mission_type == 101:
            guard = command.swarm_return_guards['2']
            assert guard.expected_control_command_id == 'session'
            assert guard.formation_phase == 'land' and guard.expected_mode == 'OFFBOARD'
            assert guard.flight_id == (None if when == 'before_review' else 'flight2')
            # The aircraft remains online even though the station missed this row.
            rows['2'] = row
        result = await original(deps, command)
        if command.mission_type == 112 and when == 'during_move':
            rows['2'] = unused_slot()
        return result

    monkeypatch.setattr(module, 'submit_tracked_command', dispatch)
    final = await run(service, req, freshen)
    assert final['state'] == 'completed'
    assert [c.target_drone_ids for c in calls] == [['1'], ids]
    if when == 'before_review':
        assert any(a['code'] == 'follower_data' for a in final['advisories'])


@pytest.mark.asyncio
@pytest.mark.parametrize('recovers', [True, False])
async def test_unknown_follower_control_is_bounded_at_landing(monkeypatch, tmp_path, recovers):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    original = module.submit_tracked_command
    session = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    session['target_drones'] = ['1', '3']
    row = rows.pop('2')
    service.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC = .08
    req = await request(service, ids)

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 112 and recovers:
            asyncio.get_running_loop().call_later(.03, rows.__setitem__, '2', row)
        return result

    monkeypatch.setattr(module, 'submit_tracked_command', dispatch)
    final = await run(service, req, freshen)
    assert calls[0].mission_type == 112 and calls[0].target_drone_ids == ['1']
    if recovers:
        assert final['state'] == 'completed'
        assert calls[1].mission_type == 101 and calls[1].target_drone_ids == ids
    else:
        assert final['state'] == 'stopped' and 'Landing unconfirmed · D2' in final['message']
        assert all('2' not in call.target_drone_ids for call in calls)
        assert [c.target_drone_ids for c in calls if c.mission_type == 101] == [['1', '3']]
        assert final['aircraft_states']['2'] == 'unconfirmed'
