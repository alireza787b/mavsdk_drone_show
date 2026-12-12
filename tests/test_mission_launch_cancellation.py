"""Cancellation must account for inherited inputs and a child spawned before receipt."""
import asyncio
import os
import signal
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from src.enums import Mission, State
from tests.test_managed_show_reader import selected, paths, open_cache


@pytest.fixture
def launch(selected, monkeypatch, tmp_path):
    import src.drone_setup as module
    from src.drone_config import DroneConfig
    from src.params import Params
    monkeypatch.setattr(Params, 'runtime_mode', 'sitl')
    config = DroneConfig(hw_id=1, native_context=selected)
    config.mission = Mission.DRONE_SHOW_FROM_CSV.value
    config.state = State.MISSION_EXECUTING.value
    config.current_command_id = 'cancelled-show'
    setup = module.DroneSetup(Params(), config)
    child = tmp_path / 'drone_show.py'
    child.write_text('import time; time.sleep(60)')
    monkeypatch.setattr(setup, '_get_script_path', lambda _: str(child))
    monkeypatch.setattr(setup, '_get_python_exec_path', lambda: sys.executable)
    inherited = []
    original_context = module.prepare_child_context
    original_input = module.prepare_mission_descriptor
    def context(*args):
        stream = original_context(*args)
        inherited.append(stream)
        return stream
    def mission_input(*args):
        descriptor = original_input(*args)
        inherited.append(descriptor.stream)
        return descriptor
    monkeypatch.setattr(module, 'prepare_child_context', context)
    monkeypatch.setattr(module, 'prepare_mission_descriptor', mission_input)
    monkeypatch.setattr(setup, '_report_execution_to_gcs', AsyncMock())
    monkeypatch.setattr(setup, '_report_execution_start_to_gcs', AsyncMock())
    return setup, config, inherited


@pytest.mark.parametrize('replacement', [False, True])
async def test_cancel_before_spawn_closes_selected_inputs_and_retires_only_its_claim(launch, monkeypatch, replacement):
    setup, config, inherited = launch
    entered, finish = asyncio.Event(), asyncio.Event()
    async def spawn(*args, **kwargs):
        entered.set()
        await finish.wait()
        raise asyncio.CancelledError
    monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', spawn)
    task = asyncio.create_task(setup.execute_mission_script('drone_show.py', ''))
    await entered.wait()
    if replacement:
        config.current_command_id = 'replacement'
        config.mission = Mission.LAND.value
        config.state = State.MISSION_READY.value
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(inherited) == 2
    assert all(stream.closed for stream in inherited)
    assert setup.get_recent_command_record('cancelled-show')['phase'] == 'failed'
    assert not setup.running_processes
    assert setup._active_mission_owner_token is None
    if replacement:
        assert (config.current_command_id, config.mission, config.state) == ('replacement', Mission.LAND.value, State.MISSION_READY.value)
    else:
        assert (config.mission, config.state) == (Mission.NONE.value, State.IDLE.value)
    setup._report_execution_to_gcs.assert_not_awaited()
    setup._report_execution_start_to_gcs.assert_not_awaited()


@pytest.mark.parametrize('spawn_stage', ['before_spawn', 'after_spawn', 'unresolved', 'unresolved_cancelled_cleanup'])
async def test_cancel_after_real_spawn_drains_receipt_and_stops_owned_process(launch, monkeypatch, spawn_stage):
    setup, config, inherited = launch
    real_spawn = asyncio.create_subprocess_exec
    entered, finish = asyncio.Event(), asyncio.Event()
    children = []
    async def delayed_receipt(*args, **kwargs):
        if spawn_stage == 'before_spawn':
            entered.set()
            await finish.wait()
        child = await real_spawn(*args, **kwargs)
        children.append(child)
        entered.set()
        await finish.wait()
        return child
    monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', delayed_receipt)
    monitor_finished = asyncio.Event()
    if spawn_stage.startswith('unresolved'):
        monkeypatch.setattr(setup, '_signal_process', lambda *_args, **_kwargs: False)
        if spawn_stage == 'unresolved_cancelled_cleanup':
            async def cancelled_cleanup(_record):
                raise asyncio.CancelledError
            monkeypatch.setattr(setup, '_stop_cancelled_mission_launch', cancelled_cleanup)
        original_monitor = setup._monitor_script_process
        async def monitor(*args, **kwargs):
            try:
                await original_monitor(*args, **kwargs)
            finally:
                monitor_finished.set()
        monkeypatch.setattr(setup, '_monitor_script_process', monitor)
    task = asyncio.create_task(setup.execute_mission_script('drone_show.py', ''))
    try:
        await entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(stream.closed for stream in inherited)
        if spawn_stage.startswith('unresolved'):
            record = next(iter(setup.running_processes.values()))
            assert record.process is children[0]
            assert setup._active_mission_owner_token == record.ownership_token
            assert children[0].returncode is None
            assert config.state == State.MISSION_EXECUTING.value
            assert not (await setup.execute_mission_script('drone_show.py', ''))[0]
        else:
            assert children[0].returncode is not None
            with pytest.raises(ProcessLookupError):
                os.killpg(children[0].pid, 0)
            assert not setup.running_processes
            assert setup._active_mission_owner_token is None
            assert (config.mission, config.state) == (Mission.NONE.value, State.IDLE.value)
        expected_phase = 'executing' if spawn_stage.startswith('unresolved') else 'failed'
        assert setup.get_recent_command_record('cancelled-show')['phase'] == expected_phase
        setup._report_execution_to_gcs.assert_not_awaited()
        setup._report_execution_start_to_gcs.assert_not_awaited()
    finally:
        finish.set()
        for child in children:
            if child.returncode is None:
                os.killpg(child.pid, signal.SIGKILL)
            if spawn_stage.startswith('unresolved'):
                await asyncio.wait_for(monitor_finished.wait(), timeout=5)
                await child.wait()
            else:
                await child.communicate()
        for stream in inherited:
            stream.close()


@pytest.mark.parametrize('script,mission', [('actions.py', Mission.HOLD), ('smart_swarm.py', Mission.SMART_SWARM)])
async def test_cancel_before_spawn_closes_result_and_swarm_channels(launch, monkeypatch, tmp_path, script, mission):
    setup, config, inherited = launch
    config.mission = mission.value
    child = tmp_path / script
    child.write_text('')
    monkeypatch.setattr(setup, '_get_script_path', lambda _: str(child))
    original_pipe = os.pipe
    descriptors = []
    def pipe():
        pair = original_pipe()
        descriptors.extend(pair)
        return pair
    monkeypatch.setattr('src.drone_setup.os.pipe', pipe)
    entered, finish = asyncio.Event(), asyncio.Event()
    async def spawn(*args, **kwargs):
        descriptors.extend(kwargs['pass_fds'])
        entered.set()
        await finish.wait()
        raise asyncio.CancelledError
    monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', spawn)
    task = asyncio.create_task(setup.execute_mission_script(script, ''))
    await entered.wait()
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert descriptors
    for descriptor in set(descriptors):
        with pytest.raises(OSError):
            os.fstat(descriptor)
    assert all(stream.closed for stream in inherited)
    assert setup.get_recent_command_record('cancelled-show')['phase'] == 'failed'


@pytest.mark.asyncio
async def test_cancelled_async_unavailability_does_not_start_popen_fallback(launch, monkeypatch):
    setup, config, inherited = launch
    entered, finish = asyncio.Event(), asyncio.Event()
    async def unavailable(*args, **kwargs):
        entered.set()
        await finish.wait()
        raise NotImplementedError
    fallback = Mock(side_effect=AssertionError('cancelled fallback attempted'))
    monkeypatch.setattr('src.drone_setup.asyncio.create_subprocess_exec', unavailable)
    monkeypatch.setattr('src.drone_setup.subprocess.Popen', fallback)
    task = asyncio.create_task(setup.execute_mission_script('drone_show.py', ''))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(inherited) == 2
    assert all(stream.closed for stream in inherited)
    assert setup.get_recent_command_record('cancelled-show')['phase'] == 'failed'
    assert not setup.running_processes
    assert setup._active_mission_owner_token is None
    assert (config.mission, config.state) == (Mission.NONE.value, State.IDLE.value)
    setup._report_execution_to_gcs.assert_not_awaited()
    setup._report_execution_start_to_gcs.assert_not_awaited()
    assert fallback.call_count == 0, "Popen fallback was attempted after cancellation"
