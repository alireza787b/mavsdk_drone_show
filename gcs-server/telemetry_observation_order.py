"""Keep cached observations monotonic within one configured companion endpoint."""
import math
import time
from typing import NamedTuple

from px4_preflight_relay import monotonic_ms
from smart_swarm_src.motion_state_validity import MAX_FUTURE_SKEW_SEC

_GROUPS = {
    'global_position_timestamp_ms': ('position_lat', 'position_long', 'position_alt', 'global_position_valid',
        'relative_altitude_m', 'position_source', 'position_unavailable_reason'),
    'local_position_timestamp_ms': ('local_position_north', 'local_position_east', 'local_position_down',
        'local_position_time_boot_ms', 'local_position_ok'),
    'baro_timestamp_ms': ('baro_altitude_m',),
    'gps_raw_timestamp_ms': ('gps_fix_type', 'gps_raw_valid', 'gps_raw_altitude_m', 'satellites_visible', 'hdop', 'vdop',
        'horizontal_accuracy_m', 'vertical_accuracy_m'),
}

_ALTITUDE_SOURCES = {
    'global_position_timestamp_ms': 'absolute_msl',
    'local_position_timestamp_ms': 'local_ned',
    'baro_timestamp_ms': 'baro',
}


_FLIGHT_CLOCKS = ('global_position_timestamp_ms', 'attitude_timestamp_ms',
                  'heartbeat_timestamp_ms', 'landed_state_timestamp_ms')


class _Receipt(NamedTuple):
    stamp: float
    signed_age_ms: float
    received_ms: int


def _valid_stamp(stamp):
    return type(stamp) in (float, int) and stamp > 0 and math.isfinite(stamp)


def _anchor_clocks(record, previous, now_ms):
    # This cache is private to the station. Never take anchors from aircraft data.
    clocks = dict(previous.get('_observation_clocks', {}))
    received_ms = monotonic_ms()
    for field in _FLIGHT_CLOCKS:
        stamp = record.get(field)
        if not _valid_stamp(stamp):
            continue
        prior = clocks.get(field)
        if prior and (stamp == prior.stamp or (
                stamp < prior.stamp and prior.signed_age_ms >= -1000 * MAX_FUTURE_SKEW_SEC)):
            continue
        clocks[field] = _Receipt(stamp, now_ms - stamp, received_ms)
    record['_observation_clocks'] = clocks


def observation_age_ms(record, field, *, since_ms=0):
    """Age since first receipt. Both source and receipt must follow a command fence."""
    stamp = record.get(field)
    if not _valid_stamp(stamp) or stamp < since_ms:
        return math.inf
    if '_observation_clocks' not in record:
        # Legacy snapshots have no station receipt evidence for future-skew tolerance.
        age = time.time() * 1000 - stamp
        return age if age >= 0 else math.inf
    first = record['_observation_clocks'].get(field)
    if (first is None or stamp != first.stamp or first.signed_age_ms < -1000 * MAX_FUTURE_SKEW_SEC
            or first.stamp + first.signed_age_ms < since_ms):
        return math.inf
    elapsed = monotonic_ms() - first.received_ms
    return max(0, first.signed_age_ms) + elapsed if elapsed >= 0 else math.inf


def preserve_observation_order(record, previous, now_ms):
    if any(record.get(key) != previous.get(key) for key in ('process_boot_id', 'node_uuid', 'runtime_mode')):
        previous = {}
    if previous.get('_observation_endpoint', previous.get('ip')) != record.get('_observation_endpoint', record.get('ip')):
        previous = {}
    if previous:
        _preserve_position_fields(record, previous, now_ms)
    _anchor_clocks(record, previous, now_ms)
    return record


def _preserve_position_fields(record, previous, now_ms):
    for clock, fields in _GROUPS.items():
        prior, incoming = previous.get(clock), record.get(clock)
        prior_sample = ((previous.get('altitude_report') or {}).get('sources') or {}).get(_ALTITUDE_SOURCES.get(clock)) or {}
        if prior_sample.get('timing_status') == 'future':
            if type(incoming) in (int, float) and math.isfinite(incoming) and incoming > 0 and incoming != prior:
                continue
        else:
            if type(prior) not in (int, float) or not math.isfinite(prior) or not 0 < prior <= now_ms:
                continue
            if type(incoming) in (int, float) and math.isfinite(incoming) and incoming > prior:
                continue
        for key in (clock, *fields):
            if key in previous:
                record[key] = previous[key]
            else:
                record.pop(key, None)
