"""The two documented show choices use the existing typed settings owner."""

import json
import os
import subprocess
import sys

import pytest

from src.project_data.settings_preset import empty_settings_preset, validate_settings_preset
from src.settings.env_registry import EnvRegistryError, coerce_value, load_env_registry


KEYS = {
    'MDS_SHOW_INITIAL_POSITION_CORRECTION': ('ENABLE_INITIAL_POSITION_CORRECTION', False),
    'MDS_SHOW_INITIAL_CLIMB_MODE': ('INITIAL_CLIMB_MODE', 'BODY_VELOCITY'),
}


def test_show_choices_have_one_typed_portable_owner():
    registry = load_env_registry()
    for key, (attribute, default) in KEYS.items():
        entry = registry.require(key)
        assert entry.params_attribute == attribute and entry.default == default
        assert entry.scope == 'node' and entry.project_portable and entry.editable
        assert entry.ui_visibility == 'advanced' and entry.restart_required == 'node_service'
    climb = registry.require('MDS_SHOW_INITIAL_CLIMB_MODE')
    assert set(climb.allowed_values) == {'BODY_VELOCITY', 'LOCAL_NED'}
    assert coerce_value(climb, 'local_ned', canonical_choices=True) == 'LOCAL_NED'
    for key, invalid in [('MDS_SHOW_INITIAL_POSITION_CORRECTION', 'perhaps'),
                         ('MDS_SHOW_INITIAL_CLIMB_MODE', 'GLOBAL')]:
        with pytest.raises(EnvRegistryError):
            coerce_value(registry.require(key), invalid)


@pytest.mark.parametrize('entries,expected', [
    ({}, [False, 'BODY_VELOCITY']),
    ({'MDS_SHOW_INITIAL_POSITION_CORRECTION': True, 'MDS_SHOW_INITIAL_CLIMB_MODE': 'local_ned'},
     [True, 'LOCAL_NED']),
    ({'MDS_SHOW_INITIAL_POSITION_CORRECTION': False, 'MDS_SHOW_INITIAL_CLIMB_MODE': 'BODY_VELOCITY'},
     [False, 'BODY_VELOCITY']),
])
def test_portable_show_choices_reach_a_fresh_runtime(tmp_path, entries, expected):
    profile = validate_settings_preset({**empty_settings_preset(), 'entries': entries})
    path = tmp_path / 'local.env'
    path.write_text(''.join(f'{key}={value}\n' for key, value in profile['entries'].items()))
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(tmp_path / 'logs'))
    script = ('import json; from src.params import Params; print(json.dumps('
              '[Params.ENABLE_INITIAL_POSITION_CORRECTION, Params.INITIAL_CLIMB_MODE]))')
    result = subprocess.run([sys.executable, '-c', script], env=env, text=True,
                            capture_output=True, check=True, timeout=20)
    assert json.loads(result.stdout) == expected


def test_malformed_installation_show_choices_keep_release_defaults(tmp_path):
    env = {key: value for key, value in os.environ.items() if not key.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(tmp_path / 'missing.env'), MDS_MODE='sitl',
               MDS_LOG_DIR=str(tmp_path / 'logs'), MDS_SHOW_INITIAL_POSITION_CORRECTION='perhaps',
               MDS_SHOW_INITIAL_CLIMB_MODE='GLOBAL')
    script = ('import json; from src.params import Params; print(json.dumps('
              '[Params.ENABLE_INITIAL_POSITION_CORRECTION, Params.INITIAL_CLIMB_MODE]))')
    result = subprocess.run([sys.executable, '-c', script], env=env, text=True,
                            capture_output=True, check=True, timeout=20)
    assert json.loads(result.stdout) == [False, 'BODY_VELOCITY']
