"""Pure desired-data contracts: no discovery, network, hardware or runtime I/O."""
from copy import deepcopy

import pytest

from src.project_data.resources import RESOURCE_DOMAINS, validate_configuration, validate_resource


def _aircraft(hw_id=1, pos_id=1, **changes):
    return {"hw_id": hw_id, "pos_id": pos_id, "ip": "192.0.2.1", "mavlink_port": 14551, **changes}


def _origin(**changes):
    return {"lat": 0, "lon": 0, "alt": 100, "alt_source": "manual", **changes}


def test_domain_allowlist_is_small_explicit_and_immutable():
    assert RESOURCE_DOMAINS == frozenset({
        "fleet", "swarm", "origin", "skybrush-show", "custom-show", "swarm-trajectory", "settings-preset",
        "px4-parameter-profile", "pixeagle",
    })
    assert isinstance(RESOURCE_DOMAINS, frozenset)


@pytest.mark.parametrize("domain,version", [
    ("formation", 1), ("settings", 1), ("secrets", 1), ("Fleet", 1),
    ("fleet", 0), ("fleet", 3), ("swarm", 2), ("fleet", True), ("origin", "1"), (None, 1),
])
def test_only_explicit_domains_and_versions_are_accepted(domain, version):
    with pytest.raises(ValueError):
        validate_resource(domain, [], schema_version=version)


@pytest.mark.parametrize("domain,payload", [
    ("fleet", {"version": 1, "drones": [_aircraft()]}),
    ("swarm", {"version": 1, "assignments": [{"hw_id": 1}]}),
    ("origin", []), ("fleet", None), ("swarm", [None]),
])
def test_shapes_are_canonical_and_legacy_wrappers_need_an_importer(domain, payload):
    with pytest.raises(ValueError):
        validate_resource(domain, payload)


def test_fleet_normalizes_and_sorts_without_mutating_input():
    payload = [_aircraft(10, 7, ip="NODE-10.example.", callsign="  Aircraft 10  "),
               _aircraft("002", "3", ip="2001:0db8::2", gcs_ip="gcs.example",
                         serial_port="/dev/serial/by-id/public-device", baudrate=921600)]
    before = deepcopy(payload)
    result = validate_resource("fleet", payload)
    assert payload == before
    assert [row["hw_id"] for row in result] == [2, 10]
    assert result[0]["pos_id"] == 3
    assert result[0]["ip"] == "2001:db8::2"
    assert result[0]["gcs_ip"] == "gcs.example"
    assert result[1]["ip"] == "node-10.example"
    assert result[1]["callsign"] == "Aircraft 10"
    assert result[1]["serial_port"] == ""
    assert result[1]["baudrate"] == 0
    assert validate_resource("fleet", result) == result


def test_fleet_preserves_documented_operator_notes_without_a_metadata_bag():
    notes = " Check propellers before field test. "
    result = validate_resource("fleet", [_aircraft(notes=notes)])
    assert result[0]["notes"] == notes
    assert validate_resource("fleet", result) == result
    assert validate_resource("fleet", [_aircraft(notes="n" * 1024)])[0]["notes"] == "n" * 1024


@pytest.mark.parametrize("address", ["192.0.2.50", "2001:db8::1", "node-1.example", "localhost"])
def test_fleet_accepts_address_literals_and_conservative_hostnames(address):
    assert validate_resource("fleet", [_aircraft(ip=address)])[0]["ip"] == address


@pytest.mark.parametrize("address", [
    "", "https://node.example", "node.example:7070", "user:secret@node.example",
    "999.1.1.1", "192.0.2.01", "node.example/path", "-node.example", "node_.example",
    "node..example", "node.example\n", " node.example", "node\u200b.example",
    "[2001:db8::1]", "fe80::1%eth0", "a" * 64 + ".example",
])
@pytest.mark.parametrize("field", ["ip", "gcs_ip"])
def test_addresses_never_accept_urls_ports_credentials_controls_or_bad_literals(field, address):
    with pytest.raises(ValueError):
        validate_resource("fleet", [_aircraft(**{field: address})])


@pytest.mark.parametrize("field,value", [
    ("hw_id", 0), ("hw_id", -1), ("hw_id", True), ("hw_id", 1.5),
    ("hw_id", "1.5"), ("pos_id", False), ("pos_id", 0), ("pos_id", "-1"),
    ("mavlink_port", 0), ("mavlink_port", 65536), ("mavlink_port", True),
    ("mavlink_port", "14551"), ("baudrate", -1), ("baudrate", True),
    ("callsign", "a" * 65), ("callsign", "hidden\nname"),
    ("notes", "n" * 1025), ("notes", "hidden\nnotes"),
    ("notes", "hidden\u200bnotes"), ("notes", 123),
    ("serial_port", "../ttyUSB0"), ("serial_port", "/dev/../secrets"),
    ("serial_port", "https://device.example"), ("serial_port", "/dev/tty\x00USB0"),
    ("serial_port", 1), ("ip", 123),
])
def test_fleet_fields_have_strict_types_and_ranges(field, value):
    with pytest.raises(ValueError):
        validate_resource("fleet", [_aircraft(**{field: value})])


@pytest.mark.parametrize("field", ["hw_id", "pos_id", "ip"])
def test_fleet_required_fields_are_not_invented(field):
    row = _aircraft()
    del row[field]
    with pytest.raises(ValueError):
        validate_resource("fleet", [row])


def test_legacy_fleet_port_round_trips_when_supplied_and_is_optional():
    row = _aircraft()
    with_port = validate_resource("fleet", [row])[0]
    assert with_port["mavlink_port"] == 14551
    del row["mavlink_port"]
    without_port = validate_resource("fleet", [row])[0]
    assert "mavlink_port" not in without_port


@pytest.mark.parametrize("field,value", [
    ("password", "not-a-real-password"), ("token", "public-example"),
    ("maintenance_tag", "must be reviewed"), ("marker_color", "#123456"),
    ("armed", False), ("metadata", {"arbitrary": "bag"}),
])
def test_unknown_fleet_fields_are_rejected_not_stripped(field, value):
    with pytest.raises(ValueError):
        validate_resource("fleet", [_aircraft(**{field: value})])


@pytest.mark.parametrize("other", [_aircraft("01", 2), _aircraft(2, "01")])
def test_fleet_rejects_duplicate_hardware_or_slots_after_normalization(other):
    with pytest.raises(ValueError):
        validate_resource("fleet", [_aircraft(), other])


def test_swarm_uses_existing_string_identity_frame_and_positive_up_contract():
    payload = [{"hw_id": 10, "follow": "002", "offset_z": -2, "frame": "body"},
               {"hw_id": "002", "follow": 0, "offset_x": 1.5}]
    before = deepcopy(payload)
    result = validate_resource("swarm", payload)
    assert payload == before
    assert result == [
        {"hw_id": "2", "follow": "0", "offset_x": 1.5, "offset_y": 0.0,
         "offset_z": 0.0, "frame": "ned"},
        {"hw_id": "10", "follow": "2", "offset_x": 0.0, "offset_y": 0.0,
         "offset_z": -2.0, "frame": "body"},
    ]
    assert validate_resource("swarm", result) == result


@pytest.mark.parametrize("rows", [
    [{"hw_id": 1, "secret": "public-example"}],
    [{"hw_id": 1, "frame": "geographic"}],
    [{"hw_id": True}], [{"hw_id": 0}], [{"hw_id": 1.5}],
    [{"hw_id": 1, "follow": -1}], [{"hw_id": 1, "follow": True}],
    [{"hw_id": 1, "follow": 2}], [{"hw_id": 1, "follow": 1}],
    [{"hw_id": 1, "follow": 2}, {"hw_id": 2, "follow": 1}],
    [{"hw_id": 1}, {"hw_id": "01"}],
    [{"hw_id": 1, "offset_x": "2"}], [{"hw_id": 1, "offset_z": True}],
])
def test_swarm_rejects_unknown_fields_bad_identities_frames_and_invalid_graphs(rows):
    with pytest.raises(ValueError):
        validate_resource("swarm", rows)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
@pytest.mark.parametrize("field", ["offset_x", "offset_y", "offset_z"])
def test_swarm_offsets_are_finite(field, value):
    with pytest.raises(ValueError):
        validate_resource("swarm", [{"hw_id": 1, field: value}])


def test_origin_is_explicit_absolute_msl_with_valid_reference_metadata():
    result = validate_resource("origin", _origin(
        lat=90, lon=-180, alt=-20, alt_source="drone", version=2,
        timestamp="2026-01-01T10:20:30Z", reference_hw_id="2",
        reference_pos_id=5, reference_position_timestamp_ms=1767262830000))
    assert result == {
        "lat": 90.0, "lon": -180.0, "alt": -20.0, "alt_source": "drone", "version": 2,
        "timestamp": "2026-01-01T10:20:30+00:00", "reference_hw_id": 2,
        "reference_pos_id": 5, "reference_position_timestamp_ms": 1767262830000,
    }
    assert validate_resource("origin", result) == result


@pytest.mark.parametrize("source", [
    "manual", "drone", "drone_global_position_msl", "elevation_api", "sitl_default",
])
def test_origin_accepts_only_named_sources_and_preserves_zero_coordinates(source):
    result = validate_resource("origin", _origin(alt_source=source))
    assert result == {"lat": 0.0, "lon": 0.0, "alt": 100.0, "alt_source": source, "version": 2}


def test_origin_accepts_existing_naive_iso_datetime_without_claiming_a_timezone():
    result = validate_resource("origin", _origin(timestamp="2026-01-01T10:20:30.123456"))
    assert result["timestamp"] == "2026-01-01T10:20:30.123456"


@pytest.mark.parametrize("field,value", [
    ("lat", -90.01), ("lat", 90.01), ("lon", -180.01), ("lon", 180.01),
    ("alt", "100"), ("alt", True), ("alt_source", "unknown"),
    ("version", 1), ("version", 2.0), ("version", "2"),
    ("timestamp", "not-a-date"), ("timestamp", "2026-01-01"),
    ("timestamp", "2026-02-30T10:20:30"), ("timestamp", 1767262830000),
    ("reference_hw_id", 0), ("reference_pos_id", True),
    ("reference_position_timestamp_ms", -1), ("reference_position_timestamp_ms", 1.5),
    ("reference_position_timestamp_ms", True), ("home_altitude", 100),
    ("password", "not-a-real-password"), ("datum", "local-home"),
])
def test_origin_rejects_invalid_or_undocumented_data(field, value):
    with pytest.raises(ValueError):
        validate_resource("origin", _origin(**{field: value}))


@pytest.mark.parametrize("field", ["lat", "lon", "alt", "alt_source"])
def test_origin_required_data_is_not_zeroed_or_inferred(field):
    payload = _origin()
    del payload[field]
    with pytest.raises(ValueError):
        validate_resource("origin", payload)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
@pytest.mark.parametrize("field", ["lat", "lon", "alt"])
def test_origin_rejects_nonfinite_coordinates(field, value):
    with pytest.raises(ValueError):
        validate_resource("origin", _origin(**{field: value}))


def test_configuration_allows_unswarmed_fleet_nodes_and_returns_normalized_bundle():
    fleet = [_aircraft(3, 3), _aircraft(1, 2), _aircraft(2, 1)]
    swarm = [{"hw_id": 2, "follow": 1}, {"hw_id": 1}]
    result = validate_configuration(fleet, swarm, _origin())
    assert [row["hw_id"] for row in result["fleet"]] == [1, 2, 3]
    assert [row["hw_id"] for row in result["swarm"]] == ["1", "2"]
    assert result["origin"]["alt_source"] == "manual"
    result["fleet"][0]["ip"] = "changed.example"
    assert fleet[1]["ip"] == "192.0.2.1"
    assert validate_configuration([], []) == {"fleet": [], "swarm": [], "origin": None}


def test_configuration_rejects_swarm_members_or_their_leaders_outside_fleet():
    with pytest.raises(ValueError):
        validate_configuration([_aircraft()], [{"hw_id": 2}])
    with pytest.raises(ValueError):
        validate_configuration([_aircraft(2, 2)], [{"hw_id": 1}, {"hw_id": 2, "follow": 1}])


def test_documented_operator_color_is_preserved_and_validated():
    assert validate_resource("fleet", [_aircraft(color="#A1b2C3")])[0]["color"] == "#A1b2C3"
    for value in ("red", "#12", "#12345678", "#000000;display:none"):
        with pytest.raises(ValueError):
            validate_resource("fleet", [_aircraft(color=value)])


def test_extensions_preserve_nested_values_and_leave_v1_and_core_validation_intact():
    from src.project_data.resources import configuration_schema_version, validate_extension_fields

    fields = {"school_asset": "Team A", "inspection": {"Due date": None, "checks": [True, 2, 3.75]},
              "marker": "#aabbcc"}
    fleet = [_aircraft(serial_port="COM3", baudrate=115200, extensions=fields)]
    origin = _origin(extensions={"survey_notes": ["Measured", {"uncertainty_m": 0.012}]})
    before = deepcopy(fleet)
    assert configuration_schema_version(fleet, origin) == 2
    assert configuration_schema_version([_aircraft()], None) == 1
    assert configuration_schema_version([_aircraft()], None, current=2) == 2
    result = validate_configuration(fleet, [], origin, schema_version=2)
    assert result["fleet"][0]["extensions"] == fields
    assert result["origin"]["extensions"] == origin["extensions"]
    result["fleet"][0]["extensions"]["inspection"]["checks"].append(3)
    assert fleet == before
    assert validate_extension_fields("fleet", {"count": 4.0}) == {"count": 4}
    assert type(validate_extension_fields("fleet", {"count": 4.0})["count"]) is int
    with pytest.raises(ValueError):
        validate_configuration(fleet, [], origin)
    with pytest.raises(ValueError):
        validate_resource("fleet", [_aircraft(extensions=fields, arbitrary=True)], schema_version=2)
    with pytest.raises(ValueError):
        validate_resource("origin", _origin(alt_source="unknown", extensions={}), schema_version=2)


@pytest.mark.parametrize("fields", [
    None, [], {"hw_id": 3}, {"marker_color": "#aabbcc"}, {"revision": 3}, {"extensions": {}},
    {"custom_fields": []}, {"Invalid field": True}, {"constructor": 7}, {"nested": [{"__proto__": "x"}]},
    {"api_key": "private"}, {"notes_for_team": {"PrivateKey": "private"}},
    {"tags": [{"APIKey": "private"}]}, {"wifi_psk": "private"}, {"token_file": "private"},
    {"inventory": {"nested": 2**53}}, {"temperature": float("nan")},
])
def test_v2_extension_failures_preserve_native_fields_and_secret_boundaries(fields):
    with pytest.raises(ValueError):
        validate_resource("fleet", [_aircraft(extensions=fields)], schema_version=2)
    with pytest.raises(ValueError):
        validate_resource("origin", _origin(extensions={"alt": 3}), schema_version=2)


def test_preset_adds_declared_numeric_fields_without_key_specific_parsing(tmp_path, monkeypatch):
    import json
    from dataclasses import asdict
    from src.project_data import settings_preset
    from src.settings.env_registry import load_env_registry

    template = asdict(load_env_registry().require("MDS_LOG_LEVEL"))
    fields = [
        {**template, "name": "COUNT", "domain": "demo_count", "value_type": "integer", "default": 0,
         "exclusive_minimum": -1, "allowed_values": []},
        {**template, "name": "RATIO", "domain": "system", "value_type": "float", "default": 0.5,
         "exclusive_minimum": 0, "allowed_values": []},
        {**template, "name": "HOURS", "domain": "runtime", "value_type": "duration_hours",
         "default": 1, "minimum": 1, "allowed_values": []},
    ]
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"version": 1, "groups": {"demo_count": "Demo group", "system": "System", "runtime": "Another group"},
                                "entries": fields}))
    monkeypatch.setattr(settings_preset, "DEFAULT_ENV_REGISTRY_PATH", path)
    metadata = {row["name"]: row for row in settings_preset.preset_settings()}
    assert metadata["COUNT"]["exclusive_minimum"] == -1 and metadata["COUNT"]["default"] == "0"
    assert metadata["COUNT"]["group_label"] == "Demo group" and metadata["HOURS"]["group_label"] == "Another group"
    assert metadata["HOURS"]["minimum"] == 1
    assert metadata["HOURS"]["value_type"] == "duration_hours" and metadata["RATIO"]["domain"] == "system"

    def validated(entries):
        return validate_resource("settings-preset", {**settings_preset.empty_settings_preset(), "entries": entries})

    assert validated({"COUNT": 0, "RATIO": 1.5, "HOURS": "01"})["entries"] == {
        "COUNT": "0", "RATIO": "1.5", "HOURS": "1",
    }
    for bad in ({"COUNT": -1}, {"COUNT": True}, {"HOURS": 0}, {"HOURS": 0.5}, {"RATIO": "inf"}, {"RATIO": 0}, {"RATIO": None}):
        with pytest.raises(ValueError):
            validated(bad)
