"""One registry-backed return policy for profile review and GCS startup."""

from src.settings.env_registry import EnvRegistryError, coerce_value, load_env_registry


def resolve_swarm_return_settings(overrides, registry=None, *, fallback=False, warn=None):
    registry = registry or load_env_registry()
    entries = {entry.name: entry for entry in registry.list_entries(scope="gcs", domain="swarm_return")}
    values = {}
    for key, entry in entries.items():
        try:
            values[key] = coerce_value(entry, overrides.get(key, entry.default), canonical_choices=True)
        except EnvRegistryError:
            if not fallback:
                raise
            values[key] = coerce_value(entry, entry.default, canonical_choices=True)
            if warn:
                warn(f"Invalid inherited GCS setting {key}; using the release default")
    return values
