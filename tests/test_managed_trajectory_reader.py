"""The selected trajectory is keyed by hardware identity and its processing session."""
import hashlib
import json
from unittest.mock import AsyncMock, Mock

import pytest
import swarm_trajectory_mission as mission
from src.project_data.native_context import SelectedNativeContext
from src.project_data.node_cache import build_projection
from tests.test_managed_show_reader import selected, paths, open_cache
from tests.test_project_node_cache import SCOPE


@pytest.fixture
def trajectory(selected, paths):
    from src.project_data.assets import AssetStore
    data = b't,lat,lon,alt,vx,vy,vz,ax,ay,az,yaw,mode\n' + b''.join(
        f'{index},48.0,2.0,{110+index/10},0,0,0,0,0,0,0,70\n'.encode() for index in range(10))
    info = AssetStore(paths.assets).put(data)
    manifest = {'version': 2, 'show_starts': {}, 'assets': {'swarm_trajectory': {
        'sha256': info.sha256, 'size_bytes': info.size_bytes, 'selector': 1,
        'source_revision': 'c' * 32, 'source_generation': 2}}}
    projection = build_projection(**SCOPE, revision=2, payload=selected.payload, mission_assets=manifest)
    context = SelectedNativeContext.from_projection(projection, process_boot_id='trajectory-reader', hw_id=1, mode='sitl')
    return context, {'revision': 'c' * 32, 'files': {'1': info.sha256}}


@pytest.mark.parametrize('bad', [None, 'session', 'hw_id', 'digest'])
def test_prepare_commit_verifier_reads_selected_object_not_checkout(trajectory, bad):
    from src.swarm_trajectory_contract import verify_local_package
    context, package = trajectory
    hw_id = '1'
    if bad == 'session': package = {**package, 'revision': 'd' * 32}
    if bad == 'hw_id': hw_id = '7'
    if bad == 'digest': package = {**package, 'files': {'1': 'b' * 64}}
    if bad is None:
        verify_local_package(package, hw_id, '/poisoned/no-file.csv', native_context=context)
    else:
        with pytest.raises(ValueError):
            verify_local_package(package, hw_id, '/poisoned/no-file.csv', native_context=context)


@pytest.mark.asyncio
async def test_real_trajectory_parser_runs_before_sdk_and_preserves_global_values(trajectory, monkeypatch):
    context, package = trajectory
    monkeypatch.setattr(mission, 'NATIVE_CONTEXT', context)
    monkeypatch.setattr(mission.Params, 'get_swarm_trajectory_file_path', Mock(side_effect=AssertionError('checkout path')))
    execute = AsyncMock()
    monkeypatch.setattr(mission, '_run_swarm_trajectory_mission', execute)
    await mission.run_swarm_trajectory_mission(0, position_id_override=1,
        expected_trajectory_sha256=package['files']['1'], expected_trajectory_revision=package['revision'])
    points = execute.await_args.kwargs['_managed_waypoints']
    assert len(points) == 10
    assert points[0][1:4] == (48.0, 2.0, 110.0)
    assert points[-1][3] == 110.9


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['session', 'digest', 'slot'])
async def test_different_command_or_slot_never_enters_runtime(trajectory, monkeypatch, change):
    context, package = trajectory
    monkeypatch.setattr(mission, 'NATIVE_CONTEXT', context)
    execute = AsyncMock()
    monkeypatch.setattr(mission, '_run_swarm_trajectory_mission', execute)
    with pytest.raises(ValueError):
        await mission.run_swarm_trajectory_mission(0, position_id_override=7 if change == 'slot' else 1,
            expected_trajectory_sha256='e' * 64 if change == 'digest' else package['files']['1'],
            expected_trajectory_revision='d' * 32 if change == 'session' else package['revision'])
    execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_shared_native_api_verifier_does_not_evaluate_legacy_path(trajectory):
    from src.drone_api_server import DroneAPIServer
    from types import SimpleNamespace
    context, package = trajectory
    server = SimpleNamespace(_native_context=context, drone_config=SimpleNamespace(hw_id=1),
        params=SimpleNamespace(get_swarm_trajectory_file_path=Mock(side_effect=AssertionError('legacy path'))))
    await DroneAPIServer._verify_trajectory_package(server, package)


@pytest.mark.asyncio
async def test_supervisor_sends_trajectory_context_and_readonly_bytes(trajectory, tmp_path, monkeypatch):
    import asyncio
    import os
    import sys
    from pathlib import Path
    from src.drone_setup import DroneSetup
    from src.drone_config import DroneConfig
    from src.params import Params
    context, package = trajectory
    config = DroneConfig(hw_id=1, native_context=context)
    config.mission = 4
    config.current_command_id = 'trajectory-command'
    config.swarm_trajectory_request = package
    setup = DroneSetup(Params(), config)
    child = tmp_path / 'swarm_trajectory_mission.py'
    child.write_text('import json; from src.project_data.mission_input_transport import resolve_show_context,consume_mission_input; '
        'c,s=resolve_show_context(); i=consume_mission_input(c,"swarm_trajectory"); '
        'print(json.dumps({"hw":c.hw_id,"pos":c.fleet_entry()["pos_id"],"source":c.mission_asset("swarm_trajectory")["source_revision"],"bytes":len(i.stream.read())})); i.close()')
    monkeypatch.setattr(setup, '_get_script_path', lambda _: str(child))
    monkeypatch.setattr(setup, '_get_python_exec_path', lambda: sys.executable)
    monkeypatch.setenv('PYTHONPATH', str(Path.cwd()))
    monkeypatch.setattr(setup, '_monitor_script_process', AsyncMock())
    monkeypatch.setattr(setup, '_report_execution_start_to_gcs', AsyncMock())
    result = await setup.execute_mission_script('swarm_trajectory_mission.py', '')
    assert result[0], result
    process = next(iter(setup.running_processes.values())).process
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr
    value = json.loads(stdout.decode().splitlines()[-1])
    assert (value['hw'], value['pos'], value['source']) == (1, 7, package['revision'])
    assert value['bytes'] > 0
