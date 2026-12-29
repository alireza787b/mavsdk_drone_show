"""Private inherited configuration is input, never command authority."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

from src.project_data.native_context import SelectedNativeContext
from tests.test_project_node_cache import _projection


@pytest.fixture
def context(monkeypatch, tmp_path):
    identity = tmp_path / "identity.json"
    identity.write_text(json.dumps({"node_uuid": "device-a", "hw_id": 1, "runtime_mode": "sitl"}))
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(identity))
    monkeypatch.setenv("MDS_MODE", "sitl")
    monkeypatch.setenv("MDS_HW_ID", "1")
    return SelectedNativeContext.from_projection(_projection(), process_boot_id="parent-boot", hw_id=1, mode="sitl")


def test_context_crosses_real_exec_without_checkout_or_cache(context, tmp_path):
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    with prepare_child_context(context) as stream:
        code = "import json,os; from src.project_data.child_context_transport import consume_child_context, PROJECT_CONTEXT_FD_ENV; c=consume_child_context(); print(json.dumps({'row':c.fleet_entry(),'digest':c.digest,'again':consume_child_context(),'env_removed':PROJECT_CONTEXT_FD_ENV not in os.environ}))"
        result = subprocess.run([sys.executable, "-c", code], pass_fds=(stream.fileno(),),
            env={**os.environ, PROJECT_CONTEXT_FD_ENV: str(stream.fileno()), "PYTHONPATH": str(Path.cwd())},
            cwd=tmp_path, text=True, capture_output=True, check=True)
    value = json.loads(result.stdout)
    assert value["row"] == context.fleet_entry()
    assert value["digest"] == context.digest
    assert value["again"] is None and value["env_removed"]


@pytest.mark.parametrize("raw", ["", "0", "1", "2", "-1", "abc", "999999", "9999999999999999"])
def test_bad_present_descriptor_never_becomes_legacy(raw):
    from src.project_data.child_context_transport import consume_child_context, PROJECT_CONTEXT_FD_ENV
    env = {PROJECT_CONTEXT_FD_ENV: raw}
    with pytest.raises(ValueError):
        consume_child_context(environ=env)
    assert PROJECT_CONTEXT_FD_ENV not in env


def test_missing_optional_input_is_legacy():
    from src.project_data.child_context_transport import consume_child_context
    assert consume_child_context(environ={}) is None


@pytest.mark.parametrize("hw_id,accepted", [(True, False), (1.0, False), ("1", True)])
def test_installed_slot_uses_same_typed_identity_contract(context, hw_id, accepted):
    from src.project_data.child_context_transport import prepare_child_context, consume_child_context, PROJECT_CONTEXT_FD_ENV
    Path(os.environ["MDS_NODE_IDENTITY_FILE"]).write_text(json.dumps({
        "node_uuid": "device-a", "hw_id": hw_id, "runtime_mode": "sitl"}))
    stream = prepare_child_context(context)
    try:
        if accepted:
            assert consume_child_context(environ={PROJECT_CONTEXT_FD_ENV: str(stream.fileno())}).hw_id == 1
        else:
            with pytest.raises(ValueError):
                consume_child_context(environ={PROJECT_CONTEXT_FD_ENV: str(stream.fileno())})
    finally:
        try:
            stream.close()
        except OSError:
            pass


def test_smart_swarm_uses_inherited_fleet_and_saved_formation(context, monkeypatch):
    import smart_swarm
    monkeypatch.setattr(smart_swarm, "NATIVE_CONTEXT", context, raising=False)
    monkeypatch.setattr(smart_swarm, "DRONE_CONFIG", {})
    monkeypatch.setattr(smart_swarm, "SWARM_CONFIG", {})
    monkeypatch.setattr("builtins.open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("checkout read")))
    smart_swarm.read_config("poisoned-config.json")
    smart_swarm.read_swarm("poisoned-swarm.json")
    assert smart_swarm.DRONE_CONFIG['1']['ip'] == '192.0.2.11'
    assert smart_swarm.SWARM_CONFIG['2']['follow'] == 1
    assert 'x' not in smart_swarm.DRONE_CONFIG['1']


async def test_connected_action_uses_inherited_row_before_sdk_start(context, monkeypatch):
    import actions
    monkeypatch.setattr(actions, "NATIVE_CONTEXT", context)
    monkeypatch.setattr(actions.ConfigLoader, "get_hw_id", lambda: 2)
    original = actions.ConfigLoader.read_config
    seen = []
    def read(hw_id, **kwargs):
        assert kwargs.get("native_context") is context
        seen.append(original(hw_id, **kwargs))
        return seen[-1]
    monkeypatch.setattr(actions.ConfigLoader, "read_config", read)
    monkeypatch.setattr(actions, "start_mavsdk_server", AsyncMock(return_value=None))
    await actions.perform_action("hold")
    assert seen == [context.fleet_entry()]
    assert actions.HW_ID == 1


@pytest.mark.parametrize("name", ["drone_show", "swarm_trajectory_mission"])
async def test_managed_asset_execution_entry_rejects_before_sdk(context, monkeypatch, name):
    import importlib
    from unittest.mock import Mock
    module = importlib.import_module(name)
    monkeypatch.setattr(module, "NATIVE_CONTEXT", context)
    sdk = AsyncMock(side_effect=AssertionError("SDK started before managed assets were resolved"))
    monkeypatch.setattr(module, "start_mavsdk_server", sdk)
    with pytest.raises(ValueError, match="[Mm]anaged.*[Aa]sset|Selected trajectory is unavailable"):
        if name == "drone_show":
            await module.run_drone(0, custom_csv="active.csv")
        else:
            await module.run_swarm_trajectory_mission(0, position_id_override=1)
    sdk.assert_not_called()


async def test_managed_launcher_does_not_pass_inputs_to_unreviewed_child(context, monkeypatch):
    from src.drone_setup import DroneSetup
    from src.drone_config import DroneConfig
    from src.params import Params
    from unittest.mock import AsyncMock, Mock
    monkeypatch.setattr(Params, "runtime_mode", "sitl")
    config = DroneConfig(hw_id=1, native_context=context)
    setup = DroneSetup(Params(), config)
    monkeypatch.setattr("src.drone_setup.os.path.isfile", lambda *a: True)
    spawn = AsyncMock(return_value=Mock(pid=99))
    monkeypatch.setattr("src.drone_setup.asyncio.create_subprocess_exec", spawn)
    async def monitor(*args, **kwargs):
        pass
    monkeypatch.setattr(setup, "_monitor_script_process", monitor)
    result = await setup.execute_mission_script("quickscout_mission.py", "")
    assert result[0] is False
    spawn.assert_not_awaited()


@pytest.mark.parametrize("name", ["drone_show", "swarm_trajectory_mission"])
def test_managed_show_reader_never_falls_back_to_checkout_assets(context, monkeypatch, name):
    import importlib
    module = importlib.import_module(name)
    monkeypatch.setattr(module, "NATIVE_CONTEXT", context, raising=False)
    monkeypatch.setattr(module, "HW_ID", 1)
    with pytest.raises(ValueError, match="[Mm]anaged.*[Aa]sset"):
        module.read_config("poisoned-config.json")


@pytest.mark.parametrize("fallback", [False, True])
async def test_launcher_preserves_existing_action_channel_and_child_selection(context, monkeypatch, tmp_path, fallback):
    from src.drone_setup import DroneSetup
    from src.drone_config import DroneConfig
    from src.enums import Mission
    from src.params import Params
    from src.action_result_protocol import ACTION_RESULT_FD_ENV
    monkeypatch.setattr(Params, "runtime_mode", "sitl")
    config = DroneConfig(hw_id=1, native_context=context)
    config.mission = Mission.HOLD.value
    config.current_command_id = "managed-command"
    setup = DroneSetup(Params(), config)
    child = tmp_path / "actions.py"
    child.write_text("import json,os; from src.project_data.child_context_transport import consume_child_context; "
        "c=consume_child_context(); print(json.dumps({'digest':c.digest,'row':c.fleet_entry(),'result_fd':os.environ.get('MDS_ACTION_RESULT_FD'),'sid':os.getsid(0),'pid':os.getpid()}))")
    monkeypatch.setattr(setup, "_get_script_path", lambda _: str(child))
    monkeypatch.setattr(setup, "_get_python_exec_path", lambda: sys.executable)
    if fallback:
        from unittest.mock import AsyncMock
        monkeypatch.setattr("src.drone_setup.asyncio.create_subprocess_exec", AsyncMock(side_effect=NotImplementedError))
    monkeypatch.setenv("PYTHONPATH", str(Path.cwd()))
    monkeypatch.setenv("MDS_PROJECT_DATA_CONTEXT_FD", "99999")
    async def monitor(*args, **kwargs):
        pass
    monkeypatch.setattr(setup, "_monitor_script_process", monitor)
    result = await setup.execute_mission_script("actions.py", "--action=hold")
    assert result[0]
    record = next(iter(setup.running_processes.values()))
    if fallback:
        import asyncio
        stdout, stderr = await asyncio.to_thread(record.process.communicate)
    else:
        stdout, stderr = await record.process.communicate()
    assert record.process.returncode == 0, stderr
    value = json.loads(stdout)
    assert value["digest"] == context.digest and value["row"] == context.fleet_entry()
    assert value["result_fd"] is not None
    assert value["sid"] == value["pid"]
    os.close(record.action_result_read_fd)


@pytest.mark.parametrize("kind", ["pipe", "linked", "malformed", "different_identity"])
def test_untrusted_or_wrong_identity_input_is_closed(context, tmp_path, monkeypatch, kind):
    from src.project_data.child_context_transport import prepare_child_context, consume_child_context, PROJECT_CONTEXT_FD_ENV
    if kind == "pipe":
        descriptor, writer = os.pipe()
        os.close(writer)
        stream = None
    elif kind == "linked":
        stream = (tmp_path / "input.json").open("w+b")
        stream.write(b"{}"); stream.flush(); stream.seek(0)
        descriptor = stream.fileno()
    else:
        stream = prepare_child_context(context)
        descriptor = stream.fileno()
        if kind == "malformed":
            os.write(descriptor, b"!")
            os.lseek(descriptor, 0, 0)
        else:
            Path(os.environ["MDS_NODE_IDENTITY_FILE"]).write_text(json.dumps({"node_uuid": "other", "hw_id": 1, "runtime_mode": "sitl"}))
    with pytest.raises(ValueError):
        consume_child_context(environ={PROJECT_CONTEXT_FD_ENV: str(descriptor)})
    with pytest.raises(OSError):
        os.fstat(descriptor)
    if stream is not None:
        try:
            stream.close()
        except OSError:
            pass
