"""Registry-declared settings accepted in portable project profiles."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry
from src.settings.swarm_policy import resolve_swarm_settings
from src.settings.precision_move_policy import resolve_precision_move_settings
from src.settings.swarm_return_policy import resolve_swarm_return_settings


SETTINGS_PRESET_DOMAIN = "settings-preset"
_PROFILE_VERSIONS = {"node": 1, "gcs": 2}


def _registry():
    # Project interchange uses the shipped registry, independent of station-specific overrides.
    return load_env_registry(DEFAULT_ENV_REGISTRY_PATH)


def preset_settings(scope="node"):
    registry = _registry()
    return [
        {"name": entry.name, "title": entry.title, "domain": entry.domain, "value_type": entry.value_type,
         "group_label": registry.group_label(entry.domain), "ui_visibility": entry.ui_visibility, "default": coerce_value(entry, entry.default, canonical_choices=True),
         "allowed_values": [coerce_value(entry, choice, canonical_choices=True) for choice in entry.allowed_values],
         "minimum": entry.minimum, "exclusive_minimum": entry.exclusive_minimum, "maximum": entry.maximum, "params_attribute": entry.params_attribute}
        for entry in registry.list_entries(scope=scope) if entry.project_portable
    ]


class PortableSettingsProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra={
        "oneOf": [{"properties": {"scope": {"const": scope}, "version": {"const": version}}}
                  for scope, version in _PROFILE_VERSIONS.items()],
    })
    kind: Literal["mds-env-profile"]
    version: int = Field(ge=1, le=2)
    scope: Literal["node", "gcs"]
    entries: dict[str, str]

    @field_validator("scope")
    @classmethod
    def versioned_scope(cls, scope, info: ValidationInfo):
        if info.data.get("version") != _PROFILE_VERSIONS[scope]:
            raise ValueError("Unsupported profile version for this scope")
        return scope

    @field_validator("entries", mode="before", json_schema_input_type=dict[str, str | bool | int | float])
    @classmethod
    def portable_values(cls, entries, info: ValidationInfo):
        if not isinstance(entries, dict):
            raise ValueError("Expected portable setting entries")
        registry = _registry()
        values = {}
        for key, value in entries.items():
            entry = registry.get(key)
            if entry is None or not entry.project_portable or entry.scope != info.data.get("scope"):
                raise ValueError("Unsupported portable setting")
            if value is None:
                raise ValueError("Portable settings require an explicit scalar value")
            values[key] = coerce_value(entry, value, canonical_choices=True)
        resolve_swarm_settings(values, registry)
        resolve_precision_move_settings(values, registry)
        if info.data.get("scope") == "gcs":
            resolve_swarm_return_settings(values, registry)
        return values


def validate_settings_preset(data):
    return PortableSettingsProfile.model_validate(data).model_dump()


def empty_settings_preset(scope="node"):
    return {"kind": "mds-env-profile", "version": _PROFILE_VERSIONS[scope], "scope": scope, "entries": {}}


def preset_resource_id(scope):
    # Catalog resource identities are either "default" or canonical UUIDs.
    return {"node": "default", "gcs": "4397c3bb-2744-55b5-b2e5-cf6d3fdd9a94"}[scope]


def current_gcs_overrides(service):
    """Read the selected project's explicit station values in one snapshot."""
    from .workspace import selection

    if service is None:
        return {}
    with service.catalog._transaction(write=False):
        _, project_id = selection(service.catalog)
        if not project_id:
            return {}
        current = service.get_resource(project_id, SETTINGS_PRESET_DOMAIN, resource_id=preset_resource_id("gcs"))
        return current["payload"]["data"]["entries"] if current else {}
