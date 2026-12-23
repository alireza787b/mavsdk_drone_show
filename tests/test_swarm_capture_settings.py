"""Capture timing belongs to the portable station preset and runtime view."""

from types import SimpleNamespace

import pytest

from src.project_data.settings_preset import empty_settings_preset, validate_settings_preset
from src.settings.env_registry import EnvRegistryError, load_env_registry
from src.settings.gcs_preferences import resolve_gcs_settings


@pytest.mark.parametrize("suffix,default", [
    ("ACQUISITION_TIMEOUT_SEC", 10), ("MAX_SOURCE_AGE_SEC", 3), ("MAX_SKEW_SEC", 2),
])
def test_capture_timing_is_one_portable_advanced_station_setting(suffix, default):
    key = "MDS_SWARM_CAPTURE_" + suffix
    entry = load_env_registry().require(key)
    assert entry.scope == "gcs" and entry.project_portable and entry.ui_visibility == "advanced"
    assert entry.default == default
    preset = validate_settings_preset({**empty_settings_preset("gcs"), "entries": {key: default + 1}})
    snapshot = resolve_gcs_settings(SimpleNamespace(), preset["entries"])
    assert getattr(snapshot.params, "SWARM_CAPTURE_" + suffix) == default + 1
    assert getattr(resolve_gcs_settings(SimpleNamespace(), {}).params, "SWARM_CAPTURE_" + suffix) == default


@pytest.mark.parametrize("value", [0, -1, True, "nan", "inf"])
def test_invalid_capture_acquisition_is_rejected_by_profile_and_runtime(value):
    overrides = {"MDS_SWARM_CAPTURE_ACQUISITION_TIMEOUT_SEC": value}
    with pytest.raises(ValueError):
        validate_settings_preset({**empty_settings_preset("gcs"), "entries": overrides})
    with pytest.raises(EnvRegistryError):
        resolve_gcs_settings(SimpleNamespace(), overrides)
