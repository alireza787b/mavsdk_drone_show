"""Exercise mission locators without importing SDK/control process side effects."""
import ast
import os
from pathlib import Path

import pytest
from src.mavsdk_runtime import installed_mavsdk_server_path

ROOT = Path(__file__).resolve().parents[1]


def locator(filename, checkout):
    source = ast.parse((ROOT / filename).read_text())
    function = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                    and node.name in {'get_mavsdk_server_path', 'find_mavsdk_server'})
    namespace = {'__file__': str(checkout / filename), 'os': os,
                 'installed_mavsdk_server_path': installed_mavsdk_server_path}
    exec(compile(ast.Module(body=[function], type_ignores=[]), filename, 'exec'), namespace)
    return namespace[function.name]


@pytest.mark.parametrize('filename', ['drone_show.py', 'swarm_trajectory_mission.py',
                                      'actions.py', 'quickscout_mission.py'])
def test_mission_server_follows_nondefault_installation(filename, monkeypatch, tmp_path):
    checkout = tmp_path / 'custom install' / 'software'
    checkout.mkdir(parents=True)
    binary = checkout / 'mavsdk_server'
    binary.write_text('installed server')
    monkeypatch.delenv('MAVSDK_SERVER_PATH', raising=False)
    monkeypatch.setenv('HOME', str(tmp_path / 'other-home'))
    monkeypatch.chdir(tmp_path)
    assert locator(filename, checkout)() == str(binary)


@pytest.mark.parametrize('filename', ['actions.py', 'quickscout_mission.py'])
def test_optional_override_and_parent_fallback_preserved(filename, monkeypatch, tmp_path):
    checkout = tmp_path / 'software'
    checkout.mkdir()
    override = tmp_path / 'override'
    override.write_text('explicit server')
    monkeypatch.setenv('MAVSDK_SERVER_PATH', str(override))
    find = locator(filename, checkout)
    assert find() == str(override)
    monkeypatch.delenv('MAVSDK_SERVER_PATH')
    parent_binary = tmp_path / 'mavsdk_server'
    parent_binary.write_text('legacy parent server')
    assert Path(find()).resolve() == parent_binary
    parent_binary.unlink()
    assert find() is None
