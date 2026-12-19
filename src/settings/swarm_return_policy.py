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
    radius = "MDS_SWARM_RETURN_PAD_RADIUS_M"
    clearance = "MDS_SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M"
    if radius in values and clearance in values and 2 * float(values[radius]) >= float(values[clearance]):
        message = "Swarm Return landing tolerance must be less than half its horizontal clearance"
        if not fallback:
            raise EnvRegistryError(message)
        for key in (radius, clearance):
            values[key] = coerce_value(entries[key], entries[key].default, canonical_choices=True)
        if warn:
            warn(message + "; using release defaults for this group")
    return values
