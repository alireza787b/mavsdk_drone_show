"""Precision Move settings have one native node owner and truthful readback."""

from types import SimpleNamespace

import pytest

from src.settings.env_registry import EnvRegistryError, coerce_value, load_env_registry
from src.settings.env_status import build_node_env_response
from src.settings.env_status import validate_node_env_candidate


PRECISION = {
    "DEFAULT_SPEED_MPS": ("float", 1.0, 0, None),
    "MAX_SPEED_MPS": ("float", 5.0, 0, None),
    "MAX_VERTICAL_SPEED_MPS": ("float", 1.25, 0, None),
    "MAX_ACCELERATION_MPS2": ("float", 2.0, 0, None),
    "MAX_JERK_MPS3": ("float", 4.0, 0, None),
    "SETTLE_SPEED_MPS": ("float", 0.1, 0, None),
    "POSITION_GAIN": ("float", 0.5, 0, None),
    "VELOCITY_DAMPING_GAIN": ("float", 0.35, 0, None),
    "DEFAULT_POSITION_TOLERANCE_M": ("float", 0.15, 0, None),
    "MIN_POSITION_TOLERANCE_M": ("float", 0.05, 0, None),
    "DEFAULT_YAW_TOLERANCE_DEG": ("float", 5.0, 0, None),
    "DEFAULT_SETTLE_TIME_SEC": ("float", 1.0, 0, None),
    "DEFAULT_TIMEOUT_SEC": ("float", 30.0, 0, None),
    "MAX_TIMEOUT_SEC": ("float", 180.0, 0, None),
    "CONTROL_RATE_HZ": ("float", 10.0, 2, None),
    "MAX_TRANSLATION_M": ("float", 100.0, 0, None),
    "MIN_AIRBORNE_ALTITUDE_M": ("float", 0.3, 0, None),
}


def key(suffix):
    return f"MDS_PRECISION_MOVE_{suffix}"


@pytest.mark.parametrize(
    "suffix,value_type,default,minimum,maximum",
    [(suffix, *values) for suffix, values in PRECISION.items()],
)
def test_precision_move_is_one_portable_node_binding(suffix, value_type, default, minimum, maximum):
    entry = load_env_registry().require(key(suffix))
    assert entry.scope == "node"
    assert entry.domain == "precision_move"
    assert entry.params_attribute == f"PRECISION_MOVE_{suffix}"
    assert entry.project_portable is True
    assert entry.value_type == value_type
    assert float(coerce_value(entry, default)) == default
    if minimum:
        assert float(coerce_value(entry, minimum)) == minimum
        with pytest.raises(EnvRegistryError):
            coerce_value(entry, minimum / 2)


def test_precision_move_running_values_are_read_from_the_serving_node_params_not_disk(tmp_path, monkeypatch):
    env_file = tmp_path / "local.env"
    env_file.write_text(
        "MDS_HW_ID=7\nMDS_PRECISION_MOVE_DEFAULT_SPEED_MPS=4\n"
        "MDS_PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M=0.8\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(env_file))
    running_values = {
        f"PRECISION_MOVE_{suffix}": default for suffix, (_kind, default, _minimum, _maximum) in PRECISION.items()
    }
    running_values.update(PRECISION_MOVE_DEFAULT_SPEED_MPS=1.5, PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M=0.6)
    response = build_node_env_response(running_hw_id="7", running_params=SimpleNamespace(**running_values))
    values = {row["name"]: row for row in response["values"]}
    assert values[key("DEFAULT_SPEED_MPS")]["value"] == "4"
    assert values[key("DEFAULT_SPEED_MPS")]["effective_value"] == "1.5"
    assert values[key("MIN_AIRBORNE_ALTITUDE_M")]["value"] == "0.8"
    assert values[key("MIN_AIRBORNE_ALTITUDE_M")]["effective_value"] == "0.6"
    assert all(values[key(suffix)]["effective_source"] == "running_companion" for suffix in PRECISION)


def test_precision_move_related_limits_validate_as_one_native_candidate():
    with pytest.raises(EnvRegistryError, match="default speed"):
        validate_node_env_candidate({}, {
            key("DEFAULT_SPEED_MPS"): "6",
            key("MAX_SPEED_MPS"): "5",
        })
    with pytest.raises(EnvRegistryError, match="default timeout"):
        validate_node_env_candidate({}, {
            key("DEFAULT_TIMEOUT_SEC"): "181",
            key("MAX_TIMEOUT_SEC"): "180",
        })
    with pytest.raises(EnvRegistryError, match="position tolerance"):
        validate_node_env_candidate({}, {
            key("DEFAULT_POSITION_TOLERANCE_M"): "0.04",
            key("MIN_POSITION_TOLERANCE_M"): "0.05",
        })
    validate_node_env_candidate({}, {
        key("DEFAULT_SPEED_MPS"): "3",
        key("MAX_SPEED_MPS"): "5",
        key("DEFAULT_TIMEOUT_SEC"): "30",
        key("MAX_TIMEOUT_SEC"): "180",
    })


@pytest.mark.parametrize('entries', [
    {key('DEFAULT_SPEED_MPS'): 6},
    {key('DEFAULT_TIMEOUT_SEC'): 181},
    {key('DEFAULT_POSITION_TOLERANCE_M'): 0.04},
])
def test_precision_profile_rejects_the_same_relationships_as_native_save(entries):
    from src.project_data.settings_preset import validate_settings_preset, empty_settings_preset
    with pytest.raises(ValueError):
        validate_settings_preset({**empty_settings_preset(), 'entries': entries})


def test_precision_damping_accepts_zero_and_vertical_ceiling_is_independent_of_total_speed():
    assert coerce_value(load_env_registry().require(key('VELOCITY_DAMPING_GAIN')), 0) == '0.0'
    # The runner takes min(requested speed, vertical ceiling); this is not an inconsistent configuration.
    validate_node_env_candidate({}, {key('DEFAULT_SPEED_MPS'): 0.8, key('MAX_SPEED_MPS'): 1.0})


def test_precision_fresh_process_validates_saved_policy_and_keeps_other_valid_preferences(tmp_path):
    import json, os, subprocess, sys
    path = tmp_path / 'local.env'
    path.write_text('MDS_PRECISION_MOVE_POSITION_GAIN=0.8\n'
                    'MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS=6\n'
                    'MDS_PRECISION_MOVE_MAX_SPEED_MPS=5\n'
                    'MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN=0\n'
                    'MDS_PRECISION_MOVE_CONTROL_RATE_HZ=1\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith('MDS_')}
    env.update(MDS_LOCAL_ENV_FILE=str(path), MDS_MODE='sitl', MDS_LOG_DIR=str(tmp_path / 'logs'))
    result = subprocess.run([sys.executable, '-c',
        'import json;from src.params import Params; print(json.dumps([Params.PRECISION_MOVE_POSITION_GAIN,'
        'Params.PRECISION_MOVE_DEFAULT_SPEED_MPS,Params.PRECISION_MOVE_MAX_SPEED_MPS,'
        'Params.PRECISION_MOVE_VELOCITY_DAMPING_GAIN,Params.PRECISION_MOVE_CONTROL_RATE_HZ]))'],
        env=env, capture_output=True, text=True, timeout=20, check=True)
    assert json.loads(result.stdout) == [0.8, 1, 5, 0, 10]
