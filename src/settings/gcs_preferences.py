"""Portable GCS transport preferences and their running-process snapshot.

Project settings are deliberately resolved once at GCS startup.  The
installation environment remains the inherited baseline; an explicit project
profile value wins for that station only.  Services receive a small attribute
view, so they cannot accidentally mutate the shipped ``Params`` class.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping
from types import MappingProxyType

from src.settings.env_registry import (
    DEFAULT_ENV_REGISTRY_PATH,
    EnvRegistryError,
    coerce_value,
    load_env_registry,
)
from src.settings.swarm_return_policy import resolve_swarm_return_settings


def _native(entry, value: str):
    if entry.value_type == "integer":
        return int(value)
    if entry.value_type in {"float", "duration_hours"}:
        return float(value)
    if entry.value_type == "boolean":
        return value == "true"
    return value


@dataclass(frozen=True)
class RuntimeParamsView:
    """Read-only overlay used by workers during one process lifetime."""

    _base: Any
    _values: Mapping[str, Any]

    def __getattr__(self, name: str):
        if name in self._values:
            return self._values[name]
        return getattr(self._base, name)


@dataclass(frozen=True)
class GCSSettingsSnapshot:
    """Canonical values shown by the API and the params view used by workers."""

    values: dict[str, str]
    inherited: dict[str, str]
    params: RuntimeParamsView


def resolve_gcs_settings(
    base_params: Any,
    overrides: dict[str, Any] | None,
    *,
    registry=None,
    warn: Callable[[str], None] | None = None,
) -> GCSSettingsSnapshot:
    """Resolve one immutable GCS transport snapshot.

    Invalid saved project values fail closed so the project cannot silently run
    a different transport policy. Malformed legacy installation values use
    the shipped default and emit a bounded warning.
    """

    registry = registry or load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    overrides = overrides or {}
    inherited: dict[str, str] = {}
    values: dict[str, str] = {}
    native: dict[str, Any] = {}
    return_baseline = resolve_swarm_return_settings({
        entry.name: getattr(base_params, entry.params_attribute, entry.default)
        for entry in registry.list_entries(scope="gcs", domain="swarm_return")
        if entry.params_attribute
    }, registry, fallback=True, warn=warn)
    for entry in registry.list_entries(scope="gcs"):
        if not entry.project_portable or not entry.params_attribute:
            continue
        key, attribute = entry.name, entry.params_attribute
        baseline = return_baseline.get(key, getattr(base_params, attribute, entry.default))
        try:
            inherited_value = coerce_value(entry, baseline, canonical_choices=True)
        except EnvRegistryError:
            # Installation values are operational input, not portable user
            # data.  Preserve the process by using the shipped default and
            # leave the project override path strict below.
            inherited_value = coerce_value(entry, entry.default, canonical_choices=True)
            if warn:
                warn(f"Invalid inherited GCS setting {key}; using the release default")
        inherited[key] = inherited_value
        resolved_value = coerce_value(
            entry, overrides[key] if key in overrides else inherited_value, canonical_choices=True,
        )
        values[key] = resolved_value
        native[attribute] = _native(entry, resolved_value)
    resolve_swarm_return_settings(values, registry)
    return GCSSettingsSnapshot(values=values, inherited=inherited, params=RuntimeParamsView(base_params, MappingProxyType(native)))
