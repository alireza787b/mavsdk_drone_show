from tools.summarize_observation_capture import summarize


def test_reports_gaps_duplicates_resets_and_missing_counters_without_claiming_latency():
    rows = [{'aircraft_id': 'synthetic-1', 'stream': 'fused-altitude', 'source_ms': t,
        'gcs_received_ms': 100 + i * 1000, 'clock_basis': 'test-local',
        'ap_counters': {'retries': r}, 'downloads': ['synthetic-log']} for i, (t, r) in enumerate([(0, 10), (200, 15), (200, 2), (100, 4), (3200, 5)])]
    result, = summarize(rows)
    assert result['clocks']['source_ms'] == {'count': 5, 'typical_interval_ms': 1650.0,
        'longest_gap_ms': 3100, 'duplicates': 1, 'out_of_order': 1}
    assert result['ap_counters']['retries']['resets'] == 1
    assert result['ap_counters']['retries']['delta'] == 8
    assert result['ap_counters']['tx_bytes']['delta'] is None
    assert result['one_way_delay'].startswith('unknown')
