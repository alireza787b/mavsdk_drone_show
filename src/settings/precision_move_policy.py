"""Precision Move scalar and relationship validation for every settings owner."""

from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, EnvRegistryError, coerce_value, load_env_registry


class PrecisionMovePolicyError(EnvRegistryError):
    """Fixed relationship errors safe to display without echoing supplied data."""


def resolve_precision_move_settings(overrides, registry=None, *, fallback=False, warn=None):
    registry = registry or load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    entries = {entry.name: entry for entry in registry.list_entries(scope='node', domain='precision_move')}
    values = {}
    for key, entry in entries.items():
        try:
            values[key] = coerce_value(entry, overrides.get(key, entry.default), canonical_choices=True)
        except EnvRegistryError:
            if not fallback:
                raise
            values[key] = coerce_value(entry, entry.default, canonical_choices=True)
            if warn:
                warn(f'Invalid setting {key}; using the release default')

    relations = (
        ('DEFAULT_SPEED_MPS', 'MAX_SPEED_MPS',
         'Precision Move default speed must not exceed its maximum speed'),
        ('MIN_POSITION_TOLERANCE_M', 'DEFAULT_POSITION_TOLERANCE_M',
         'Precision Move default position tolerance must be at least its minimum'),
        ('DEFAULT_TIMEOUT_SEC', 'MAX_TIMEOUT_SEC',
         'Precision Move default timeout must not exceed its maximum timeout'),
    )
    for low, high, message in relations:
        keys = ('MDS_PRECISION_MOVE_' + low, 'MDS_PRECISION_MOVE_' + high)
        if not all(key in values for key in keys) or float(values[keys[0]]) <= float(values[keys[1]]):
            continue
        if not fallback:
            raise PrecisionMovePolicyError(message)
        for key in keys:
            values[key] = coerce_value(entries[key], entries[key].default, canonical_choices=True)
        if warn:
            warn(message + '; using release defaults for this group')
    return values
