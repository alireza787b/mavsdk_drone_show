"""Command-owned QuickScout bytes remain distinct from saved mission assets."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from tests.test_managed_show_reader import selected, paths, open_cache


def args(**values):
    return SimpleNamespace(waypoints_file='/poisoned/ignored.json', mission_id='survey-1', hw_id='1',
        command_id='command-1', return_behavior='hold_position', gcs_url=None, **values)


@pytest.fixture
def accepted(selected, tmp_path):
    from src.command_installation import stage_json_artifact
    from src.drone_config import DroneConfig
    from src.enums import Mission
    config = DroneConfig(hw_id=1, native_context=selected)
    config.mission = Mission.QUICKSCOUT.value
    config.current_command_id = 'command-1'
    data = [{'lat': 48.0, 'lng': 2.0, 'alt_msl': 110.0, 'speed_ms': 2.0}]
    path = tmp_path / 'command' / 'waypoints.json'
    artifact = stage_json_artifact(target=path, payload=data, purpose='test waypoints')
    artifact.commit()
    artifact.finalize()
    config.quickscout_mission_id = 'survey-1'
    config.quickscout_waypoints_file = str(path)
    config.quickscout_return_behavior = 'hold_position'
    config.quickscout_waypoints_sha256 = artifact.sha256
    config.quickscout_waypoints_size = artifact.size_bytes
    return config, data


def test_accepted_artifact_records_full_on_disk_bytes(accepted):
    config, _ = accepted
    data = Path(config.quickscout_waypoints_file).read_bytes()
    assert config.quickscout_waypoints_sha256 == hashlib.sha256(data).hexdigest()
    assert config.quickscout_waypoints_size == len(data)


def test_real_exec_uses_command_descriptor_after_path_replaced(accepted, tmp_path):
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    from src.quickscout_inputs import prepare_quickscout_input, QUICKSCOUT_INPUT_ENV
    config, expected = accepted
    with prepare_child_context(config.native_context) as projection, prepare_quickscout_input(config, 'command-1') as selected_input:
        Path(config.quickscout_waypoints_file).write_bytes(b'changed after descriptor open')
        # In-place modification must fail rather than opening a different input.
        code = ('from types import SimpleNamespace; import quickscout_mission as q; '
                '\ntry: q.consume_quickscout_input(q.NATIVE_CONTEXT,SimpleNamespace(hw_id="1",mission_id="survey-1",command_id="command-1",return_behavior="hold_position"))\n'
                'except ValueError: pass\nelse: raise AssertionError("modified bytes accepted")\n')
        result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, env={**os.environ,
            'PYTHONPATH': str(Path.cwd()), PROJECT_CONTEXT_FD_ENV: str(projection.fileno()),
            QUICKSCOUT_INPUT_ENV: selected_input.encode()},
            pass_fds=(projection.fileno(), selected_input.stream.fileno()), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('field,value', [('hw_id', '7'), ('mission_id', 'other'), ('command_id', 'old'),
                                       ('return_behavior', 'return_home')])
def test_wrong_command_scope_rejects_and_closes_fd(accepted, field, value):
    from src.quickscout_inputs import prepare_quickscout_input, consume_quickscout_input, QUICKSCOUT_INPUT_ENV
    config, _ = accepted
    with prepare_quickscout_input(config, 'command-1') as prepared:
        payload = json.loads(prepared.encode())
        descriptor = os.dup(prepared.stream.fileno())
        payload['fd'] = descriptor
        request = args()
        setattr(request, field, value)
        with pytest.raises(ValueError):
            consume_quickscout_input(config.native_context, request, environ={QUICKSCOUT_INPUT_ENV: json.dumps(payload)})
        with pytest.raises(OSError): os.fstat(descriptor)


@pytest.mark.asyncio
async def test_managed_reader_validates_before_led_sdk_and_uses_installed_station(accepted, monkeypatch):
    import quickscout_mission as mission
    from src.quickscout_inputs import prepare_quickscout_input, QUICKSCOUT_INPUT_ENV
    config, expected = accepted
    monkeypatch.setattr(mission, 'NATIVE_CONTEXT', config.native_context)
    monkeypatch.setattr(mission, 'SUPERVISED_INPUT', True)
    monkeypatch.setattr(mission, 'load_waypoints', Mock(side_effect=AssertionError('path reopened')))
    execute = AsyncMock()
    monkeypatch.setattr(mission, '_run_mission', execute)
    monkeypatch.setenv('MDS_GCS_API_BASE_URL', 'https://station.example/mds/api/v1')
    with prepare_quickscout_input(config, 'command-1') as prepared:
        payload = json.loads(prepared.encode())
        payload['fd'] = os.dup(prepared.stream.fileno())
        monkeypatch.setenv(QUICKSCOUT_INPUT_ENV, json.dumps(payload))
        await mission.run_mission(args())
    execute.assert_awaited_once()
    assert execute.await_args.kwargs['_managed_waypoints'] == expected
    assert execute.await_args.args[0].gcs_url == 'https://station.example/mds'


@pytest.mark.asyncio
async def test_paired_standalone_file_is_not_an_accepted_command(selected, monkeypatch):
    import quickscout_mission as mission
    monkeypatch.setattr(mission, 'NATIVE_CONTEXT', selected)
    monkeypatch.setattr(mission, 'SUPERVISED_INPUT', False)
    monkeypatch.setattr(mission, 'load_waypoints', Mock(side_effect=AssertionError('unbound file')))
    monkeypatch.setattr(mission.LEDController, 'get_instance', Mock(side_effect=AssertionError('LED before input')))
    with pytest.raises(ValueError, match='supervised'):
        await mission.run_mission(args())


@pytest.mark.asyncio
@pytest.mark.parametrize('fallback', [False, True])
async def test_supervisor_passes_accepted_quickscout_input_through_real_exec(accepted, tmp_path, monkeypatch, fallback):
    from src.drone_setup import DroneSetup
    from src.params import Params
    config, expected = accepted
    monkeypatch.setattr(Params, 'runtime_mode', 'sitl')
    setup = DroneSetup(Params(), config)
    child = tmp_path / 'quickscout_mission.py'
    child.write_text('from types import SimpleNamespace; import json,os; '
        'from src.quickscout_inputs import resolve_quickscout_context,consume_quickscout_input; '
        'c,s=resolve_quickscout_context(); '
        'p=consume_quickscout_input(c,SimpleNamespace(hw_id="1",command_id="command-1",mission_id="survey-1",return_behavior="hold_position")); '
        'print(json.dumps({"points":p,"digest":c.digest,"sid":os.getsid(0),"pid":os.getpid()}))')
    monkeypatch.setattr(setup, '_get_script_path', lambda _: str(child))
    monkeypatch.setattr(setup, '_get_python_exec_path', lambda: sys.executable)
    monkeypatch.setenv('PYTHONPATH', str(Path.cwd()))
    if fallback:
        monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', AsyncMock(side_effect=NotImplementedError))
    monkeypatch.setattr(setup, '_monitor_script_process', AsyncMock())
    monkeypatch.setattr(setup, '_report_execution_start_to_gcs', AsyncMock())
    result = await setup.execute_mission_script('quickscout_mission.py', '')
    assert result[0], result
    child = next(iter(setup.running_processes.values())).process
    stdout, stderr = await asyncio.to_thread(child.communicate) if fallback else await child.communicate()
    assert child.returncode == 0, stderr
    result = json.loads(stdout.decode().splitlines()[-1])
    assert result['points'] == expected and result['digest'] == config.native_context.digest
    assert result['sid'] == result['pid']


@pytest.mark.parametrize('half', ['project', 'input'])
def test_partial_quickscout_handoff_cannot_fallback_and_closes_fd(accepted, half):
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    from src.quickscout_inputs import prepare_quickscout_input, resolve_quickscout_context, QUICKSCOUT_INPUT_ENV
    config, _ = accepted
    with prepare_child_context(config.native_context) as context, prepare_quickscout_input(config, 'command-1') as prepared:
        descriptor = os.dup(context.fileno() if half == 'project' else prepared.stream.fileno())
        data = json.loads(prepared.encode())
        data['fd'] = descriptor
        env = ({PROJECT_CONTEXT_FD_ENV: str(descriptor)} if half == 'project'
               else {QUICKSCOUT_INPUT_ENV: json.dumps(data)})
        with pytest.raises(ValueError, match='Incomplete'):
            resolve_quickscout_context(environ=env)
        assert env == {}
        with pytest.raises(OSError): os.fstat(descriptor)


@pytest.mark.asyncio
async def test_quickscout_cancel_before_spawn_closes_both_inputs(accepted, tmp_path, monkeypatch):
    from src.drone_setup import DroneSetup
    from src.params import Params
    config, _ = accepted
    setup = DroneSetup(Params(), config)
    child = tmp_path / 'quickscout_mission.py'
    child.write_text('')
    monkeypatch.setattr(setup, '_get_script_path', lambda _: str(child))
    entered, finish = asyncio.Event(), asyncio.Event()
    descriptors = []
    async def spawn(*args, **kwargs):
        descriptors.extend(kwargs['pass_fds'])
        entered.set()
        await finish.wait()
        raise asyncio.CancelledError
    monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', spawn)
    task = asyncio.create_task(setup.execute_mission_script('quickscout_mission.py', ''))
    await entered.wait()
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError): await task
    assert len(descriptors) == 2
    for descriptor in descriptors:
        with pytest.raises(OSError): os.fstat(descriptor)
    assert setup.get_recent_command_record('command-1')['phase'] == 'failed'


def test_redirect_is_not_a_progress_receipt(monkeypatch):
    import quickscout_mission as mission
    response = Mock(status_code=302)
    post = Mock(return_value=response)
    monkeypatch.setattr(mission.requests, 'post', post)
    assert not mission.report_progress('https://station.example/mds', 'survey-1', '1', 0, 1)
    assert post.call_args.kwargs['allow_redirects'] is False
    assert post.call_args.kwargs['auth'] is mission.preserve_machine_auth


@pytest.mark.asyncio
@pytest.mark.parametrize('point', [{}, {'lat': 'nan', 'lng': 2}, {'lat': 48, 'lng': 2, 'speed_ms': 'bad'}])
async def test_digest_valid_invalid_waypoints_never_enter_runtime(accepted, monkeypatch, tmp_path, point):
    from src.command_installation import stage_json_artifact
    from src.quickscout_inputs import prepare_quickscout_input, QUICKSCOUT_INPUT_ENV
    import quickscout_mission as mission
    config, _ = accepted
    path = tmp_path / 'invalid' / 'points.json'
    artifact = stage_json_artifact(target=path, payload=[point], purpose='invalid test input')
    artifact.commit()
    artifact.finalize()
    config.quickscout_waypoints_file = str(path)
    config.quickscout_waypoints_sha256 = artifact.sha256
    config.quickscout_waypoints_size = artifact.size_bytes
    monkeypatch.setattr(mission, 'NATIVE_CONTEXT', config.native_context)
    monkeypatch.setattr(mission, 'SUPERVISED_INPUT', True)
    execute = AsyncMock()
    monkeypatch.setattr(mission, '_run_mission', execute)
    with prepare_quickscout_input(config, 'command-1') as prepared:
        data = json.loads(prepared.encode())
        data['fd'] = os.dup(prepared.stream.fileno())
        monkeypatch.setenv(QUICKSCOUT_INPUT_ENV, json.dumps(data))
        with pytest.raises(ValueError):
            await mission.run_mission(args())
    execute.assert_not_awaited()


def test_progress_identifier_remains_one_url_component(monkeypatch):
    import quickscout_mission as mission
    response = Mock(status_code=200)
    post = Mock(return_value=response)
    monkeypatch.setattr(mission.requests, 'post', post)
    assert mission.report_progress('https://station.example/mds', 'survey#2', '1', 0, 1)
    assert post.call_args.args[0] == 'https://station.example/mds/api/sar/mission/survey%232/progress'


def test_prepare_promotes_file_descriptor_when_stdin_is_closed(accepted, tmp_path):
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    config, _ = accepted
    values = {key: getattr(config, key) for key in ('hw_id', 'mission', 'quickscout_mission_id',
        'quickscout_waypoints_file', 'quickscout_waypoints_sha256', 'quickscout_waypoints_size', 'quickscout_return_behavior')}
    with prepare_child_context(config.native_context) as projection:
        code = ('import os; from types import SimpleNamespace; '
                'from src.project_data.child_context_transport import consume_child_context; '
                'from src.quickscout_inputs import prepare_quickscout_input; '
                f'c=SimpleNamespace(**{values!r}); c.native_context=consume_child_context(); os.close(0); '
                '\nwith prepare_quickscout_input(c,"command-1") as selected:\n'
                ' assert selected.stream.fileno() >= 3\n'
                ' print("promoted")\n')
        result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path, env={**os.environ,
            'PYTHONPATH': str(Path.cwd()), PROJECT_CONTEXT_FD_ENV: str(projection.fileno())},
            pass_fds=(projection.fileno(),), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'promoted'


@pytest.mark.asyncio
async def test_scheduler_preserves_dash_prefixed_identifiers_as_argument_data(accepted, monkeypatch):
    from src.drone_setup import DroneSetup
    from src.params import Params
    from src.enums import State
    import quickscout_mission as mission
    config, _ = accepted
    config.state = State.MISSION_READY.value
    config.current_command_id = '-batch'
    config.quickscout_mission_id = '-survey'
    setup = DroneSetup(Params(), config)
    launch = AsyncMock(return_value=(True, 'started'))
    monkeypatch.setattr(setup, 'execute_mission_script', launch)
    assert (await setup._execute_quickscout(0, 0))[0]
    monkeypatch.setattr(sys, 'argv', ['quickscout_mission.py', *map(str, launch.await_args.args[1])])
    parsed = mission.parse_args()
    assert parsed.command_id == '-batch' and parsed.mission_id == '-survey'
