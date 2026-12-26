"""Parameter reads retain the same timing policy across transfer and startup."""
import json
import os
import subprocess
import sys

import pytest

from src.settings.env_registry import EnvRegistryError, coerce_value, load_env_registry
from src.project_data.settings_preset import (
    empty_settings_preset, preset_settings, validate_settings_preset,
)

FIELDS = {
    'SNAPSHOT_MAX_AGE_SEC': (60.0, 120.0),
    'MAVLINK_SNAPSHOT_TIMEOUT_SEC': (45.0, 70.0),
    'METADATA_FETCH_TIMEOUT_SEC': (2.5, 3.5),
}


def key(suffix):
    return 'MDS_PX4_PARAMETER_' + suffix


def test_legacy_fallback_timings_round_trip_without_editable_controls():
    names = {key('MAVLINK_HEARTBEAT_TIMEOUT_SEC'): '7.0', key('MAVLINK_IDLE_TIMEOUT_SEC'): '2.0'}
    existing = {**empty_settings_preset(), 'entries': names}

    assert validate_settings_preset(existing) == existing
    registry = {setting['name']: setting for setting in preset_settings()}
    for name in names:
        assert registry[name]['ui_visibility'] == 'hidden'
        assert load_env_registry().require(name).params_attribute is None


@pytest.mark.parametrize('suffix,values', list(FIELDS.items()))
def test_px4_access_has_one_typed_portable_node_owner(suffix, values):
    definition = load_env_registry().require(key(suffix))
    assert definition.scope == 'node' and definition.domain == 'px4'
    assert definition.params_attribute == 'PX4_PARAMETER_' + suffix
    assert definition.project_portable and definition.restart_required == 'node_service'
    assert float(definition.default) == values[0]
    for invalid in [0, -1, True, 'nan', 'inf']:
        with pytest.raises(EnvRegistryError):
            coerce_value(definition, invalid)
    if suffix == 'METADATA_FETCH_TIMEOUT_SEC':
        with pytest.raises(EnvRegistryError):
            coerce_value(definition, 0.49)
        assert coerce_value(definition, 0.5) == '0.5'


def test_px4_access_profile_and_fresh_process_use_saved_values_and_invalid_fallback(tmp_path):
    values = {key(suffix): value for suffix, (_, value) in FIELDS.items()}
    profile = validate_settings_preset({**empty_settings_preset(), 'entries': values})
    path = tmp_path / 'local.env'
    path.write_text(''.join(f'{name}={value}\n' for name, value in profile['entries'].items()))
    env = {name: value for name, value in os.environ.items() if not name.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(tmp_path / 'logs'))
    script = ('import json;from src.params import Params; names = ' + repr(list(FIELDS)) +
              ';print(json.dumps([getattr(Params,"PX4_PARAMETER_"+name) for name in names]))')
    def read():
        result = subprocess.run([sys.executable, '-c', script], env=env, text=True, capture_output=True,
                                timeout=20, check=True)
        return json.loads(result.stdout)
    assert read() == [value for _, value in FIELDS.values()]
    path.write_text(''.join(f'{name}=nan\n' for name in profile['entries']))
    assert read() == [default for default, _ in FIELDS.values()]
