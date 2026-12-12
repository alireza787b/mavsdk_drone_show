"""The actual show parser consumes its selected stream before starting SDK work."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest
from unittest.mock import AsyncMock, Mock

from src.project_data.native_context import SelectedNativeContext
from src.project_data.node_cache import build_projection
from tests.test_project_node_cache import paths, open_cache, SCOPE, _plan, _select
from tests.test_project_show_resources import _PROCESSED_HEADER


@pytest.fixture
def selected(paths, open_cache, tmp_path, monkeypatch):
    data = (_PROCESSED_HEADER + '0,0,17,-4,0,0,0,0,0,0,0,30,70,1,2,3\n'
            '1,1,19,-4,-8,2,0,0,0,0,0,30,70,4,5,6\n').encode()
    payload = deepcopy(_plan())
    next(row for row in payload['fleet'] if row['hw_id'] == 1)['pos_id'] = 7
    payload['origin'] = {'lat': 48.0, 'lon': 2.0, 'alt': 100.0, 'alt_source': 'manual'}
    descriptor = {'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data),
                  'source_revision': 'a' * 64, 'source_generation': 1, 'selector': 7}
    manifest = {'version': 2, 'assets': {'standard_show': descriptor,
        'custom_show': {**descriptor, 'selector': None}}, 'show_starts': {'7': {'x': 17.0, 'y': -4.0}}}
    value = build_projection(**SCOPE, revision=1, payload=payload, mission_assets=manifest)
    cache = open_cache()
    cache.assets.put(data)
    _select(cache, value)
    identity = tmp_path / 'identity.json'
    identity.write_text(json.dumps({'node_uuid': SCOPE['device_uuid'], 'hw_id': 1, 'runtime_mode': 'sitl'}))
    for key, value in {'MDS_NODE_IDENTITY_FILE': str(identity), 'MDS_LOCAL_ENV_FILE': str(tmp_path / 'none.env'),
        'MDS_MODE': 'sitl', 'MDS_HW_ID': '1', 'MDS_DATA_ROOT': str(paths.root)}.items():
        monkeypatch.setenv(key, value)
    return SelectedNativeContext.from_projection(build_projection(**SCOPE, revision=1, payload=payload,
        mission_assets=manifest), process_boot_id='consumer', hw_id=1, mode='sitl')


@pytest.mark.asyncio
@pytest.mark.parametrize('mission,custom,auto_origin,first', [
    (1, None, False, (0.0, 0.0, 0.0)),
    (1, None, True, (17.0, -4.0, 0.0)),
    (3, 'ignored-checkout.csv', False, (17.0, -4.0, 0.0)),
])
async def test_real_parser_prepares_selected_waypoints_before_sdk(selected, monkeypatch, mission, custom, auto_origin, first):
    import drone_show as show
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', selected)
    monkeypatch.setattr(show, 'HW_ID', 999)
    monkeypatch.setattr(show, 'open', Mock(side_effect=AssertionError('checkout file read')), raising=False)
    execute = AsyncMock()
    monkeypatch.setattr(show, '_run_drone', execute)
    await show.run_drone(0, custom_csv=custom, use_global_setpoints=True,
                         auto_global_origin=auto_origin, auto_launch_position=False, mission_type=mission)
    points = execute.await_args.kwargs['_managed_waypoints']
    assert len(points) == 2
    assert tuple(points[0][1:4]) == first
    assert points[1][11:] == ('70', 4, 5, 6)
    row = show.read_config('/poisoned-config.json')
    assert (row.hw_id, row.pos_id, row.initial_x, row.initial_y) == (1, 7, 17.0, -4.0)
    assert show.get_expected_position_from_trajectory(7, False) == (17.0, -4.0)


@pytest.mark.asyncio
async def test_managed_origin_is_pinned_and_does_not_consult_command_file_or_network(selected, monkeypatch):
    import drone_show as show
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', selected)
    monkeypatch.setattr(show.requests, 'get', Mock(side_effect=AssertionError('mutable origin fetch')))
    monkeypatch.setattr(show.LEDController, 'get_instance', Mock(side_effect=AssertionError('LED before input')))
    value = await show.fetch_origin_with_fallback(None)
    assert value == {'lat': 48.0, 'lon': 2.0, 'alt': 100.0, 'source': 'project'}


@pytest.mark.asyncio
@pytest.mark.parametrize('fallback', [False, True])
async def test_supervisor_passes_csv_and_selection_through_real_exec(selected, monkeypatch, tmp_path, fallback):
    import asyncio
    from src.drone_setup import DroneSetup
    from src.drone_config import DroneConfig
    from src.params import Params
    monkeypatch.setattr(Params, 'runtime_mode', 'sitl')
    config = DroneConfig(hw_id=1, native_context=selected)
    config.mission = 1
    config.current_command_id = 'managed-show'
    setup = DroneSetup(Params(), config)
    child = tmp_path / 'drone_show.py'
    child.write_text('import json,os; from src.project_data.child_context_transport import resolve_mission_context; '
        'from src.project_data.mission_input_transport import consume_mission_input; c=resolve_mission_context(); '
        'i=consume_mission_input(c,"standard_show"); p=i.first_position(); '
        'print(json.dumps({"digest":c.digest,"position":p,"sid":os.getsid(0),"pid":os.getpid()})); i.close()')
    monkeypatch.setattr(setup, '_get_script_path', lambda _: str(child))
    monkeypatch.setattr(setup, '_get_python_exec_path', lambda: sys.executable)
    monkeypatch.setenv('PYTHONPATH', str(Path.cwd()))
    monkeypatch.setenv('MDS_MISSION_INPUT_FD', 'ambient-invalid-input')
    if fallback:
        monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', AsyncMock(side_effect=NotImplementedError))
    async def monitor(*_args, **_kwargs): pass
    monkeypatch.setattr(setup, '_monitor_script_process', monitor)
    monkeypatch.setattr(setup, '_report_execution_start_to_gcs', AsyncMock())
    result = await setup.execute_mission_script('drone_show.py', '--mission_type 1')
    assert result[0], result
    record = next(iter(setup.running_processes.values()))
    stdout, stderr = await asyncio.to_thread(record.process.communicate) if fallback else await record.process.communicate()
    assert record.process.returncode == 0, stderr
    value = json.loads(stdout.decode().splitlines()[-1])
    assert value['digest'] == selected.digest and value['position'] == [17.0, -4.0]
    assert value['sid'] == value['pid']


def test_command_attached_origin_must_match_selected_project(selected, tmp_path, monkeypatch):
    from tests.test_command_installation import _build_communicator
    from src.command_installation import CommandInstallationRejected
    communicator, _, _ = _build_communicator(tmp_path, monkeypatch)
    communicator._native_context = selected
    command = {'mission_type': 1, 'trigger_time': 0, 'auto_global_origin': True,
               'origin': {'lat': 48.0, 'lon': 2.0, 'alt': 100.0}}
    prepared = communicator._prepare_command(command)
    try:
        assert prepared.artifact_paths == ()
    finally:
        prepared.discard()
    with pytest.raises(CommandInstallationRejected, match='selected project origin'):
        communicator._prepare_command({**command, 'origin': {**command['origin'], 'alt': 101.0}})


def changed_context(selected, paths, data=None, *, version=None):
    value = json.loads(selected._projection_bytes)
    if data is not None:
        from src.project_data.assets import AssetStore
        info = AssetStore(paths.assets).put(data)
        for entry in value['mission_assets']['assets'].values():
            entry.update(sha256=info.sha256, size_bytes=info.size_bytes)
    if version == 1:
        value['mission_assets']['version'] = 1
        value['mission_assets'].pop('show_starts')
    projection = build_projection(**SCOPE, revision=1, payload=value['payload'], mission_assets=value['mission_assets'])
    return SelectedNativeContext.from_projection(projection, process_boot_id='reader-test', hw_id=1, mode='sitl')


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', ['missing_columns', 'nonfinite'])
@pytest.mark.parametrize('mission', [1, 3])
async def test_digest_valid_invalid_csv_never_enters_runtime(selected, paths, monkeypatch, bad, mission):
    import drone_show as show
    if bad == 'missing_columns':
        data = b't,px,py,pz\n0,17,-4,0\n1,19,-4,-8\n'
    else:
        from src.project_data.mission_input_transport import open_selected_mission_input
        with open_selected_mission_input(selected, 'standard_show') as stream:
            data = stream.stream.read().replace(b'1,1,19,', b'1,1,nan,')
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', changed_context(selected, paths, data))
    execute = AsyncMock()
    monkeypatch.setattr(show, '_run_drone', execute)
    with pytest.raises(ValueError):
        await show.run_drone(0, use_global_setpoints=True, auto_global_origin=False, mission_type=mission)
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_v1_auto_origin_missing_launch_geometry_rejects_before_runtime(selected, paths, monkeypatch):
    import drone_show as show
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', changed_context(selected, paths, version=1))
    execute = AsyncMock()
    monkeypatch.setattr(show, '_run_drone', execute)
    with pytest.raises(ValueError, match='launch geometry'):
        await show.run_drone(0, use_global_setpoints=True, auto_global_origin=True, mission_type=1)
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_identity_change_during_parse_rejects_before_runtime(selected, monkeypatch):
    import drone_show as show
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', selected)
    parse = show.read_trajectory_file
    def swap(*args, **kwargs):
        result = parse(*args, **kwargs)
        path = Path(os.environ['MDS_NODE_IDENTITY_FILE'])
        value = json.loads(path.read_text())
        value['node_uuid'] = '97f422de-92f6-4d15-9c75-c2757f6201d0'
        path.write_text(json.dumps(value))
        return result
    monkeypatch.setattr(show, 'read_trajectory_file', swap)
    execute = AsyncMock()
    monkeypatch.setattr(show, '_run_drone', execute)
    with pytest.raises(ValueError):
        await show.run_drone(0, use_global_setpoints=True, auto_global_origin=False, mission_type=1)
    execute.assert_not_awaited()


@pytest.mark.parametrize('missing', ['project', 'mission'])
def test_actual_show_import_rejects_partial_handoff(selected, tmp_path, missing):
    import subprocess
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    from src.project_data.mission_input_transport import open_selected_mission_input, encode_mission_fd, MISSION_INPUT_FD_ENV
    with prepare_child_context(selected) as projection, open_selected_mission_input(selected, 'standard_show') as asset:
        descriptor = asset.stream.fileno() if missing == 'project' else projection.fileno()
        variable = MISSION_INPUT_FD_ENV if missing == 'project' else PROJECT_CONTEXT_FD_ENV
        value = encode_mission_fd(asset) if missing == 'project' else str(descriptor)
        code = ('import os; '
                '\ntry: import drone_show\n'
                'except ValueError as exc:\n'
                ' assert "Incomplete" in str(exc), str(exc)\n'
                f' try: os.fstat({descriptor})\n'
                ' except OSError: pass\n'
                ' else: raise AssertionError("inherited FD leaked")\n'
                'else: raise AssertionError("partial handoff imported show")\n')
        result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path,
            env={**os.environ, 'PYTHONPATH': str(Path.cwd()), variable: value},
            pass_fds=(descriptor,), text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_mission_stream_is_closed_before_runtime_entry(selected, monkeypatch):
    import drone_show as show
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', selected)
    consume = show.consume_mission_input
    opened = []
    def track(*args, **kwargs):
        value = consume(*args, **kwargs)
        opened.append(value)
        return value
    monkeypatch.setattr(show, 'consume_mission_input', track)
    async def execute(*args, **kwargs):
        assert opened and opened[0].stream.closed
        assert len(kwargs['_managed_waypoints']) == 2
    monkeypatch.setattr(show, '_run_drone', execute)
    await show.run_drone(0, use_global_setpoints=True, auto_global_origin=False, mission_type=1)


@pytest.mark.asyncio
async def test_hover_uses_selected_shared_input_without_legacy_filename(selected, monkeypatch):
    import drone_show as show
    value = json.loads(selected._projection_bytes)
    manifest = value['mission_assets']
    manifest['assets']['hover'] = dict(manifest['assets']['custom_show'])
    projection = build_projection(**SCOPE, revision=1, payload=value['payload'], mission_assets=manifest)
    context = SelectedNativeContext.from_projection(projection, process_boot_id='hover-reader', hw_id=1, mode='sitl')
    monkeypatch.setattr(show, 'NATIVE_CONTEXT', context)
    execute = AsyncMock()
    monkeypatch.setattr(show, '_run_drone', execute)
    await show.run_drone(0, use_global_setpoints=False, mission_type=106)
    points = execute.await_args.kwargs['_managed_waypoints']
    assert tuple(points[0][1:4]) == (0.0, 0.0, 0.0)
    assert len(points) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('mission,method,filename', [
    (106, '_execute_hover_test', 'hover_test_csv_file_name'),
    (3, '_execute_custom_drone_show', 'custom_csv_file_name'),
])
async def test_managed_handlers_do_not_require_legacy_csv_filename(selected, monkeypatch, mission, method, filename):
    from src.drone_setup import DroneSetup
    from src.drone_config import DroneConfig
    from src.params import Params
    config = DroneConfig(hw_id=1, native_context=selected)
    config.mission = mission
    setup = DroneSetup(Params(), config)
    monkeypatch.setattr(setup.params, filename, None)
    monkeypatch.setattr(setup, '_check_mission_conditions', lambda *args: True)
    monkeypatch.setattr(setup, '_prepare_mission_start', lambda *args: 0)
    launch = AsyncMock(return_value=(True, 'started'))
    monkeypatch.setattr(setup, 'execute_mission_script', launch)
    result = await getattr(setup, method)(0, 0)
    assert result[0]
    launch.assert_awaited_once()
    assert '--custom_csv' not in str(launch.await_args)
