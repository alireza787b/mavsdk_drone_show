"""Keep cached observations monotonic within one configured companion endpoint."""
import math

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


def preserve_observation_order(record, previous, now_ms):
    if previous.get('_observation_endpoint', previous.get('ip')) != record.get('_observation_endpoint', record.get('ip')):
        return record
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
    return record
