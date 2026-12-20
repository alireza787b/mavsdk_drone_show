"""Registry-declared settings accepted in portable project profiles."""

import hmac

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationInfo, field_validator, model_serializer

from .contracts import content_digest
from src.settings.defaults_history import verified_registry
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


class PortableDefault(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value_type: Literal['boolean', 'integer', 'duration_hours', 'float', 'string']
    value: Annotated[str, StringConstraints(min_length=1, max_length=80, pattern=r'^[A-Za-z0-9_.+:-]+$')]


class PortableDefaultsReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    software_version: Annotated[str, StringConstraints(min_length=1, max_length=48, pattern=r'^[0-9][A-Za-z0-9.+-]*$')]
    source_commit: Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{40}$')]
    registry_digest: Annotated[str, StringConstraints(pattern=r'^[0-9a-f]{64}$')]
    fields: Annotated[dict[Annotated[str, StringConstraints(pattern=r'^[A-Z][A-Z0-9_]{0,127}$')], PortableDefault], Field(max_length=512)]


def _historical_value(key, value, scope, reference, current):
    if (not reference or key not in reference.fields or
            (current and (current.secret or current.scope != scope or not current.deprecated))):
        raise ValueError('Unsupported portable setting')
    original = verified_registry(DEFAULT_ENV_REGISTRY_PATH.parents[2], reference.source_commit,
                                 reference.registry_digest).get(key)
    if (not original or original.secret or not original.project_portable or original.scope != scope
            or coerce_value(original, value, canonical_choices=True) != value):
        raise ValueError('Historical override lacks a verified public project setting')
    return value


class PortableSettingsProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra={
        "oneOf": [{"properties": {"scope": {"const": scope}, "version": {"const": version}}}
                  for scope, version in _PROFILE_VERSIONS.items()],
    })
    kind: Literal["mds-env-profile"]
    version: int = Field(ge=1, le=2)
    scope: Literal["node", "gcs"]
    allow_historical: ClassVar[bool] = False
    defaults_reference: PortableDefaultsReference | None = None
    entries: dict[str, str]

    @field_validator('defaults_reference')
    @classmethod
    def reference_scope(cls, reference, info):
        if reference is not None:
            registry = _registry()
            for name in reference.fields:
                current = registry.get(name)
                if current and (current.secret or current.scope != info.data.get('scope')
                                or not (current.project_portable or current.deprecated)):
                    raise ValueError('Reference contains a protected or incompatible field')
        return reference

    @model_serializer(mode='wrap')
    def preserve_original_wire(self, handler):
        result = handler(self)
        if self.defaults_reference is None:
            result.pop('defaults_reference', None)
        return result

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
        archived = {}
        reference = info.data.get('defaults_reference')
        scope = info.data.get('scope')
        for key, value in entries.items():
            entry = registry.get(key)
            if entry is None or not entry.project_portable or entry.scope != scope:
                if not cls.allow_historical:
                    raise ValueError('Unsupported portable setting')
                archived[key] = _historical_value(key, value, scope, reference, entry)
                continue
            if value is None:
                raise ValueError("Portable settings require an explicit scalar value")
            values[key] = coerce_value(entry, value, canonical_choices=True)
        resolve_swarm_settings(values, registry)
        resolve_precision_move_settings(values, registry)
        if info.data.get("scope") == "gcs":
            resolve_swarm_return_settings(values, registry)
        return {**values, **archived}


class StoredSettingsProfile(PortableSettingsProfile):
    """Only a verified public field accepted by the historical release may pass through inactive."""
    allow_historical = True


def supported_entries(profile):
    registry = _registry()
    return {key: value for key, value in profile['entries'].items()
            if (entry := registry.get(key)) and entry.project_portable and entry.scope == profile['scope']}


def active_profile_entries(profile):
    runtime = {key: profile[key] for key in ('kind', 'scope', 'version')}
    return PortableSettingsProfile.model_validate({**runtime, 'entries': supported_entries(profile)}).entries


def validate_settings_preset(data):
    return StoredSettingsProfile.model_validate(data).model_dump()


def empty_settings_preset(scope="node"):
    return {"kind": "mds-env-profile", "version": _PROFILE_VERSIONS[scope], "scope": scope, "entries": {}}


def preset_resource_id(scope):
    # Catalog resource identities are either "default" or canonical UUIDs.
    return {"node": "default", "gcs": "4397c3bb-2744-55b5-b2e5-cf6d3fdd9a94"}[scope]


def read_profile_record(catalog, project_id, scope):
    """Verify historical bytes before applying current public-field rules."""
    record = catalog.get_current(project_id, SETTINGS_PRESET_DOMAIN, resource_id=preset_resource_id(scope))
    if record is None:
        return 0, empty_settings_preset(scope)
    envelope = record['payload']
    if (record['assets'] or record['references'] or set(envelope) != {'schema_version', 'data'} or
            envelope['schema_version'] != 1 or not hmac.compare_digest(content_digest(envelope, ()), record['digest'])):
        raise ValueError('Invalid historical settings record')
    profile = envelope['data']
    if profile.get('scope') != scope or not isinstance(profile.get('entries'), dict):
        raise ValueError('Invalid historical settings profile')
    return record['revision'], profile


def inspect_stored_profile(profile):
    """Keep the stored revision intact. Withhold unclassified values from responses and runtime."""
    registry = _registry()
    known = active_profile_entries(profile)
    metadata = dict(profile)
    unverified = set()
    if metadata.get('defaults_reference'):
        ref = dict(metadata['defaults_reference'])
        fields = dict(ref.get('fields', {}))
        for name in list(fields):
            entry = registry.get(name)
            if entry and (entry.secret or entry.scope != profile['scope'] or not (entry.project_portable or entry.deprecated)):
                unverified.add(name)
                del fields[name]
        metadata['defaults_reference'] = {**ref, 'fields': fields}
    visible = PortableSettingsProfile.model_validate({**metadata, 'entries': known}).model_dump()
    reference_data = visible.get('defaults_reference')
    reference = PortableDefaultsReference.model_validate(reference_data) if reference_data else None
    for key, value in profile['entries'].items():
        if key in known:
            continue
        try:
            visible['entries'][key] = _historical_value(key, value, profile['scope'], reference, registry.get(key))
        except ValueError:
            unverified.add(key)
    return visible, sorted(unverified)


def current_gcs_overrides(service):
    """Read the selected project's explicit station values in one snapshot."""
    from .workspace import selection

    if service is None:
        return {}
    with service.catalog._transaction(write=False):
        _, project_id = selection(service.catalog)
        if not project_id:
            return {}
        _, profile = read_profile_record(service.catalog, project_id, 'gcs')
        return active_profile_entries(profile)
