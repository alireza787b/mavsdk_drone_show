"""The operator preset and the running return coordinator share one policy."""

from types import SimpleNamespace

import pytest

from src.project_data.settings_preset import empty_settings_preset, validate_settings_preset
from src.settings.env_registry import EnvRegistryError, load_env_registry
from src.settings.gcs_preferences import resolve_gcs_settings


PREFIX = "MDS_SWARM_RETURN_"


def test_return_policy_is_portable_and_running_snapshot_uses_reviewed_values():
    overrides = {PREFIX + "MAX_DURATION_SEC": 525, PREFIX + "SPEED_M_S": 0.6, PREFIX + "PAD_RADIUS_M": 0.5,
                 PREFIX + "MIN_HORIZONTAL_CLEARANCE_M": 3.5}
    preset = validate_settings_preset({**empty_settings_preset("gcs"), "entries": overrides})
    snapshot = resolve_gcs_settings(SimpleNamespace(), preset["entries"])
    assert snapshot.params.SWARM_RETURN_MAX_DURATION_SEC == 525
    assert snapshot.params.SWARM_RETURN_SPEED_M_S == 0.6
    assert snapshot.params.SWARM_RETURN_PAD_RADIUS_M == 0.5
    for key in overrides:
        entry = load_env_registry().require(key)
        assert entry.scope == "gcs" and entry.project_portable and entry.ui_visibility == "advanced"


@pytest.mark.parametrize("overrides", [
    {PREFIX + "MAX_DURATION_SEC": 0},
    {PREFIX + "MAX_DURATION_SEC": 3601},
    {PREFIX + "MAX_DURATION_SEC": 1.5},
    {PREFIX + "SPEED_M_S": 0},
    {PREFIX + "PAD_RADIUS_M": float("nan")},
    {PREFIX + "PAD_RADIUS_M": 0},
    {PREFIX + "MIN_HORIZONTAL_CLEARANCE_M": 0},
])
def test_profile_and_runtime_reject_the_same_invalid_return_policy(overrides):
    with pytest.raises(ValueError):
        validate_settings_preset({**empty_settings_preset("gcs"), "entries": overrides})
    with pytest.raises(EnvRegistryError):
        resolve_gcs_settings(SimpleNamespace(), overrides)


def test_invalid_legacy_value_falls_back_without_hiding_project_errors():
    warnings = []
    base = SimpleNamespace(SWARM_RETURN_PAD_RADIUS_M=0, SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M=3)
    snapshot = resolve_gcs_settings(base, {}, warn=warnings.append)
    assert snapshot.params.SWARM_RETURN_MAX_DURATION_SEC == 600
    assert snapshot.params.SWARM_RETURN_PAD_RADIUS_M == 0.8
    assert snapshot.params.SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M == 3
    assert len(warnings) == 1
    with pytest.raises(EnvRegistryError):
        resolve_gcs_settings(base, {PREFIX + "PAD_RADIUS_M": 0})


def test_arrival_tolerance_does_not_gate_advisory_landing_spacing():
    overrides = {PREFIX + "PAD_RADIUS_M": 2, PREFIX + "MIN_HORIZONTAL_CLEARANCE_M": 3}
    preset = validate_settings_preset({**empty_settings_preset("gcs"), "entries": overrides})
    snapshot = resolve_gcs_settings(SimpleNamespace(), preset["entries"])
    assert snapshot.params.SWARM_RETURN_PAD_RADIUS_M == 2
    assert snapshot.params.SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M == 3


def test_timing_preferences_are_independent_portable_and_keep_legacy_defaults():
    defaults = resolve_gcs_settings(SimpleNamespace(), {}).params
    assert (defaults.TAKEOFF_TIMING, defaults.LANDING_TIMING) == ("coordinated", "independent")
    assert defaults.SWARM_RETURN_RECOVERY_SEC == 20
    entries = {"MDS_TAKEOFF_TIMING": "best_effort", "MDS_LANDING_TIMING": "independent",
               "MDS_SWARM_RETURN_RECOVERY_SEC": "35"}
    preset = validate_settings_preset({**empty_settings_preset("gcs"), "entries": entries})
    params = resolve_gcs_settings(SimpleNamespace(), preset["entries"]).params
    assert params.TAKEOFF_TIMING == "best_effort"
    assert params.LANDING_TIMING == "independent"
    assert params.SWARM_RETURN_RECOVERY_SEC == 35
    for invalid in [{"MDS_LANDING_TIMING": "coordinated"}, {"MDS_SWARM_RETURN_RECOVERY_SEC": 0}]:
        with pytest.raises(ValueError):
            validate_settings_preset({**empty_settings_preset("gcs"), "entries": invalid})
