"""Registry-declared node settings accepted in portable project profiles."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry


SETTINGS_PRESET_DOMAIN = "settings-preset"


def _registry():
    # Project interchange uses the shipped registry, independent of station-specific overrides.
    return load_env_registry(DEFAULT_ENV_REGISTRY_PATH)


def preset_settings():
    registry = _registry()
    return [
        {"name": entry.name, "title": entry.title, "domain": entry.domain, "value_type": entry.value_type,
         "group_label": registry.group_label(entry.domain), "default": coerce_value(entry, entry.default, canonical_choices=True),
         "allowed_values": [coerce_value(entry, choice, canonical_choices=True) for choice in entry.allowed_values],
         "exclusive_minimum": entry.exclusive_minimum, "params_attribute": entry.params_attribute}
        for entry in registry.list_entries() if entry.project_portable
    ]


class PortableSettingsProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Literal["mds-env-profile"]
    version: int = Field(ge=1, le=1)
    scope: Literal["node"]
    entries: dict[str, str]

    @field_validator("entries", mode="before", json_schema_input_type=dict[str, str | bool | int | float])
    @classmethod
    def portable_values(cls, entries):
        if not isinstance(entries, dict):
            raise ValueError("Expected portable setting entries")
        registry = _registry()
        values = {}
        for key, value in entries.items():
            entry = registry.get(key)
            if entry is None or not entry.project_portable:
                raise ValueError("Unsupported portable setting")
            if value is None:
                raise ValueError("Portable settings require an explicit scalar value")
            values[key] = coerce_value(entry, value, canonical_choices=True)
        return values


def validate_settings_preset(data):
    return PortableSettingsProfile.model_validate(data).model_dump()


def empty_settings_preset():
    return {"kind": "mds-env-profile", "version": 1, "scope": "node", "entries": {}}
