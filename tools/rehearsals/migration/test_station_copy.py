"""Exercise the full reviewed station copy through the existing project import endpoint."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
from pathlib import Path
from uuid import uuid4
import zipfile

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from tools.rehearsals.migration import station_sources
from tools.rehearsals.migration.preview import preview_station
from tools.rehearsals.migration.router import make_migration_router


API = "/api/rehearsal/migration"
BASE = "/api/v1/system/projects"
FLEET = {"hw_id": 1, "pos_id": 1, "ip": "192.0.2.1", "mavlink_port": 14551,
         "serial_port": "COM7", "baudrate": 57600}
ORIGIN = {"version": 2, "lat": 0, "lon": 2.0, "alt": 18.0, "alt_source": "manual"}


def put(root, rel, value):
    path = root / rel
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def sources(root, row=FLEET, origin=ORIGIN):
    put(root, "config_sitl.json", {"version": 1, "drones": [row]})
    put(root, "swarm_sitl.json", {"version": 1, "assignments": []})
    if origin is not None:
        put(root, "data/origin.json", origin)


@pytest.fixture
def bench(tmp_path):
    source = tmp_path / "files"
    sources(source)
    paths = ProjectPaths.resolve(code_root=source, mode="sitl", environ={"MDS_DATA_ROOT": str(tmp_path / "library")})
    app = FastAPI()
    app.include_router(make_migration_router(source, paths, lambda request, **kw: {}))
    with TestClient(app) as client:
        yield source, paths, client


def test_copy_is_exact_stable_and_only_the_existing_import_writes(bench, monkeypatch):
    source, paths, client = bench
    fields = {"student_section": "  Blue Group ", "kit": {"case": [False, 2, None]}}
    sources(source, {**FLEET, "payload_type": "camera", **fields}, {**ORIGIN, "survey_ref": "A"})
    before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
    waiting = client.get(API + "/preview").json()
    assert waiting["snapshot_digest"] is None and waiting["can_review_custom_fields"]
    assert "student_section" not in str(waiting) and "survey_ref" not in str(waiting)
    options = {"include_custom_fields": "true"}
    ready = client.get(API + "/preview", params=options).json()
    assert ready["can_review_custom_fields"] and ready["include_custom_fields"]
    assert ready["domains"][0]["reviewed_fields"] == ["kit", "student_section"]
    assert ready["domains"][2]["reviewed_fields"] == ["survey_ref"]
    assert "Blue Group" not in str(ready)
    snapshot_id = ready["snapshot_digest"]
    assert snapshot_id is not None
    query = {"snapshot_digest": snapshot_id, **options}
    archive = client.get(API + "/bundle", params=query)
    assert archive.status_code == 200 and archive.headers["content-type"] == "application/zip"
    assert archive.headers["cache-control"] == "no-store"
    assert client.get(API + "/bundle", params=query).content == archive.content
    assert client.get(API + "/bundle", params={"snapshot_digest": snapshot_id}).status_code == 409
    assert not paths.root.exists()
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        assert zipped.namelist() == ["manifest.json"]
        manifest = json.loads(zipped.read("manifest.json"))
    envelope = manifest["resources"][0]["payload"]
    assert envelope["schema_version"] == 2
    saved_fleet, = envelope["data"]["fleet"]
    assert saved_fleet["serial_port"] == "COM7" and saved_fleet["baudrate"] == 57600
    assert saved_fleet["extensions"] == {**fields, "payload_type": "camera"}
    assert envelope["data"]["origin"]["extensions"] == {"survey_ref": "A"}

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "gcs-server"))
    from api_routes.project_bundle_transfer import add_bundle_transfer_routes

    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        school = catalog.create_project("School")
        service.save_configuration(school["project_id"], [], [], None, expected_revision=None, actor="operator")
        old_data = service.snapshot(school["project_id"])
        router = APIRouter(prefix=BASE)
        add_bundle_transfer_routes(router, actor=lambda request: "operator", service=lambda **kw: service)
        target = FastAPI()
        target.include_router(router)
        headers = {"content-type": "application/zip"}
        with TestClient(target) as receiver:
            copy_id = str(uuid4())
            url = f"{BASE}/imports/{copy_id}"
            assert receiver.post(url, content=archive.content[:20], headers=headers).status_code == 422
            assert receiver.get(url).status_code == 404
            assert len(catalog.list_projects()) == 1
            with ThreadPoolExecutor(max_workers=2) as pool:
                replies = list(pool.map(lambda _: receiver.post(url, content=archive.content, headers=headers), range(2)))
            for reply in replies:
                assert reply.status_code == 201 and reply.json() == {
                    "project": {"name": "Station setup", "project_id": copy_id}, "operational_adoption": False}
            assert receiver.get(url).json() == replies[0].json()
            assert receiver.post(url, content=archive.content, headers=headers).json() == replies[0].json()
            assert service.get_resource(copy_id, "fleet-plan")["payload"] == envelope
            assert len(catalog.list_projects()) == 2 and service.snapshot(school["project_id"]) == old_data
            assert catalog._db.execute("SELECT COUNT(*) FROM configuration_assignments").fetchone()[0] == 0
            assert all(p.read_bytes() == content for p, content in before.items())

            # Even an edit with the same normalized content requires a fresh review.
            path = source / "config_sitl.json"
            path.write_bytes(path.read_bytes() + b"\n")
            assert client.get(API + "/bundle", params=query).status_code == 409
            changed = client.get(API + "/preview", params=options).json()["snapshot_digest"]
            assert changed != snapshot_id
            other = client.get(API + "/bundle", params={"snapshot_digest": changed, **options})
            assert other.status_code == 200
            assert receiver.post(url, content=other.content, headers=headers).status_code == 409
            assert len(catalog.list_projects()) == 2


def test_legacy_extensions_namespace_is_explicitly_reviewed_and_preserved(bench):
    root, _, client = bench
    sources(root, {**FLEET, "extensions": {"camera_label": "green"}, "role_hint": "lead"},
            {**ORIGIN, "extensions": {"site_details": {"keys": [1, False]}}})
    report = client.get(API + "/preview").json()
    assert report["can_review_custom_fields"] and not report["include_custom_fields"] and report["snapshot_digest"] is None
    assert "member names will become portable fields" in report["domains"][0]["detail"]
    options = {"include_custom_fields": "true"}
    reviewed = client.get(API + "/preview", params=options).json()
    assert reviewed["domains"][0]["reviewed_fields"] == ["camera_label"]
    assert reviewed["domains"][2]["reviewed_fields"] == ["site_details"]
    response = client.get(API + "/bundle", params={"snapshot_digest": reviewed["snapshot_digest"], **options})
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        payload = json.loads(archive.read("manifest.json"))["resources"][0]["payload"]
    assert payload["schema_version"] == 2
    assert payload["data"]["fleet"][0]["extensions"] == {"camera_label": "green", "role_hint": "lead"}
    assert payload["data"]["origin"]["extensions"] == {"site_details": {"keys": [1, False]}}


def test_missing_origin_and_packaged_fallback_have_distinct_review_identities(bench):
    root, paths, client = bench
    origin = root / "data/origin.json"
    source = origin.read_bytes()
    original = client.get(API + "/preview").json()["snapshot_digest"]
    origin.unlink()
    missing = client.get(API + "/preview").json()
    assert missing["domains"][2]["state"] == "missing" and missing["snapshot_digest"] != original
    base = client.get(API + "/bundle", params={"snapshot_digest": missing["snapshot_digest"]})
    assert base.status_code == 200
    with zipfile.ZipFile(io.BytesIO(base.content)) as archive:
        envelope = json.loads(archive.read("manifest.json"))["resources"][0]["payload"]
        assert envelope["data"]["origin"] is None and envelope["schema_version"] == 1
    fallback = root / "data/origin.sitl.default.json"
    fallback.write_bytes(source)
    default = client.get(API + "/preview").json()
    assert default["snapshot_digest"] not in {original, missing["snapshot_digest"]}
    assert default["domains"][2]["sources"] == ["data/origin.sitl.default.json"]
    assert client.get(API + "/bundle", params={"snapshot_digest": original}).status_code == 409
    assert not paths.root.exists()


@pytest.mark.parametrize("extra", [
    {"foo": 2, "extensions": {"foo": 2}}, {"wifi_profile": "lab"},
    {"extensions": {"wifi_profile": "private-value"}}, {"field": {"apiKey": "private-value"}}, {"field": {"ssid": "private-value"}},
    {"x": 12}, {"not-portable!": "private-value"}, {"extensions": "unclassified"},
])
def test_opt_in_preserves_files_and_refuses_ineligible_or_unreviewable_inputs(bench, extra):
    root, paths, client = bench
    sources(root, {**FLEET, **extra})
    candidate = (root / "config_sitl.json").read_bytes()
    report = client.get(API + "/preview", params={"include_custom_fields": "true"}).json()
    assert report["snapshot_digest"] is None and not report["can_review_custom_fields"]
    assert report["domains"][0]["state"] == "unsupported" and report["domains"][0]["reviewed_fields"] == []
    assert "private-value" not in str(report)
    assert client.get(API + "/bundle", params={"snapshot_digest": "0"*64, "include_custom_fields": "true"}).status_code == 409
    assert (root / "config_sitl.json").read_bytes() == candidate and not paths.root.exists()


def test_source_set_change_between_domain_reads_prevents_copy(bench, monkeypatch):
    root, _, client = bench
    choose = station_sources._choose
    def racing_choice(fd, domain, paths, include):
        if domain == "swarm":
            (root / "config_sitl.csv").write_text("hw_id,pos_id,ip,mavlink_port\n")
        return choose(fd, domain, paths, include)
    monkeypatch.setattr(station_sources, "_choose", racing_choice)
    report = client.get(API + "/preview").json()
    assert report["snapshot_digest"] is None and report["domains"][0]["state"] == "ambiguous"


def test_comparison_preserves_json_boolean_number_distinction(bench, tmp_path):
    root, _, _ = bench
    with closing(ProjectCatalog(tmp_path / "database/catalog.sqlite3")) as catalog:
        service = ProjectService(catalog, AssetStore(tmp_path / "database/assets"))
        project = catalog.create_project("Reviewed copy")["project_id"]
        service.save_resource(project, "fleet-plan", {"fleet": [{**FLEET, "extensions": {"kit": {"code": 1}}}],
                              "swarm": [], "origin": None}, schema_version=2, expected_revision=None, actor="reviewer")
        sources(root, {**FLEET, "extensions": {"kit": {"code": True}}})
        report = preview_station(root, "sitl", service, project, include_custom_fields=True)
        assert report["domains"][0]["differences"] == [{"hw_id": 1, "change": "changed", "fields": ["extensions"]}]


def test_invalid_field_selection_never_echoes_input_or_creates_storage(bench):
    _, paths, client = bench
    for endpoint in ("/preview", "/bundle"):
        for query in ("include_custom_fields=private-value", "include_custom_fields=false&include_custom_fields=true"):
            response = client.get(API + endpoint + "?" + query)
            assert response.status_code == 422 and response.headers["cache-control"] == "no-store"
            assert "private-value" not in response.text
    assert not paths.root.exists()


def test_review_preserves_every_eligible_field_beyond_the_default_inventory_display_budget(bench):
    root, _, client = bench
    fields = {f"field_{i}": i for i in range(45)}
    sources(root, {**FLEET, **fields})
    default = client.get(API + "/preview").json()
    assert len(default["domains"][0]["unsupported_fields"]) == 33
    assert default["can_review_custom_fields"] and default["snapshot_digest"] is None
    options = {"include_custom_fields": "true"}
    preview = client.get(API + "/preview", params=options).json()
    assert preview["domains"][0]["reviewed_fields"] == sorted(fields)
    archive = client.get(API + "/bundle", params={"snapshot_digest": preview["snapshot_digest"], **options})
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        envelope = json.loads(zipped.read("manifest.json"))["resources"][0]["payload"]
        assert envelope["data"]["fleet"][0]["extensions"] == fields


def test_matching_csv_and_json_preserve_exact_notes_and_text_metadata(bench):
    root, _, client = bench
    row = {**FLEET, "notes": " padded note ", "call_group": " Group 2  "}
    sources(root, row)
    import csv
    with (root / "config_sitl.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, list(row))
        writer.writeheader()
        writer.writerow(row)
    options = {"include_custom_fields": "true"}
    preview = client.get(API + "/preview", params=options).json()
    assert preview["domains"][0]["state"] == "ready"
    assert set(preview["domains"][0]["sources"]) == {"config_sitl.csv", "config_sitl.json"}
    archive = client.get(API + "/bundle", params={"snapshot_digest": preview["snapshot_digest"], **options})
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        row, = json.loads(zipped.read("manifest.json"))["resources"][0]["payload"]["data"]["fleet"]
        assert row["notes"] == " padded note " and row["extensions"]["call_group"] == " Group 2  "
