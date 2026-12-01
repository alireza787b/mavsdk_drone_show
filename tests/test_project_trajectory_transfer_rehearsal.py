"""Rehearse a saved trajectory backup across two isolated project stations."""

from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi import FastAPI

from api_routes.projects import create_project_router
from api_routes.swarm_trajectory import create_swarm_trajectory_router
from project_context import ProjectServiceProvider
from src.project_data.contracts import MAX_PAYLOAD_BYTES, canonical_bytes
from src.project_data.paths import ProjectPaths
from src.project_data.swarm_trajectory_resources import save_swarm_trajectory
from src.smart_swarm_contract import topology_revision
from tests.conftest import SyncASGITestClient
from tests.test_gcs_project_routes import _ADMIN
from tools.mds_station_data import initialize_station


_PROJECTS = "/api/v1/system/projects"
_CURRENT = f"{_PROJECTS}/current"
_TRAJECTORY = "/api/v1/swarm-trajectories/project"
_ZIP = {"Content-Type": "application/zip"}


@contextmanager
def _station(paths, *, role="admin"):
    provider = ProjectServiceProvider(
        code_root=Path(__file__).resolve().parents[1], mode=paths.mode,
        environ={"MDS_DATA_ROOT": str(paths.root)},
    )
    deps = SimpleNamespace(get_project_service=provider.get, project_mode=paths.mode)
    app = FastAPI()

    @app.middleware("http")
    async def fixture_auth(request, call_next):
        request.state.mds_auth_context = {**_ADMIN, "role": role}
        return await call_next(request)

    app.include_router(create_project_router(deps))
    app.include_router(create_swarm_trajectory_router(deps))
    try:
        yield SyncASGITestClient(app), provider.get()
    finally:
        provider.close()


def _status(response, expected=200):
    assert response.status_code == expected, response.text
    return response


def _select(client, project_id, workspace_etag, candidate_etag):
    return _status(client.put(
        _CURRENT, headers={"If-Match": workspace_etag},
        json={"project_id": project_id, "candidate_etag": candidate_etag},
    ))


def _seed_artifacts(service, project_id, generation):
    # Synthetic package content enters at the verified object-store boundary.
    # This isolates transfer from running the trajectory package generator.
    shared = b"t,lat,lon,alt\n0,35,51,100\n"
    artifacts = {
        "original.csv": b"lat,lon,alt,t\r\n35,51,100,0\r\n",
        "drone-1.csv": shared,
        "drone-2.csv": shared,
        "preview.jpg": b"synthetic preview bytes\x00\xff",
        "session.json": b'{"revision":7}\n',
    }
    refs = {}
    objects = {}
    for name, content in artifacts.items():
        stored = service.assets.put(content)
        checksum = sha256(content).hexdigest()
        assert stored.sha256 == checksum
        refs[name] = {"name": name, "sha256": checksum, "size_bytes": len(content)}
        objects[checksum] = content

    assignments = [
        {"hw_id": "1", "follow": "0", "offset_x": 0.0, "offset_y": 0.0, "offset_z": 0.0, "frame": "ned"},
        {"hw_id": "2", "follow": "1", "offset_x": -8.0, "offset_y": 3.0, "offset_z": 2.0, "frame": "body"},
    ]
    trajectory = {
        "name": "Seeded route",
        "route": {"format": "planner-v1", "waypoints": [
            {"latitude": 35.0, "longitude": 51.0, "altitude": 100.0,
             "timeFromStart": 0.0, "name": "Entry", "futureField": {"keep": True}},
            {"latitude": 35.0001, "longitude": 51.0002, "altitude": 105.0,
             "timeFromStart": 4.5, "name": "Exit"},
        ]},
        "layout": {"revision": topology_revision(assignments), "assignments": assignments},
        "source": refs["original.csv"],
        "outputs": {
            "processed": [refs["drone-1.csv"], refs["drone-2.csv"]],
            "plots": [refs["preview.jpg"]],
            "session": refs["session.json"],
        },
        "summary": {"waypoint_count": 2, "duration": 4.5},
    }
    saved = save_swarm_trajectory(
        service, project_id, trajectory, expected_revision=None,
        expected_workspace_generation=generation, actor=_ADMIN["username"],
        asset_digests=tuple(objects),
    )
    assert saved["revision"] == 1
    assert len(artifacts) == 5 and len(objects) == 4
    return trajectory, objects


def _corrupt_object(backup, checksum):
    """Keep the original manifest and ZIP CRCs valid while changing object bytes."""
    output = BytesIO()
    with ZipFile(BytesIO(backup)) as original, ZipFile(output, "w") as corrupted:
        for entry in original.infolist():
            content = original.read(entry)
            if entry.filename == f"objects/{checksum}":
                content = bytes([content[0] ^ 1]) + content[1:]
            corrupted.writestr(entry, content)
    return output.getvalue()


def _assert_objects(service, objects):
    for checksum, expected in objects.items():
        with service.assets.open(checksum) as stream:
            assert stream.read() == expected


def test_project_trajectory_backup_reopens_on_second_station(tmp_path):
    source = ProjectPaths(tmp_path / "source", "sitl")
    target = ProjectPaths(tmp_path / "destination", "real")
    source_id = initialize_station(source)["project_id"]
    previous_id = initialize_station(target)["project_id"]
    station_before = target.active_station.read_bytes()

    with _station(source) as (client, service):
        initial = _status(client.get(_TRAJECTORY)).json()
        assert initial["project_id"] == source_id and initial["trajectory"] is None
        generation = initial["workspace_generation"]
        seeded, objects = _seed_artifacts(service, source_id, generation)
        assert _status(client.get(_TRAJECTORY)).json()["trajectory"] == seeded
        renamed = seeded | {"name": "Transfer rehearsal"}
        saved = _status(client.put(_TRAJECTORY, json={
            "project_id": source_id, "workspace_generation": generation,
            "expected_revision": 1, "trajectory": renamed,
        })).json()
        assert saved["trajectory_revision"] == 2 and saved["trajectory"] == renamed
        assert saved["operational_adoption"] is False
        assert _status(client.get(_TRAJECTORY)).json() == saved
        named_id = str(uuid4())
        named = {**seeded, "name": "Second route", "source": None,
                 "outputs": {"processed": [], "plots": [], "session": None}, "summary": {"waypoint_count": 2}}
        create = {"resource_id": named_id, "project_id": source_id, "workspace_generation": generation,
                  "expected_revision": 0, "trajectory": named}
        named_saved = _status(client.put(_TRAJECTORY, json=create)).json()
        assert named_saved["trajectory_revision"] == 1 and named_saved["resource_id"] == named_id
        _status(client.put(_TRAJECTORY, json=create), 409)
        duplicate = _status(client.put(_TRAJECTORY, json=create | {"resource_id": str(uuid4())}), 409)
        assert "already has this name" in duplicate.json()["detail"]
        listing = _status(client.get(f"{_TRAJECTORY}/routes"))
        assert listing.headers["cache-control"] == "no-store"
        assert listing.json() == {
            "project_id": source_id, "workspace_generation": generation,
            "routes": [
                {"resource_id": named_id, "name": named["name"], "revision": 1, "waypoint_count": 2},
                {"resource_id": "default", "name": renamed["name"], "revision": 2, "waypoint_count": 2},
            ],
        }
        backup = _status(client.get(f"{_PROJECTS}/{source_id}/bundle")).content

    with ZipFile(BytesIO(backup)) as archive:
        for checksum, expected in objects.items():
            entry = f"objects/{checksum}"
            assert archive.namelist().count(entry) == 1
            assert archive.read(entry) == expected

    with _station(target) as (client, service):
        previous = _status(client.get(_CURRENT))
        assert previous.json()["project"]["project_id"] == previous_id
        previous_config_url = f"{_PROJECTS}/{previous_id}/configuration"
        previous_config = _status(client.get(previous_config_url)).json()
        prior_trajectory = _status(client.get(_TRAJECTORY)).json()
        assert prior_trajectory["trajectory"] is None
        preview = _status(client.post(
            f"{_PROJECTS}/import-preview", headers=_ZIP, content=backup,
        )).json()
        assert _status(client.get(_CURRENT)).json() == previous.json()
        assert len(service.catalog.list_projects()) == 1
        assert preview["aircraft_count"] == 5
        assert preview["standard_show"]["slot_count"] == 5
        assert preview["custom_show"]["path_count"] == 1
        assert preview["swarm_trajectory_count"] == 2
        assert preview["swarm_trajectory"] == {"name": renamed["name"], "waypoint_count": 2}
        import_headers = _ZIP | {"If-Match": f'"bundle:{preview["source_snapshot_digest"]}"'}
        staged = _status(client.post(
            f"{_PROJECTS}/imports/{uuid4()}", headers=import_headers, content=backup,
        ), 201).json()
        imported_id = staged["project"]["project_id"]
        assert imported_id not in {source_id, previous_id}
        assert staged["operational_adoption"] is False
        assert _status(client.get(_CURRENT)).json() == previous.json()
        selected = _select(client, imported_id, previous.headers["etag"], preview["candidate_etag"])
        assert selected.json()["previous"]["project_id"] == previous_id
        assert selected.json()["generation"] == previous.json()["generation"] + 1

    with _station(target) as (client, service):
        reopened = _status(client.get(_TRAJECTORY)).json()
        assert reopened["project_id"] == imported_id
        assert reopened["workspace_generation"] == selected.json()["generation"]
        assert reopened["operational_adoption"] is False
        assert canonical_bytes(reopened["trajectory"]) == canonical_bytes(renamed)
        assert _status(client.get(f"{_TRAJECTORY}/routes")).json()["routes"] == listing.json()["routes"]
        selected_route = _status(client.get(_TRAJECTORY, params={"resource_id": named_id})).json()
        assert selected_route == named_saved | {"project_id": imported_id,
                                                "workspace_generation": selected.json()["generation"]}
        _status(client.put(_TRAJECTORY, json=create | {"expected_revision": 1}), 409)
        _assert_objects(service, objects)
        exported_again = _status(client.get(f"{_PROJECTS}/{imported_id}/bundle")).content
        reopened_preview = _status(client.post(
            f"{_PROJECTS}/import-preview", headers=_ZIP, content=exported_again,
        )).json()
        assert reopened_preview["portable_content_digest"] == preview["portable_content_digest"]

        # The imported project must survive an object-level corruption attempt.
        corrupted = _corrupt_object(backup, renamed["source"]["sha256"])
        bad_import_url = f"{_PROJECTS}/imports/{uuid4()}"
        catalog_before = service.catalog.list_projects()
        object_paths_before = sorted(target.assets.rglob("*"))
        _status(client.post(f"{_PROJECTS}/import-preview", headers=_ZIP, content=corrupted), 422)
        _status(client.post(bad_import_url, headers=import_headers, content=corrupted), 422)
        _status(client.get(bad_import_url, headers=import_headers), 404)
        assert service.catalog.list_projects() == catalog_before
        assert sorted(target.assets.rglob("*")) == object_paths_before
        assert _status(client.get(_CURRENT)).json() == selected.json()
        assert _status(client.get(_TRAJECTORY)).json() == reopened
        _assert_objects(service, objects)

        restored = _select(client, previous_id, selected.headers["etag"], selected.json()["previous"]["etag"])
        assert restored.json()["previous"]["project_id"] == imported_id
        assert _status(client.get(_TRAJECTORY)).json() == (
            prior_trajectory | {"workspace_generation": restored.json()["generation"]}
        )
        assert _status(client.get(f"{_TRAJECTORY}/routes")).json()["routes"] == []
        assert _status(client.get(_TRAJECTORY, params={"resource_id": named_id})).json()["trajectory"] is None
        _status(client.put(_TRAJECTORY, json={
            **create, "project_id": imported_id, "expected_revision": 1,
            "workspace_generation": selected.json()["generation"],
        }), 409)
        assert _status(client.get(previous_config_url)).json() == previous_config
        assert target.active_station.read_bytes() == station_before


@pytest.mark.parametrize("changed", ["route", "layout"])
def test_edit_invalidates_generated_files_and_preserves_original(tmp_path, changed):
    paths = ProjectPaths(tmp_path / "source", "sitl")
    project_id = initialize_station(paths)["project_id"]
    with _station(paths) as (client, service):
        generation = _status(client.get(_TRAJECTORY)).json()["workspace_generation"]
        reviewed, _ = _seed_artifacts(service, project_id, generation)
        body = {"project_id": project_id, "workspace_generation": generation, "expected_revision": 1}

        # A digest in station storage is insufficient authority to attach a file.
        other = service.assets.put(b"unrelated file")
        foreign = {"name": "other.csv", "sha256": other.sha256, "size_bytes": other.size_bytes}
        _status(client.put(_TRAJECTORY, json={**body, "trajectory": reviewed | {"source": foreign}}), 422)
        tampered = deepcopy(reviewed)
        tampered["outputs"]["plots"].append(foreign)
        _status(client.put(_TRAJECTORY, json={**body, "trajectory": tampered}), 422)
        assert _status(client.get(_TRAJECTORY)).json()["trajectory_revision"] == 1

        draft = deepcopy(reviewed)
        if changed == "layout":
            draft["layout"] = None
        else:
            draft["route"]["waypoints"][-1]["altitude"] += 1
        edited = _status(client.put(_TRAJECTORY, json={**body, "trajectory": draft})).json()
        current = edited["trajectory"]
        assert edited["trajectory_revision"] == 2
        assert current["outputs"] == {"processed": [], "plots": [], "session": None}
        assert current["summary"] == {"waypoint_count": 2}
        assert current["source"] == reviewed["source"]
        assert current[changed] == draft[changed]
        prior = service.get_revision(project_id, "swarm-trajectory", 1)
        assert prior["payload"]["data"] == reviewed


def test_invalid_trajectory_edit_bodies_leave_catalog_untouched(tmp_path):
    paths = ProjectPaths(tmp_path / "source", "sitl")
    initialize_station(paths)
    with _station(paths) as (client, _):
        original = _status(client.get(_TRAJECTORY)).json()
        body = {"project_id": original["project_id"], "workspace_generation": 1, "expected_revision": 0}
        for content, content_type, status in (
            (b"{}", "text/plain", 415),
            (b" " * (MAX_PAYLOAD_BYTES + 1), "application/json", 413),
            (b'{"trajectory":null,"trajectory":{}}', "application/json", 422),
        ):
            _status(client.put(_TRAJECTORY, content=content, headers={"Content-Type": content_type}), status)
        _status(client.put(_TRAJECTORY, json={**body, "trajectory": {"name": "partial"}}), 422)
        assert _status(client.get(_TRAJECTORY)).json() == original


def test_empty_route_catalog_and_admin_access_before_storage(tmp_path):
    paths = ProjectPaths(tmp_path / "empty", "real")
    route_id = str(uuid4())
    body = {"project_id": "missing", "resource_id": route_id, "workspace_generation": 1,
            "expected_revision": 0, "trajectory": {}}
    with _station(paths, role="viewer") as (client, _):
        _status(client.get(f"{_TRAJECTORY}/routes"), 403)
        _status(client.get(_TRAJECTORY, params={"resource_id": route_id}), 403)
        _status(client.put(_TRAJECTORY, json=body), 403)

    with _station(paths) as (empty_client, _):
        assert _status(empty_client.get(f"{_TRAJECTORY}/routes")).json() == {
            "project_id": None, "workspace_generation": 0, "routes": [],
        }
        assert _status(empty_client.get(_TRAJECTORY, params={"resource_id": route_id})).json() == {
            "project_id": None, "workspace_generation": 0, "resource_id": route_id,
            "trajectory_revision": None, "trajectory": None, "source": "project", "operational_adoption": False,
        }
        _status(empty_client.put(_TRAJECTORY, json=body), 404)
        _status(empty_client.get(_TRAJECTORY, params={"resource_id": "invalid"}), 422)
        _status(empty_client.put(_TRAJECTORY, json=body | {"resource_id": "invalid"}), 422)
    assert not paths.catalog.exists()

    with _station(paths) as (client, _):
        paths.initialize()
        paths.catalog.write_bytes(b"invalid catalog")
        _status(client.get(f"{_TRAJECTORY}/routes"), 503)
