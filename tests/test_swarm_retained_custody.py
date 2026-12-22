"""A station observation timeout does not release a native follower."""
import time

import pytest

from command_tracker import CommandTracker
from src.enums import CommandOutcome, CommandPhase, CommandStatus
from src.smart_swarm_contract import SmartSwarmSession, SwarmRuntimeReport, topology_revision
from swarm_return_scope import omitted_followers


async def engaged(**tracker_options):
    assignments = [{'hw_id': '1', 'follow': '0'}, {'hw_id': '2', 'follow': '1'}]
    snapshot = SmartSwarmSession(assignments=assignments, revision=topology_revision(assignments),
                                 expected_hw_ids=['2'], reference_hw_ids=['1'])
    tracker = CommandTracker(**tracker_options)
    cid = await tracker.create_command(2, ['2'], {'smart_swarm': snapshot.model_dump()}, timeout_ms=45000)
    await tracker.mark_submitted(cid)
    capability = (await tracker.get_callback_capabilities(cid))['2']
    report = SwarmRuntimeReport(command_id=cid, hw_id='2', sequence=1, role='follower',
        follow='1', revision=snapshot.revision, phase='ready', runtime_id='original-process')
    assert (await tracker.record_swarm_runtime(report, capability,
        reference_valid_until=time.monotonic()+1))['engage']
    tracker._commands[cid].timeout_at = int(time.time()*1000)-1
    await tracker.check_timeouts()
    return tracker, cid, capability, report


@pytest.mark.asyncio
async def test_timed_out_native_follower_remains_in_return_scope():
    tracker, cid, _, _ = await engaged()
    assert not await tracker.get_active_commands()
    assert omitted_followers(await tracker.get_control_relevant_commands(), ['1']) == ['2']
    assert (await tracker.get_status(cid))['outcome'] == 'timeout'


@pytest.mark.asyncio
async def test_recovered_report_is_observation_only_and_fenced_by_original_process():
    tracker, cid, capability, report = await engaged()
    late = report.model_copy(update={'sequence': 2, 'phase': 'tracking'})
    answer = await tracker.record_swarm_runtime(late, capability)
    assert not answer['engage'] and not answer['abort']
    status = await tracker.get_status(cid)
    assert status['outcome'] == 'timeout'
    assert status['swarm_runtime']['nodes']['2']['phase'] == 'tracking'
    await tracker.record_swarm_runtime(late.model_copy(update={'sequence': 3,
        'runtime_id': 'replacement-process', 'phase': 'stopped'}), capability)
    status = await tracker.get_status(cid)
    assert status['swarm_runtime']['nodes']['2']['runtime_id'] == 'original-process'
    assert status['swarm_runtime']['nodes']['2']['phase'] == 'tracking'


@pytest.mark.asyncio
async def test_late_verified_release_removes_custody_without_reopening_receipt():
    tracker, cid, capability, _ = await engaged()
    release = dict(schema_version=1, kind='control_release', command_id=cid, ownership_token='native-owner',
        hw_id='2', producers_stopped=True, offboard_stop_completed=True, hold_accepted=True,
        observed_mode='HOLD', external_control_preserved=False)
    await tracker.record_execution(cid, '2', success=True, callback_capability=capability,
                                    control_release=release)
    assert omitted_followers(await tracker.get_control_relevant_commands(), ['1']) == []
    assert tracker._commands[cid].phase == CommandPhase.TERMINAL
    assert tracker._commands[cid].status == CommandStatus.TIMEOUT
    assert tracker._commands[cid].outcome == CommandOutcome.TIMEOUT


@pytest.mark.asyncio
async def test_history_eviction_preserves_unreleased_swarm_custody(tmp_path):
    tracker, cid, _, _ = await engaged(max_commands=2, state_dir=str(tmp_path))
    other = await tracker.create_command(102, ['3'], {})
    tracker._commands[other].timeout_at = int(time.time()*1000)-1
    await tracker.check_timeouts()
    await tracker.create_command(102, ['4'], {})
    assert omitted_followers(await tracker.get_control_relevant_commands(), ['1']) == ['2']
    assert await tracker.get_status(cid) is not None
    assert await tracker.get_status(other) is None
    tracker.close()


@pytest.mark.asyncio
async def test_startup_history_trim_preserves_unreleased_swarm_custody(tmp_path):
    tracker, cid, _, _ = await engaged(max_commands=2, state_dir=str(tmp_path))
    other = await tracker.create_command(102, ['3'], {})
    tracker._commands[other].timeout_at = int(time.time()*1000)-1
    await tracker.check_timeouts()
    tracker.close()
    restored = CommandTracker(max_commands=1, state_dir=str(tmp_path))
    try:
        assert omitted_followers(await restored.get_control_relevant_commands(), ['1']) == ['2']
        assert await restored.get_status(cid) is not None
        assert await restored.get_status(other) is None
    finally:
        restored.close()
