from copy import deepcopy
import time
from types import SimpleNamespace

import pytest

from swarm_return_scope import omitted_followers
from swarm_return_scope import observed_control_commands


def running(targets=('1', '2')):
    return {'command_id': 'swarm-1', 'mission_type': 2, 'target_drones': list(targets),
            'params': {'smart_swarm': {'assignments': [
                {'hw_id': '1', 'follow': '0'}, {'hw_id': '2', 'follow': '1'},
                {'hw_id': '3', 'follow': '2'}, {'hw_id': '4', 'follow': '0'},
                {'hw_id': '5', 'follow': '4'},
            ]}}}


def test_pair_return_ignores_never_started_offline_configuration_member():
    assert omitted_followers([running()], ['1', '2']) == []


def test_returning_a_leader_reports_its_active_or_pending_follower():
    assert omitted_followers([running()], ['1']) == ['2']
    assert omitted_followers([running(('3',))], ['1']) == ['3']
    assert omitted_followers([running(('3',))], ['2']) == ['3']


def test_follower_can_return_without_its_leader_or_an_independent_cluster():
    assert omitted_followers([running()], ['2']) == []
    assert omitted_followers([running(('5',))], ['1']) == []


def test_failed_or_missing_execution_is_not_proof_of_released_control():
    command = running()
    command['executions'] = {'details': {'2': {'success': False, 'outcome': 'failed'}}}
    assert omitted_followers([command], ['1']) == ['2']


def test_only_matching_typed_native_release_removes_an_old_producer():
    command = running()
    release = dict(schema_version=1, kind='control_release', command_id='swarm-1', ownership_token='owner',
                   hw_id='2', producers_stopped=True, offboard_stop_completed=True, hold_accepted=True,
                   observed_mode='HOLD', external_control_preserved=False)
    command['executions'] = {'details': {'2': {'control_release': release}}}
    assert omitted_followers([command], ['1']) == []
    for field, value in [('hw_id', '3'), ('command_id', 'another'), ('producers_stopped', False)]:
        wrong = deepcopy(command)
        wrong['executions']['details']['2']['control_release'][field] = value
        assert omitted_followers([wrong], ['1']) == ['2']


@pytest.mark.parametrize('change', ['fresh', 'stale', 'missing', 'unknown_owner', 'pending', 'jog'])
def test_history_projection_requires_native_proof_and_preserves_pending_work(change):
    now = int(time.time() * 1000)
    old = {**running(), 'phase': 'terminal', 'created_at': 100}
    current = {**running(), 'command_id': 'swarm-2', 'created_at': 200, 'phase': 'executing'}
    commands = [old, current]
    row = dict(last_control_command_id='swarm-2', global_position_valid=True,
               heartbeat_timestamp_ms=now, global_position_timestamp_ms=now)
    if change == 'stale':
        row['heartbeat_timestamp_ms'] -= 6000
    elif change == 'missing':
        row['telemetry_available'] = False
    elif change == 'unknown_owner':
        row['last_control_command_id'] = 'not-in-journal'
    elif change == 'pending':
        current['phase'] = 'awaiting_ack'
        row['last_control_command_id'] = old['command_id']
    elif change == 'jog':
        commands.append(dict(command_id='jog', mission_type=112, target_drones=['1'],
                             created_at=300, phase='executing'))
        row['last_control_command_id'] = 'jog'
    before = deepcopy(commands)
    result = observed_control_commands(commands, {'1': row}, SimpleNamespace(SMART_SWARM_HARD_STALE_TIMEOUT_SEC=5))
    old_targets = next(c for c in result if c['command_id'] == old['command_id'])['target_drones']
    assert old_targets == (['2'] if change in {'fresh', 'jog'} else ['1', '2'])
    assert next(c for c in result if c['command_id'] == current['command_id'])['target_drones'] == ['1', '2']
    assert commands == before


def test_previous_session_with_missing_assignment_is_advisory():
    command = running(('6',))
    command['phase'] = 'terminal'
    assert omitted_followers([command], ['1', '2']) == ['6']
