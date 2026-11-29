"""Synthetic station files and a real disposable project catalog."""
import json
import os

import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import MAX_PAYLOAD_BYTES
from src.project_data.service import ProjectService
from tools.rehearsals.migration.preview import MAX_DIFFERENCES, preview_station


FLEET = {"hw_id": 1, "pos_id": 1, "ip": "192.0.2.1", "mavlink_port": 14550,
         "callsign": "Example One", "color": "#AABBCC"}
ORIGIN = {"version": 2, "lat": 0, "lon": 3, "alt": 13, "alt_source": "manual",
          "timestamp": "2024-01-01T01:00:00+01:00"}
MEMBER = {"hw_id": 1, "follow": 0}


def put(root, name, value):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def contents(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def by_domain(result):
    return {item["domain"]: item for item in result["domains"]}


@pytest.fixture
def service(tmp_path):
    base = tmp_path / "library"
    base.mkdir()
    catalog = ProjectCatalog(base / "catalog.sqlite3")
    try:
        yield ProjectService(catalog, AssetStore(base / "assets"))
    finally:
        catalog.close()


def test_fresh_station_distinguishes_absence_empty_and_packaged_sitl_origin(tmp_path, monkeypatch):
    root = tmp_path / "station"
    put(root, "config_sitl.json", {"version": 1, "drones": []})
    put(root, "data/origin.sitl.default.json", ORIGIN)
    put(root, "swarm.json", [MEMBER])
    put(root, ".env", {"token": "never-access-this"})
    before = contents(root)
    monkeypatch.setenv("MDS_MODE", "real")
    preview = preview_station(root, "sitl")
    rows = by_domain(preview)
    assert preview["schema_version"] == 1
    assert preview["project_id"] is preview["saved_revision"] is None
    assert {key: (row["state"], row["count"]) for key, row in rows.items()} == {
        "fleet": ("empty", 0), "swarm": ("missing", None), "origin": ("ready", 1)}
    assert rows["origin"]["sources"] == ["data/origin.sitl.default.json"]
    assert "override is absent" in rows["origin"]["detail"]
    assert all(row["comparison"] == "no_project" for row in rows.values())
    assert by_domain(preview_station(root, "real"))["origin"]["state"] == "missing"
    assert contents(root) == before
    assert list(tmp_path.iterdir()) == [root]


def test_equivalent_csv_wrapper_ids_colors_and_epoch_compare_to_saved_head(tmp_path, service):
    root = tmp_path / "station"
    legacy = {**FLEET, "hw_id": "01", "marker_color": "#abc"}
    del legacy["color"]
    put(root, "config.json", {"version": 1, "drones": [legacy]})
    (root / "config.csv").write_text(
        "hw_id,pos_id,ip,mavlink_port,callsign,color\n1,1,192.0.2.1,14550,Example One,#AABBCC\n")
    (root / "swarm.csv").write_text("hw_id,follow,body_coord,offset_n,offset_e,offset_alt\n1,0,0,0,0,0\n")
    put(root, "data/origin.json", {**ORIGIN, "timestamp": 1704067200000})
    project = service.catalog.create_project("Example")["project_id"]
    assert by_domain(preview_station(root, "real", service, project))["fleet"]["comparison"] == "no_saved_plan"
    service.save_configuration(project, [FLEET], [MEMBER], ORIGIN, expected_revision=None, actor="operator")
    before_source = contents(root)
    before_rows = service.catalog.snapshot(project)
    before_history = service.catalog.audit(project), service.catalog.pending_events()
    result = preview_station(root, "real", service, project)
    rows = by_domain(result)
    assert result["project_id"] == project and result["saved_revision"] == 1
    assert all(row["comparison"] == "same" and row["count"] == 1 for row in rows.values())
    assert "same records" in rows["fleet"]["detail"]
    assert "millisecond" in rows["origin"]["detail"]
    assert "Legacy" in rows["swarm"]["detail"]
    assert all(not row["differences"] for row in rows.values())
    # Dismissing and reopening a preview has no receipt, new revision, audit or event.
    assert preview_station(root, "real", service, project) == result
    assert contents(root) == before_source
    assert service.catalog.snapshot(project) == before_rows
    assert (service.catalog.audit(project), service.catalog.pending_events()) == before_history


def test_differences_follow_exact_project_and_head_and_hide_arbitrary_values(tmp_path, service):
    project = service.catalog.create_project("Selected")["project_id"]
    other = service.catalog.create_project("Other")["project_id"]
    other_row = {**FLEET, "hw_id": 2, "pos_id": 2}
    service.save_configuration(other, [], [], None, expected_revision=None, actor="operator")
    service.save_configuration(project, [], [], None, expected_revision=None, actor="operator")
    service.save_configuration(project, [FLEET, other_row], [MEMBER], ORIGIN, expected_revision=1, actor="operator")
    root = tmp_path / "source"
    put(root, "config.json", [{**FLEET, "callsign": "PRIVATE-EDIT", "notes": "CREDENTIAL-VALUE"},
                              {**other_row, "hw_id": 3}])
    put(root, "swarm.json", [])
    put(root, "data/origin.json", {**ORIGIN, "alt": 44})
    result = preview_station(root, "real", service, project)
    rows = by_domain(result)
    assert result["saved_revision"] == 2
    assert all(row["comparison"] == "different" for row in rows.values())
    assert rows["fleet"]["differences"] == [
        {"hw_id": 1, "change": "changed", "fields": ["callsign", "notes"]},
        {"hw_id": 2, "change": "saved_only", "fields": []},
        {"hw_id": 3, "change": "station_only", "fields": []}]
    assert rows["origin"]["differences"] == [{"hw_id": None, "change": "changed", "fields": ["alt"]}]
    assert rows["swarm"]["differences"] == [{"hw_id": 1, "change": "saved_only", "fields": []}]
    assert not any(value in json.dumps(result) for value in ("PRIVATE-EDIT", "CREDENTIAL-VALUE", "Example One", "192.0.2.1"))
    with pytest.raises(LookupError):
        preview_station(root, "real", service, "missing")
    with pytest.raises(LookupError):
        preview_station(root, "real", project_id="missing")


def test_unknown_fields_block_domain_and_nested_private_metadata_stays_in_source(tmp_path, service):
    project = service.catalog.create_project("Preview")["project_id"]
    service.save_configuration(project, [FLEET], [], None, expected_revision=None, actor="operator")
    put(tmp_path, "config.json", [{**FLEET, "maintenance_tag": "secret-A", "private-secret-key": ["secret-B"]}])
    put(tmp_path, "swarm.json", {"version": 1, "assignments": [], "private-secret-key": True})
    put(tmp_path, "data/origin.json", {**ORIGIN, "private-secret-key": "secret-C"})
    before = (tmp_path / "config.json").read_bytes()
    result = preview_station(tmp_path, "real", service, project)
    rows = by_domain(result)
    assert all(row["state"] == "unsupported" and row["comparison"] == "unavailable" for row in rows.values())
    assert rows["fleet"]["count"] == 1
    assert rows["fleet"]["unsupported_fields"] == [
        {"field": "maintenance_tag", "occurrences": 1}, {"field": "Custom field 1", "occurrences": 1}]
    assert "secret" not in json.dumps(result)
    assert (tmp_path / "config.json").read_bytes() == before


@pytest.mark.parametrize(("raw", "state"), [
    ("", "malformed"), ("{", "malformed"), ("null", "malformed"),
    ('{"version":1,"version":1,"drones":[]}', "ambiguous"),
    ('{"version":2,"drones":[]}', "unsupported"), ('[{"ip":NaN}]', "malformed"),
])
def test_bad_input_does_not_become_an_empty_baseline(tmp_path, raw, state):
    (tmp_path / "config.json").write_text(raw)
    row = by_domain(preview_station(tmp_path, "real"))["fleet"]
    assert row["state"] == state and row["count"] is None


def test_conflicting_legacy_inputs_and_cross_domain_reference(tmp_path):
    put(tmp_path, "config.json", [{"marker_color": "#abc", **FLEET, "color": "#010203"}])
    assert by_domain(preview_station(tmp_path, "real"))["fleet"]["state"] == "ambiguous"
    put(tmp_path, "config.json", [FLEET])
    (tmp_path / "config.csv").write_text("hw_id,pos_id,ip,mavlink_port\n")
    fleet = by_domain(preview_station(tmp_path, "real"))["fleet"]
    assert fleet["state"] == "ambiguous" and fleet["sources"] == ["config.json", "config.csv"]
    (tmp_path / "config.csv").unlink()
    put(tmp_path, "swarm.json", [{"hw_id": 2}])
    row = by_domain(preview_station(tmp_path, "real"))["swarm"]
    assert row["state"] == "malformed" and "outside the station fleet" in row["detail"]


@pytest.mark.parametrize("override", [{"version": 1, "lat": 0, "lon": 0}, {"lat": 0, "lon": 0}, None, {"version": 99}])
def test_unsupported_or_broken_override_never_uses_fallback_or_rewrites(tmp_path, override):
    put(tmp_path, "data/origin.sitl.default.json", ORIGIN)
    put(tmp_path, "data/origin.json", override)
    before = contents(tmp_path)
    row = by_domain(preview_station(tmp_path, "sitl"))["origin"]
    assert row["sources"] == ["data/origin.json"] and row["state"] in {"unsupported", "malformed"}
    assert contents(tmp_path) == before


def test_bounds_and_safe_local_file_types(tmp_path):
    root = tmp_path / "station"
    root.mkdir()
    (root / "config.json").write_bytes(b" " * (MAX_PAYLOAD_BYTES + 1))
    os.mkfifo(root / "swarm.json")
    external = tmp_path / "private"
    put(external, "origin.json", ORIGIN)
    (root / "data").symlink_to(external, target_is_directory=True)
    rows = by_domain(preview_station(root, "real"))
    assert all(row["state"] == "unsupported" for row in rows.values())
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    assert all(row["state"] == "unsupported" for row in preview_station(alias, "sitl")["domains"])
    with pytest.raises(ValueError):
        preview_station(root, "auto")


def test_large_fleet_counts_all_differences_and_bounds_response(tmp_path, service):
    project = service.catalog.create_project("Empty")["project_id"]
    service.save_configuration(project, [], [], None, expected_revision=None, actor="operator")
    count = 320
    put(tmp_path, "config.json", [{**FLEET, "hw_id": i, "pos_id": i} for i in range(1, count + 1)])
    row = by_domain(preview_station(tmp_path, "real", service, project))["fleet"]
    assert row["count"] == row["difference_count"] == count
    assert len(row["differences"]) == MAX_DIFFERENCES


def test_normalized_fleet_size_and_combined_plan_size_are_attributed_correctly(tmp_path):
    def fleet_fixture(count):
        rows = [{"hw_id": i, "pos_id": i, "ip": "192.0.2.1", "mavlink_port": 14550, "notes": "n" * 1013}
                for i in range(1, count + 1)]
        raw = json.dumps(rows, separators=(",", ":")).encode()
        assert len(raw) < MAX_PAYLOAD_BYTES
        (tmp_path / "config.json").write_bytes(raw)

    fleet_fixture(960)
    put(tmp_path, "swarm.json", [MEMBER])
    rows = by_domain(preview_station(tmp_path, "real"))
    assert rows["fleet"]["state"] == "unsupported" and rows["fleet"]["count"] == 960
    assert "Normalized" in rows["fleet"]["detail"]
    assert rows["swarm"]["state"] == "ready"
    assert "could not be checked" in rows["swarm"]["detail"]

    fleet_fixture(920)
    put(tmp_path, "swarm.json", [{"hw_id": i} for i in range(1, 921)])
    rows = by_domain(preview_station(tmp_path, "real"))
    assert rows["fleet"]["state"] == rows["swarm"]["state"] == "unsupported"
    assert "combined" in rows["swarm"]["detail"]
    assert rows["origin"]["state"] == "missing"


def test_large_ids_survive_browser_json_and_unknown_inventory_is_bounded_across_both_files(tmp_path, service):
    project = service.catalog.create_project("Exact identity")["project_id"]
    service.save_configuration(project, [], [], None, expected_revision=None, actor="operator")
    large = 2 ** 53 + 1
    put(tmp_path, "config.json", [{**FLEET, "hw_id": large}])
    row = by_domain(preview_station(tmp_path, "real", service, project))["fleet"]
    assert row["differences"] == [{"hw_id": str(large), "change": "station_only", "fields": []}]

    keys = {f"private-key-{i}": "private-value" for i in range(5000)}
    put(tmp_path, "config.json", [{**FLEET, **keys}])
    (tmp_path / "config.csv").write_text("hw_id,pos_id,ip,mavlink_port,private-key-1,other-private\n"
                                        "1,1,192.0.2.1,14550,private-csv-value,private-csv-value\n")
    row = by_domain(preview_station(tmp_path, "real", service, project))["fleet"]
    fields = row["unsupported_fields"]
    assert row["state"] == "unsupported" and row["comparison"] == "unavailable"
    assert len(fields) == len({item["field"] for item in fields}) == 33
    assert fields[-1]["field"] == "4969 additional custom fields"
    assert sum(item["occurrences"] for item in fields) == 5002
    assert "private" not in json.dumps(row)
