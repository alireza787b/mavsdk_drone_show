"""Original planner bytes are pinned to an immutable project route revision."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from src.project_data import bundles, workspace
from src.project_data.paths import ProjectPaths
from tests.test_project_swarm_trajectory_resources import _payload
from tests.test_project_trajectory_transfer_rehearsal import _CURRENT, _PROJECTS, _TRAJECTORY, _ZIP, _select, _station, _status
from tools.mds_station_data import initialize_station


_SOURCE = f"{_TRAJECTORY}/source"
_CSV = b"\xef\xbb\xbfName,Latitude,Longitude,Altitude_MSL_m,TimeFromStart_s\r\nEntry,35,51,100,0\r\n"
_JSON = b'{ "name": "Source", "waypoints": [{"latitude":35,"longitude":51,"altitude":100,"time":0}] }\r\n'


def _post(client, review, filename="Original.csv", content=_CSV):
    return client.post(_SOURCE, data={"review": json.dumps(review)}, files={"file": (filename, content)})


def _identity(receipt):
    return {key: receipt[key] for key in ("project_id", "workspace_generation", "resource_id")}


@pytest.fixture
def station(tmp_path):
    paths = ProjectPaths(tmp_path / "source", "real")
    initialize_station(paths)
    with _station(paths) as (client, service):
        initial = _status(client.get(_TRAJECTORY)).json()
        review = {**_identity(initial), "resource_id": str(uuid4()), "expected_revision": 0, "trajectory": _payload()}
        yield client, service, review


def test_source_revisions_download_exact_originals_and_restore(station, tmp_path):
    client, service, review = station
    name = "Répétition.csv"
    first = _status(_post(client, review, filename=name)).json()
    original = {"name": name, "sha256": sha256(_CSV).hexdigest(), "size_bytes": len(_CSV)}
    assert first["trajectory"]["source"] == original
    assert (first["trajectory_revision"], first["resource_id"]) == (1, review["resource_id"])
    assert len(service.catalog.list_revisions(review["project_id"], "swarm-trajectory",
                                              resource_id=review["resource_id"])) == 1
    identity = _identity(first)
    ordinary = {**identity, "expected_revision": 1, "trajectory": {**first["trajectory"], "name": "Renamed"}}
    renamed = _status(client.put(_TRAJECTORY, json=ordinary)).json()
    assert renamed["trajectory"]["source"] == original
    replaced = _status(_post(client, ordinary | {"expected_revision": 2}, "Updated.JSON", _JSON)).json()
    assert replaced["trajectory_revision"] == 3
    assert replaced["trajectory"]["source"] == {"name": "Updated.JSON", "sha256": sha256(_JSON).hexdigest(),
                                               "size_bytes": len(_JSON)}
    for revision in (1, 2):
        download = _status(client.get(_SOURCE, params=identity | {"revision": revision}))
        assert download.content == _CSV
        assert download.headers["etag"] == f'"{original["sha256"]}"'
        assert download.headers["cache-control"] == "no-store"
        assert download.headers["content-disposition"] == "attachment; filename*=utf-8''R%C3%A9p%C3%A9tition.csv"
        assert download.headers["content-length"] == str(len(_CSV))
    _status(client.get(_SOURCE, params=identity | {"revision": 4}), 404)
    _status(client.get(_SOURCE, params=identity | {"revision": 3, "resource_id": str(uuid4())}), 404)
    _status(client.get(_SOURCE, params=identity | {"revision": 3, "workspace_generation": 99}), 409)
    _status(_post(client, review), 409)
    backup = _status(client.get(f'{_PROJECTS}/{review["project_id"]}/bundle')).content

    target = ProjectPaths(tmp_path / "destination", "real")
    initialize_station(target)
    with _station(target) as (dest, _):
        current = _status(dest.get(_CURRENT))
        preview = _status(dest.post(f"{_PROJECTS}/import-preview", content=backup, headers=_ZIP)).json()
        restored = _status(dest.post(f"{_PROJECTS}/imports/{uuid4()}", content=backup, headers=_ZIP), 201).json()
        project_id = restored["project"]["project_id"]
        selected = _select(dest, project_id, current.headers["etag"], preview["candidate_etag"]).json()
        pinned = {**identity, "project_id": project_id, "workspace_generation": selected["generation"], "revision": 3}
        download = _status(dest.get(_SOURCE, params=pinned))
        assert download.content == _JSON and download.headers["content-type"] == "application/json"


def test_invalid_or_disallowed_source_requests_leave_no_revision(station, monkeypatch):
    client, service, review = station
    _status(_post(client, review, filename="../Original.csv"), 422)
    _status(_post(client, review, filename="Original.exe"), 422)
    _status(_post(client, review, content=b""), 422)
    _status(client.post(_SOURCE, json=review), 415)
    _status(client.post(_SOURCE, files={"file": ("Source.csv", _CSV)}, data={"review": '{"x":1,"x":1}'}), 422)
    _status(client.post(_SOURCE, files={"file": ("Source.csv", _CSV)}), 422)
    foreign = {"name": "Another.csv", "size_bytes": 4, "sha256": "0"*64}
    _status(_post(client, review | {"trajectory": review["trajectory"] | {"source": foreign}}), 422)
    monkeypatch.setattr("api_routes.project_trajectory_source.MAX_PLANNER_SOURCE_BYTES", 10)
    _status(_post(client, review), 413)
    monkeypatch.setattr("api_routes.project_trajectory_source.MAX_PAYLOAD_BYTES", 128)
    _status(_post(client, review, content=b"one line"), 413)
    assert service.get_resource(review["project_id"], "swarm-trajectory", resource_id=review["resource_id"]) is None


def test_source_upload_rollback_after_switch_or_bundle_capacity_and_corrupt_object(station, monkeypatch):
    client, service, review = station
    with monkeypatch.context() as tiny:
        tiny.setattr(bundles, "MAX_MANIFEST_BYTES", 100)
        _status(_post(client, review), 422)
    assert service.get_resource(review["project_id"], "swarm-trajectory", resource_id=review["resource_id"]) is None

    with monkeypatch.context() as switched:
        store = service.assets.put
        other = service.catalog.create_project("Other")["project_id"]

        def switch_while_pinning(*args, **kwargs):
            result = store(*args, **kwargs)
            with service.catalog._transaction():
                workspace._select(service.catalog._db, other, "second operator")
            return result
        switched.setattr(service.assets, "put", switch_while_pinning)
        _status(_post(client, review), 409)
    assert service.get_resource(review["project_id"], "swarm-trajectory", resource_id=review["resource_id"]) is None
    with service.catalog._transaction():
        workspace._select(service.catalog._db, review["project_id"], "operator")
    review["workspace_generation"] = _status(client.get(_TRAJECTORY)).json()["workspace_generation"]
    saved = _status(_post(client, review)).json()
    checksum = sha256(_CSV).hexdigest()
    object_path = Path(service.assets.root, "objects", checksum[:2], checksum)
    object_path.chmod(0o600)
    object_path.write_bytes(b"X" * len(_CSV))
    _status(client.get(_SOURCE, params=_identity(saved) | {"revision": 1}), 503)
    _status(_post(client, review | {"expected_revision": 1, "trajectory": saved["trajectory"]}), 503)
    assert service.catalog.get_current(review["project_id"], "swarm-trajectory",
                                       resource_id=review["resource_id"])["revision"] == 1


def test_source_upload_rejects_unauthorized_body_and_bounds_stream(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path / "absent", "real")

    async def unread():
        pytest.fail("Unauthorized or oversized request started reading the upload body")
        yield b""

    with _station(paths, role="viewer") as (client, _):
        _status(client.post(_SOURCE, headers={"content-type": "multipart/form-data; boundary=a"}, content=unread()), 403)
        _status(client.get(_SOURCE, params={"project_id": "p", "workspace_generation": 1, "resource_id": "default",
                                            "revision": 1}), 403)
    monkeypatch.setattr("api_routes.project_trajectory_source.MAX_PLANNER_SOURCE_BYTES", 40)
    monkeypatch.setattr("api_routes.project_trajectory_source.MAX_PAYLOAD_BYTES", 100)
    monkeypatch.setattr("api_routes.project_trajectory_source._MULTIPART_OVERHEAD_BYTES", 100)
    with _station(paths) as (client, _):
        headers = {"content-type": "multipart/form-data; boundary=a"}
        _status(client.post(_SOURCE, headers=headers | {"content-length": "241"}, content=unread()), 413)
        async def chunks():
            yield b'--a\r\nContent-Disposition: form-data; name="file"; filename="a.csv"\r\n\r\n'
            yield b'x' * 300
        _status(client.post(_SOURCE, headers=headers | {"content-length": "30"}, content=chunks()), 413)
    assert not paths.catalog.exists()
