"""Pinned readonly mission bytes cross the existing exec descriptor boundary."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from src.project_data.native_context import SelectedNativeContext
from tests.test_project_node_cache import paths, open_cache, SCOPE, _plan, _select
from tests.test_companion_mission_assets import CSV, projected, manifest


@pytest.fixture
def context(paths, open_cache, tmp_path, monkeypatch):
    cache = open_cache()
    cache.assets.put(CSV)
    value = projected(manifest())
    _select(cache, value)
    identity = tmp_path / 'identity.json'
    identity.write_text(json.dumps({'node_uuid': SCOPE['device_uuid'], 'hw_id': 1, 'runtime_mode': 'sitl'}))
    for key, value in {'MDS_NODE_IDENTITY_FILE': str(identity), 'MDS_LOCAL_ENV_FILE': str(tmp_path / 'none.env'),
        'MDS_MODE': 'sitl', 'MDS_HW_ID': '1', 'MDS_DATA_ROOT': str(paths.root)}.items():
        monkeypatch.setenv(key, value)
    return SelectedNativeContext.from_projection(projected(manifest()), process_boot_id='parent', hw_id=1, mode='sitl')


def test_real_exec_uses_verified_readonly_handle_and_pinned_context(context, tmp_path):
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    from src.project_data.mission_input_transport import open_selected_mission_input, encode_mission_fd, MISSION_INPUT_FD_ENV
    with prepare_child_context(context) as projection, open_selected_mission_input(context, 'standard_show') as asset:
        code = ('import json,os; from src.project_data.child_context_transport import resolve_mission_context; '
                'from src.project_data.mission_input_transport import consume_mission_input,MISSION_INPUT_FD_ENV; '
                'c=resolve_mission_context(); i=consume_mission_input(c,"standard_show"); '
                'print(json.dumps({"bytes":i.stream.read().decode(),"digest":c.digest,"removed":MISSION_INPUT_FD_ENV not in os.environ})); i.close()')
        result = subprocess.run([sys.executable, '-c', code], cwd=tmp_path,
            env={**os.environ, 'PYTHONPATH': str(Path.cwd()), PROJECT_CONTEXT_FD_ENV: str(projection.fileno()),
                 MISSION_INPUT_FD_ENV: encode_mission_fd(asset)},
            pass_fds=(projection.fileno(), asset.stream.fileno()), text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {'bytes': CSV.decode(), 'digest': context.digest, 'removed': True}


def test_role_mismatch_closes_inherited_handle(context):
    from src.project_data.mission_input_transport import open_selected_mission_input, encode_mission_fd, consume_mission_input, MISSION_INPUT_FD_ENV
    original = open_selected_mission_input(context, 'standard_show')
    descriptor = os.dup(original.stream.fileno())
    try:
        with pytest.raises(ValueError):
            consume_mission_input(context, 'hover', environ={MISSION_INPUT_FD_ENV: json.dumps({'fd': descriptor, 'role': 'standard_show'})})
        with pytest.raises(OSError): os.fstat(descriptor)
    finally:
        original.close()


def test_standalone_pinned_asset_open_is_readonly_and_legacy_absence_stays_absent(context):
    from src.project_data.mission_input_transport import consume_mission_input
    with consume_mission_input(context, 'standard_show', environ={}) as selected:
        assert selected.stream.read() == CSV
        assert selected.first_position() == (0.0, 0.0)
    assert consume_mission_input(None, 'standard_show', environ={}) is None


def test_parent_handoff_does_not_hash_on_the_control_loop(context, monkeypatch):
    from src.project_data.assets import AssetStore
    from src.project_data.mission_input_transport import prepare_mission_descriptor
    def no_hash(*_args, **_kwargs):
        raise AssertionError('supervisor hashed a mission CSV')
    monkeypatch.setattr(AssetStore, '_verify_handle', no_hash)
    with prepare_mission_descriptor(context, 'standard_show') as selected:
        assert selected.stream.fileno() >= 3


@pytest.mark.parametrize('bad', ['writable', 'wrong_bytes', 'wrong_size'])
def test_untrusted_descriptor_is_rejected_and_closed(context, tmp_path, bad):
    from src.project_data.mission_input_transport import consume_mission_input, MISSION_INPUT_FD_ENV
    path = tmp_path / 'untrusted.csv'
    path.write_bytes(CSV if bad != 'wrong_bytes' else b'!' + CSV[1:])
    if bad == 'wrong_size':
        with path.open('wb') as stream: stream.truncate(4 * 1024 * 1024)
    descriptor = os.open(path, os.O_RDWR if bad == 'writable' else os.O_RDONLY)
    with pytest.raises(ValueError):
        consume_mission_input(context, 'standard_show', environ={MISSION_INPUT_FD_ENV:
            json.dumps({'fd': descriptor, 'role': 'standard_show'})})
    with pytest.raises(OSError): os.fstat(descriptor)


@pytest.mark.parametrize('missing', ['project', 'mission'])
def test_partial_supervised_handoff_closes_descriptor_without_fallback(context, missing):
    from src.project_data.child_context_transport import prepare_child_context, PROJECT_CONTEXT_FD_ENV
    from src.project_data.mission_input_transport import (
        open_selected_mission_input, encode_mission_fd, MISSION_INPUT_FD_ENV, resolve_show_context)
    with prepare_child_context(context) as projection, open_selected_mission_input(context, 'standard_show') as asset:
        descriptor = os.dup(asset.stream.fileno() if missing == 'project' else projection.fileno())
        env = ({MISSION_INPUT_FD_ENV: json.dumps({'fd': descriptor, 'role': 'standard_show'})}
               if missing == 'project' else {PROJECT_CONTEXT_FD_ENV: str(descriptor)})
        with pytest.raises(ValueError, match='Incomplete'):
            resolve_show_context(environ=env)
        assert env == {}
        with pytest.raises(OSError): os.fstat(descriptor)


def test_supervised_context_requires_its_mission_descriptor(context):
    from src.project_data.mission_input_transport import consume_mission_input
    with pytest.raises(ValueError, match='descriptor'):
        consume_mission_input(context, 'standard_show', environ={}, require_descriptor=True)
