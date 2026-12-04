from src.telemetry_display import build_altitude_report, build_gps_report


def test_altitude_report_prefers_relative_home_altitude():
    report = build_altitude_report(
        position={"alt": 488.5},
        local_position_ned={"time_boot_ms": 1200, "timestamp_ms": 1732270245123, "z": -5.0},
        home_position_set=True,
        gps_fix_type=3,
        global_position_timestamp_ms=1732270245123,
        relative_altitude_m=12.3,
        now_ms=1732270245200,
    )

    assert report["available"] is True
    assert report["display_m"] == 12.3
    assert report["source"] == "relative_home"
    assert report["frame"] == "relative_home"
    assert report["msl_m"] == 488.5
    assert report["local_up_m"] == 5.0
    assert report["sources"]["relative_home"]["fresh"] is True
    assert report["stale"] is False


def test_altitude_report_uses_local_ned_without_global_position():
    report = build_altitude_report(
        position={"alt": 0.0},
        local_position_ned={"time_boot_ms": 1200, "timestamp_ms": 1732270245123, "z": -2.5},
        gps_fix_type=0,
        global_position_timestamp_ms=0,
        relative_altitude_m=None,
        now_ms=1732270245200,
    )

    assert report["available"] is True
    assert report["display_m"] == 2.5
    assert report["source"] == "local_ned"
    assert report["requires_global_position"] is False
    assert report["sources"]["local_ned"]["fresh"] is True


def test_altitude_report_does_not_label_raw_relative_altitude_without_px4_home():
    report = build_altitude_report(
        position={"alt": 62.5},
        local_position_ned={"time_boot_ms": 1200, "timestamp_ms": 1732270245123, "z": -1.25},
        home_position_set=False,
        gps_fix_type=3,
        global_position_timestamp_ms=1732270245123,
        relative_altitude_m=62.5,
        now_ms=1732270245200,
    )

    assert report["home_position_set"] is False
    assert report["sources"]["relative_home"]["valid"] is False
    assert report["sources"]["relative_home"]["value_m"] is None
    assert report["relative_home_m"] is None
    assert report["source"] == "local_ned"
    assert report["display_m"] == 1.25


def test_altitude_report_labels_msl_when_px4_home_and_local_position_are_unavailable():
    report = build_altitude_report(
        position={"alt": 62.5},
        local_position_ned={},
        home_position_set=False,
        gps_fix_type=3,
        global_position_timestamp_ms=1732270245123,
        relative_altitude_m=62.5,
        now_ms=1732270245200,
    )

    assert report["relative_home_m"] is None
    assert report["source"] == "absolute_msl"
    assert report["label"] == "MSL"
    assert report["display_m"] == 62.5


def test_altitude_report_uses_baro_before_absolute_msl_when_no_relative_or_local():
    report = build_altitude_report(
        position={"alt": 488.5},
        local_position_ned={"time_boot_ms": 0, "z": 0.0},
        gps_fix_type=0,
        global_position_timestamp_ms=1732270245123,
        relative_altitude_m=None,
        baro_altitude_m=4.2,
        baro_timestamp_ms=1732270245180,
        now_ms=1732270245200,
    )

    assert report["display_m"] == 4.2
    assert report["source"] == "baro"
    assert report["baro_m"] == 4.2


def test_altitude_report_keeps_stale_last_known_value_with_stale_flag():
    report = build_altitude_report(
        position={"alt": 488.5},
        local_position_ned={},
        home_position_set=True,
        gps_fix_type=3,
        global_position_timestamp_ms=1732270240000,
        relative_altitude_m=12.3,
        now_ms=1732270245000,
    )

    assert report["available"] is True
    assert report["source"] == "relative_home"
    assert report["display_m"] == 12.3
    assert report["stale"] is True


def test_gps_report_hides_mavlink_sentinel_values():
    report = build_gps_report(
        fix_type=0,
        satellites_visible=255,
        hdop=655.35,
        vdop=655.35,
    )

    assert report["available"] is False
    assert report["satellites_visible"] is None
    assert report["hdop"] is None
    assert report["vdop"] is None
    assert report["fix_label"] == "No GPS"


def test_shared_altitude_observation_fixture():
    import json
    from pathlib import Path
    from swarm_height_advisory import build_height_advisory

    now = 1700000000000
    rows = json.loads((Path(__file__).parent / 'fixtures/altitude-observations.json').read_text())
    for row in rows:
        stamp = now + row['timestamp_offset_ms']
        report = build_altitude_report(position={'alt': row['value']}, local_position_ned={},
            home_position_set=True, global_position_timestamp_ms=stamp,
            relative_altitude_m=row['value'], now_ms=now)
        sample = report['sources']['absolute_msl']
        assert sample['value_m'] == row['expected'], row['name']
        assert sample['fresh'] is row['fresh'], row['name']
        advice = build_height_advisory([{'hw_id': '1', 'follow': '0', 'offset_z': 0, 'available': True}],
            {'1': {'position_alt': row['expected'], 'global_position_valid': True, 'global_position_timestamp_ms': stamp}}, now)
        assert advice['valid_count'] == int(row['fresh']), row['name']
    assert sample['age_ms'] is None and sample['timing_status'] == 'future'


def test_stale_relative_reference_never_switches_to_fresh_pressure():
    report = build_altitude_report(position={'alt': 150}, local_position_ned={},
        home_position_set=True, relative_altitude_m=4, global_position_timestamp_ms=1000,
        baro_altitude_m=151, baro_timestamp_ms=10000, now_ms=10000)
    assert report['source'] == 'relative_home' and report['display_m'] == 4 and report['stale']


def test_unknown_sample_clock_retains_observation_without_claiming_freshness():
    report = build_altitude_report(position={'alt': 0}, global_position_valid=True,
        local_position_ned={}, now_ms=10000)
    assert report['msl_m'] == 0
    assert report['sources']['absolute_msl']['timing_status'] == 'unknown'
    assert report['stale']


def test_invalid_or_unverified_home_altitude_is_not_promoted_to_a_known_reference():
    report = build_altitude_report(position={'alt': 150}, local_position_ned={},
        home_position_set=True, home_altitude_valid=False, relative_altitude_m=150,
        global_position_timestamp_ms=1000, now_ms=1100)
    assert report['relative_home_m'] is None
    assert report['source'] == 'absolute_msl'
    unknown = build_altitude_report(position={'alt': 150}, local_position_ned={},
        home_position_set=True, relative_altitude_m=150, global_position_timestamp_ms=1000, now_ms=1100)
    assert unknown['sources']['relative_home']['reference_status'] == 'unknown'


def test_repeated_delivery_ages_the_source_and_leaves_the_cached_sample_immutable():
    from src.telemetry_display import refresh_altitude_report
    report = build_altitude_report(position={'alt': 150}, local_position_ned={},
        global_position_timestamp_ms=1700000000000, now_ms=1700000000000)
    delivered = refresh_altitude_report(report, 1700000005000)
    assert delivered['freshness_ms'] == 5000 and delivered['stale']
    assert report['freshness_ms'] == 0 and not report['stale']
