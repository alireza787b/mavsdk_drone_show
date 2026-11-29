"""HTTP checks for the station migration rehearsal using isolated local stores."""
from contextlib import closing
import json
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog, _SCHEMA, inspect_catalog_schema
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from api_routes import project_station_snapshot as migration
from tools.rehearsals.migration.router import make_migration_router


PREVIEW = "/api/rehearsal/migration/preview"
ADMIN = {"X-Test-Role": "admin"}


@pytest.fixture(params=["real", "sitl"])
def station(tmp_path, request):
    source = tmp_path / "station"
    source.mkdir()
    paths = ProjectPaths.resolve(code_root=source, mode=request.param,
                                 environ={"MDS_DATA_ROOT": str(tmp_path / "library")})
    return source, paths


@pytest.fixture
def client(station):
    def authorize(request, *, detail):
        role = request.headers.get("X-Test-Role")
        if role is None:
            raise HTTPException(401, "Sign in first.", headers={"WWW-Authenticate": "Bearer"})
        if role != "admin":
            raise HTTPException(403, detail)

    app = FastAPI()
    app.include_router(make_migration_router(*station, authorize=authorize))
    with TestClient(app) as http:
        yield http


def contents(root):
    return {path.relative_to(root): path.read_bytes() if path.is_file() else None
            for path in root.rglob("*")}


def domains_of(response):
    return {row["domain"]: row for row in response.json()["domains"]}


def forbidden_access(*args, **kwargs):
    pytest.fail("Preview reached the backend before checking the request")


@pytest.mark.parametrize(("headers", "status"), [({}, 401), ({"X-Test-Role": "viewer"}, 403)])
def test_requires_authorization_before_inspecting_or_validating(client, monkeypatch, headers, status):
    monkeypatch.setattr(migration, "preview_station", forbidden_access)
    monkeypatch.setattr(migration, "ProjectCatalog", forbidden_access)
    monkeypatch.setattr(migration, "identifier", forbidden_access)
    for route in (PREVIEW, "/api/rehearsal/migration/bundle"):
        response = client.get(route, params={"project_id": "../invalid", "include_custom_fields": "private-value"}, headers=headers)
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"
        if status == 401:
            assert response.headers["www-authenticate"] == "Bearer"


def test_missing_station_and_library_reads_create_nothing(client, station, monkeypatch):
    source, paths = station
    monkeypatch.setattr(migration, "ProjectCatalog", forbidden_access)
    response = client.get(PREVIEW, headers=ADMIN)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    report = response.json()
    assert report["schema_version"] == 1
    assert report["mode"] == paths.mode
    assert report["project_id"] is None and report["saved_revision"] is None
    domains = domains_of(response)
    assert set(domains) == {"fleet", "swarm", "origin"}
    assert {(row["state"], row["comparison"]) for row in domains.values()} == {("missing", "no_project")}
    assert contents(source) == {}
    assert not paths.root.exists()


@pytest.mark.parametrize("project_id", ["", "../invalid", "a" * 81])
def test_malformed_project_id_does_not_open_catalog(client, monkeypatch, project_id):
    monkeypatch.setattr(migration, "preview_station", forbidden_access)
    monkeypatch.setattr(migration, "ProjectCatalog", forbidden_access)
    response = client.get(PREVIEW, params={"project_id": project_id}, headers=ADMIN)
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["detail"] == "Invalid project identifier."


def test_selecting_project_with_no_catalog_returns_404_without_creating_files(client, station):
    source, paths = station
    response = client.get(PREVIEW, params={"project_id": "missing"}, headers=ADMIN)
    assert response.status_code == 404
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["detail"] == "Saved project not found."
    assert contents(source) == {}
    assert not paths.root.exists()


def test_older_catalog_is_rejected_without_migration(client, station):
    _, paths = station
    paths.catalog.parent.mkdir(parents=True)
    with closing(sqlite3.connect(paths.catalog)) as db:
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute("PRAGMA user_version=1")
        db.execute("INSERT INTO projects VALUES ('legacy', 'Legacy station', 'before-preview')")
        db.commit()
    before = contents(paths.root)
    response = client.get(PREVIEW, params={"project_id": "legacy"}, headers=ADMIN)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["detail"] == "Saved project could not be read."
    assert contents(paths.root) == before
    with closing(sqlite3.connect(paths.catalog)) as db:
        assert inspect_catalog_schema(db) == 1
    assert not paths.assets.exists()


def test_reads_selected_project_and_leaves_existing_station_and_store_untouched(client, station):
    source, paths = station
    suffix = "_sitl" if paths.mode == "sitl" else ""
    fleet = [{"hw_id": 1, "pos_id": 1, "ip": "192.0.2.1", "mavlink_port": 14551,
              "callsign": "Station fixture"}]
    swarm = [{"hw_id": 1, "follow": 0, "offset_x": 0, "offset_y": 0, "offset_z": 0, "frame": "ned"}]
    (source / f"config{suffix}.json").write_text(json.dumps({"version": 1, "drones": fleet}))
    (source / f"swarm{suffix}.json").write_text(json.dumps({"version": 1, "assignments": swarm}))
    other_suffix = "" if suffix else "_sitl"
    (source / f"config{other_suffix}.json").write_text("unreadable other mode fixture")
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        catalog.create_project("Selected fixture", project_id="selected")
        catalog.create_project("Empty fixture", project_id="empty")
        service = ProjectService(catalog, AssetStore(paths.assets))
        service.save_configuration("selected", fleet, swarm, None, expected_revision=None, actor="test")
        saved_fleet = [{**fleet[0], "callsign": "Saved fixture"}]
        service.save_configuration("selected", saved_fleet, swarm, None, expected_revision=1, actor="test")
    source_before = contents(source)
    store_before = contents(paths.root)

    selected = client.get(PREVIEW, params={"project_id": "selected"}, headers=ADMIN)
    assert selected.status_code == 200
    assert selected.headers["cache-control"] == "no-store"
    report = selected.json()
    assert report["mode"] == paths.mode
    assert report["project_id"] == "selected" and report["saved_revision"] == 2
    domains = domains_of(selected)
    assert domains["fleet"]["comparison"] == "different"
    assert domains["fleet"]["sources"] == [f"config{suffix}.json"]
    assert domains["fleet"]["differences"] == [{"hw_id": 1, "change": "changed", "fields": ["callsign"]}]
    assert domains["swarm"]["comparison"] == "same"
    assert domains["origin"]["comparison"] == "unavailable"
    assert all(value not in selected.text for value in ("Station fixture", "Saved fixture", "192.0.2.1"))

    empty = client.get(PREVIEW, params={"project_id": "empty"}, headers=ADMIN)
    assert empty.status_code == 200
    assert empty.json()["saved_revision"] is None
    assert {row["comparison"] for row in domains_of(empty).values()} == {"no_saved_plan"}
    unknown = client.get(PREVIEW, params={"project_id": "unknown"}, headers=ADMIN)
    assert unknown.status_code == 404
    assert unknown.headers["cache-control"] == "no-store"
    assert unknown.json()["detail"] == "Saved project not found."
    assert contents(source) == source_before
    assert contents(paths.root) == store_before


def test_preview_only_registers_get(client, monkeypatch):
    monkeypatch.setattr(migration, "preview_station", forbidden_access)
    for method in ("HEAD", "POST", "PUT", "PATCH", "DELETE"):
        response = client.request(method, PREVIEW, headers=ADMIN)
        assert response.status_code == 405
        assert response.headers["allow"] == "GET"
