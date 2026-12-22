"""Shared authoring/startup contracts for Smart Swarm operator policy."""

import pytest
from src.settings.env_registry import EnvRegistryError
from src.settings.swarm_policy import resolve_swarm_settings
from src.project_data.settings_preset import empty_settings_preset, validate_settings_preset


def test_policy_defaults_preserve_field_configuration():
    values = resolve_swarm_settings({})
    expected = {
        'SOURCE_MAX_AGE_SEC': 1.5, 'OWN_STATE_MAX_AGE_SEC': 0.75,
        'MOTION_CONFIDENCE_FULL_SEC': 2.5, 'HARD_STALE_TIMEOUT_SEC': 5,
        'OWN_STATE_HARD_STALE_TIMEOUT_SEC': 2.5, 'STREAM_PREDICT_GRACE_SEC': 2.5,
        'CONTROL_RATE_HZ': 15, 'STATE_STREAM_RATE_HZ': 15, 'HTTP_FALLBACK_RATE_HZ': 3,
        'LEADER_RECOVERY_WAIT_SEC': 10, 'LEADER_RECOVERY_STABLE_SEC': 1,
    }
    for suffix, value in expected.items():
        assert float(values['MDS_SMART_SWARM_' + suffix]) == value
    assert values['MDS_SMART_SWARM_LEADER_LOSS_STRATEGY'] == 'hold_recover'


@pytest.mark.parametrize('entries', [
    {'MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC': 2.5},
    {'MDS_SMART_SWARM_SOURCE_MAX_AGE_SEC': 6},
    {'MDS_SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC': 6},
    {'MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC': 10},
    {'MDS_SMART_SWARM_STREAM_BACKOFF_INITIAL_SEC': 3},
    {'MDS_SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC': 0.5},
    {'MDS_SMART_SWARM_STATE_STREAM_RATE_HZ': 0},
    {'MDS_SMART_SWARM_USE_REALTIME_STREAM': None},
])
def test_invalid_policy_is_rejected_by_both_authoring_boundaries(entries):
    with pytest.raises(EnvRegistryError):
        resolve_swarm_settings(entries)
    with pytest.raises(ValueError):
        validate_settings_preset({**empty_settings_preset(), 'entries': entries})


def test_coupled_policy_can_be_transferred_together_without_losing_inheritance():
    entries = {'MDS_SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC': 6,
               'MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC': 8,
               'MDS_SMART_SWARM_USE_REALTIME_STREAM': False}
    profile = validate_settings_preset({**empty_settings_preset(), 'entries': entries})
    assert set(profile['entries']) == set(entries)
    assert profile['entries']['MDS_SMART_SWARM_USE_REALTIME_STREAM'] == 'false'
    assert resolve_swarm_settings(profile['entries'])['MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC'] == '8.0'


def test_startup_fallback_repairs_only_the_invalid_policy_group():
    warnings = []
    resolved = resolve_swarm_settings({
        'MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC': '0.5',
        'MDS_SMART_SWARM_POSITION_GAIN': '0.8',
        'MDS_SMART_SWARM_CONTROL_RATE_HZ': 'nan',
    }, fallback=True, warn=warnings.append)
    assert float(resolved['MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC']) == 5
    assert float(resolved['MDS_SMART_SWARM_POSITION_GAIN']) == 0.8
    assert float(resolved['MDS_SMART_SWARM_CONTROL_RATE_HZ']) == 15
    assert len(warnings) == 2


def test_policy_respects_registries_without_this_group(tmp_path):
    import json
    from src.settings.env_registry import load_env_registry
    row = load_env_registry().require('MDS_LOG_LEVEL').to_public_dict()
    path = tmp_path / 'old.json'
    path.write_text(json.dumps({'version': 1, 'entries': [row]}))
    assert resolve_swarm_settings({}, load_env_registry(path)) == {}


def test_auto_rejoin_cutoff_is_portable_and_separate_from_election_wait():
    values = resolve_swarm_settings({})
    assert float(values['MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC']) == 15
    values = resolve_swarm_settings({'MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC': 30})
    assert float(values['MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC']) == 10
    profile = validate_settings_preset({**empty_settings_preset(), 'entries': {
        'MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC': 30}})
    assert float(profile['entries']['MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC']) == 30
    with pytest.raises(EnvRegistryError):
        resolve_swarm_settings({'MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC': 6})
