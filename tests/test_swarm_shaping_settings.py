"""Portable tuning must match the controller's existing scalar contracts."""

import pytest
from src.settings.env_registry import EnvRegistryError, coerce_value, load_env_registry
from src.settings.swarm_policy import resolve_swarm_settings
from src.project_data.settings_preset import preset_settings


SHAPING = [
    ('LEADER_VELOCITY_FEEDFORWARD', 1.0, 0), ('MAX_YAW_RATE_DEG_S', 30.0, 20),
    ('CAPTURE_HORIZONTAL_M', 2.0, 3), ('CAPTURE_VERTICAL_M', 1.5, 2),
    ('CAPTURE_STABLE_SEC', 1.0, 2), ('TRACKING_HORIZONTAL_M', 6.0, 8),
    ('TRACKING_VERTICAL_M', 3.0, 4), ('POSITION_DEADBAND_M', 0.12, 0),
    ('VERTICAL_DEADBAND_M', 0.10, 0), ('POSITION_FILTER_TIME_CONSTANT_SEC', 0.35, 0.5),
    ('POSITION_SOFTENING_M', 4.0, 5), ('VERTICAL_SOFTENING_M', 2.0, 3),
    ('LEADER_ELECTION_COOLDOWN_SEC', 30.0, 0),
]
ZERO_VALID = {'LEADER_VELOCITY_FEEDFORWARD', 'POSITION_DEADBAND_M', 'VERTICAL_DEADBAND_M', 'LEADER_ELECTION_COOLDOWN_SEC'}


@pytest.mark.parametrize('suffix,default,proposed', SHAPING)
def test_shaping_setting_has_one_portable_binding_and_consumer_bounds(suffix, default, proposed):
    key = 'MDS_SMART_SWARM_' + suffix
    metadata = {item['name']: item for item in preset_settings()}
    assert metadata[key]['params_attribute'] == 'SMART_SWARM_' + suffix
    assert float(metadata[key]['default']) == default
    entry = load_env_registry().require(key)
    assert float(coerce_value(entry, proposed)) == proposed
    assert float(resolve_swarm_settings({})[key]) == default
    for bad in (-1, 'nan', 'inf', True, None):
        with pytest.raises(EnvRegistryError):
            resolve_swarm_settings({key: bad})
    if suffix in ZERO_VALID:
        assert float(coerce_value(entry, 0)) == 0
    else:
        with pytest.raises(EnvRegistryError):
            coerce_value(entry, 0)


@pytest.mark.parametrize('axis', ['HORIZONTAL', 'VERTICAL'])
def test_tracking_threshold_cannot_be_smaller_than_capture_threshold(axis):
    # The guard would repeatedly lose capture at a constant error between them.
    from smart_swarm_src.formation_guard import FormationGuard
    guard = FormationGuard(capture_horizontal_m=2, capture_vertical_m=2, capture_stable_sec=1,
                           tracking_horizontal_m=1 if axis == 'HORIZONTAL' else 3,
                           tracking_vertical_m=1 if axis == 'VERTICAL' else 3)
    target = (1.5, 0, 0) if axis == 'HORIZONTAL' else (0, 0, 1.5)
    statuses = [guard.evaluate(target, (0, 0, 0), now_s=now).status for now in range(4)]
    assert statuses == ['settling', 'tracking', 'settling', 'tracking']
    with pytest.raises(EnvRegistryError, match='Tracking'):
        resolve_swarm_settings({'MDS_SMART_SWARM_CAPTURE_' + axis + '_M': 4,
                                'MDS_SMART_SWARM_TRACKING_' + axis + '_M': 3})
    values = resolve_swarm_settings({'MDS_SMART_SWARM_CAPTURE_' + axis + '_M': 4,
                                     'MDS_SMART_SWARM_TRACKING_' + axis + '_M': 5})
    assert float(values['MDS_SMART_SWARM_TRACKING_' + axis + '_M']) == 5
