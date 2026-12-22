"""Smart Swarm settings shared by startup, native edits and portable profiles."""

from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, EnvRegistryError, coerce_value, load_env_registry


class SwarmPolicyError(EnvRegistryError):
    """A relationship error whose fixed message contains no supplied values."""


def resolve_swarm_settings(overrides, registry=None, *, fallback=False, warn=None):
    registry = registry or load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    entries = {entry.name: entry for entry in registry.entries.values() if entry.domain == 'smart_swarm'}
    values = {}
    for key, entry in entries.items():
        try:
            if key in overrides and overrides[key] is None:
                raise EnvRegistryError(f'{key} requires a value')
            values[key] = coerce_value(entry, overrides.get(key, entry.default), canonical_choices=True)
        except EnvRegistryError:
            if not fallback:
                raise
            values[key] = coerce_value(entry, entry.default, canonical_choices=True)
            if warn:
                warn(f'Invalid setting {key}; using the release default')

    def require_order(suffixes, valid, message):
        keys = tuple('MDS_SMART_SWARM_' + suffix for suffix in suffixes)
        if not all(key in values for key in keys) or valid(*(float(values[key]) for key in keys)):
            return
        if not fallback:
            raise SwarmPolicyError(message)
        for key in keys:
            values[key] = coerce_value(entries[key], entries[key].default, canonical_choices=True)
        if warn:
            warn(message + '; using release defaults for this group')

    require_order(('SOURCE_MAX_AGE_SEC', 'MOTION_CONFIDENCE_FULL_SEC', 'HARD_STALE_TIMEOUT_SEC'),
                  lambda source, full, hard: hard > max(source, full),
                  'Leader hard-stale age must exceed source freshness and full-confidence ages')
    require_order(('OWN_STATE_MAX_AGE_SEC', 'OWN_STATE_HARD_STALE_TIMEOUT_SEC'),
                  lambda fresh, hard: hard >= fresh,
                  'Own-state hard-stale age must be at least its freshness age')
    require_order(('LEADER_RECOVERY_STABLE_SEC', 'LEADER_RECOVERY_WAIT_SEC'),
                  lambda stable, wait: stable < wait,
                  'Stable recovery time must be shorter than the election wait')
    require_order(('HARD_STALE_TIMEOUT_SEC', 'LEADER_RECOVERY_STABLE_SEC', 'AUTO_REJOIN_MAX_AGE_SEC'),
                  lambda hard, stable, maximum: hard + stable < maximum,
                  'Auto-rejoin maximum age must exceed leader Hold age plus stable recovery time')
    require_order(('STREAM_BACKOFF_INITIAL_SEC', 'STREAM_BACKOFF_MAX_SEC'),
                  lambda initial, maximum: initial <= maximum,
                  'Initial reconnect delay must not exceed the maximum reconnect delay')
    require_order(('CAPTURE_HORIZONTAL_M', 'TRACKING_HORIZONTAL_M'),
                  lambda capture, tracking: capture <= tracking,
                  'Tracking horizontal tolerance must be at least capture horizontal tolerance')
    require_order(('CAPTURE_VERTICAL_M', 'TRACKING_VERTICAL_M'),
                  lambda capture, tracking: capture <= tracking,
                  'Tracking vertical tolerance must be at least capture vertical tolerance')
    return values
