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
