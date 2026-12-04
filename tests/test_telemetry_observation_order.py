import pytest
from telemetry_observation_order import preserve_observation_order


@pytest.mark.parametrize('stamp', [1000, 900, None, 0])
def test_old_or_duplicate_deliveries_never_renew_or_replace_source_observation(stamp):
    previous = {'ip': '192.0.2.1', 'global_position_timestamp_ms': 1000, 'position_alt': 150, 'relative_altitude_m': 5}
    current = {'ip': previous['ip'], 'global_position_timestamp_ms': stamp, 'position_alt': 12, 'update_time': 2}
    preserve_observation_order(current, previous, 2000)
    assert current['position_alt'] == 150 and current['relative_altitude_m'] == 5
    assert current['global_position_timestamp_ms'] == 1000 and current['update_time'] == 2


def test_new_samples_and_reassigned_endpoints_keep_their_own_observation():
    for incoming in ({'ip': 'one', 'global_position_timestamp_ms': 1100}, {'ip': 'two', 'global_position_timestamp_ms': 900}):
        preserve_observation_order(incoming, {'ip': 'one', 'global_position_timestamp_ms': 1000, 'position_alt': 5}, 2000)
        assert 'position_alt' not in incoming


def test_a_bad_future_clock_cannot_poison_subsequent_valid_observations():
    current = {'ip': 'one', 'global_position_timestamp_ms': 1000, 'position_alt': 150}
    preserve_observation_order(current, {'ip': 'one', 'global_position_timestamp_ms': 60000}, 2000)
    assert current['position_alt'] == 150


def test_future_altitude_stays_historical_until_a_distinct_valid_sample(monkeypatch):
    from app_fastapi import _ensure_altitude_policy_fields
    from types import SimpleNamespace
    from fleet_telemetry_snapshot import fleet_telemetry_snapshot
    from swarm_height_advisory import build_height_advisory

    now = 1_900_000_000_000
    def observe(stamp, time, previous):
        record = dict(ip='one', position_alt=150, global_position_valid=True,
                      global_position_timestamp_ms=stamp)
        preserve_observation_order(record, previous, time)
        return _ensure_altitude_policy_fields(record, time, previous)

    first = observe(now + 100, now, {})
    later = observe(now + 100, now + 200, first)
    missing = observe(None, now + 250, later)
    for row in (first, later, missing):
        monkeypatch.setattr('fleet_telemetry_snapshot.time.time_ns', lambda: (now + 300) * 1_000_000)
        snapshot = fleet_telemetry_snapshot(SimpleNamespace(telemetry_data_all_drones={'1': row}))
        delivered = snapshot['1']['altitude_report']
        assert delivered['display_m'] == 150 and delivered['timing_status'] == 'future'
        assert delivered['stale'] and delivered['freshness_ms'] is None
        members = [dict(hw_id='1', follow='0', offset_z=0, available=True)]
        assert build_height_advisory(members, {'1': row}, now + 300)['valid_count'] == 0
    recovered = observe(now + 50, now + 300, later)
    assert recovered['altitude_report']['sources']['absolute_msl']['fresh']
    assert recovered['altitude_report']['freshness_ms'] == 250


def test_observation_order_uses_configured_endpoint_even_when_reported_ip_changes():
    previous = dict(ip='reported-one', _observation_endpoint='configured', global_position_timestamp_ms=1000, position_alt=42)
    for endpoint, expected in [('configured', 42), ('reassigned', 17)]:
        row = dict(ip='reported-two', _observation_endpoint=endpoint, global_position_timestamp_ms=1000, position_alt=17)
        preserve_observation_order(row, previous, 1100)
        assert row['position_alt'] == expected
