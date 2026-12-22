"""Project-library API contracts without application/runtime startup wiring."""
from contextlib import closing
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import json
import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZipFile

from fastapi import FastAPI
import pytest

from api_routes.projects import create_project_router
from api_routes import project_bundle_transfer
from src.project_data.active_station import ActiveStationStore, build_staged_database
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.bundles import export_project
from src.project_data import library_review
from src.project_data.contracts import RevisionConflict
from src.project_data.contracts import MAX_PAYLOAD_BYTES
from src.project_data.service import ProjectService
from tests.conftest import SyncASGITestClient


_BASE = "/api/v1/system/projects"
_ADMIN = {"role": "admin", "username": "test-admin"}


def _configuration():
    return {
        "fleet": [
            {"hw_id": 1, "pos_id": 1, "ip": "192.0.2.1", "mavlink_port": 14551},
            {"hw_id": 2, "pos_id": 2, "ip": "192.0.2.2", "mavlink_port": 14552},
        ],
        "swarm": [{"hw_id": "1", "follow": "0"}, {"hw_id": "2", "follow": "1", "offset_z": 3.0}],
        "origin": {"lat": 0.0, "lon": 0.0, "alt": 100.0, "alt_source": "manual"},
    }


def _creation(**changes):
    return {"request_id": str(uuid4()), "name": "New project", "configuration": _configuration()} | changes


def _client(deps, context=_ADMIN):
    app = FastAPI()

    @app.middleware("http")
    async def fixture_auth(request, call_next):
        if context is not None:
            request.state.mds_auth_context = deepcopy(context)
        return await call_next(request)

    app.include_router(create_project_router(deps))
    return SyncASGITestClient(app)


@pytest.fixture
def storage(tmp_path):
    catalog = ProjectCatalog(tmp_path / "projects.sqlite3")
    assets = AssetStore(tmp_path / "assets")
    service = ProjectService(catalog, assets)
    getter = Mock(return_value=service)
    deps = SimpleNamespace(get_project_service=getter, project_mode="sitl")
    yield SimpleNamespace(catalog=catalog, assets=assets, service=service, deps=deps, client=_client(deps))
    catalog.close()


def _state(storage):
    with sqlite3.connect(storage.catalog.path) as connection:
        return {table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                for table in ("projects", "revisions", "current_revisions", "revision_assets",
                              "audit_events", "notification_outbox", "project_provenance",
                              "configuration_assignments")}


def _create(storage, **changes):
    response = storage.client.post(_BASE, json=_creation(**changes))
    assert response.status_code == 201, response.text
    return response


_ZIP = {"Content-Type": "application/zip"}


def _retained_assignment(storage, project_id):
    # Historical installation references can be present in a library catalog.
    with sqlite3.connect(storage.catalog.path) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("INSERT INTO deployment_context VALUES (1, 'station', 'test')")
        connection.execute(
            "INSERT INTO configuration_assignments "
            "(deployment_id,generation,project_id,domain,resource_id,resource_revision,actor,created_at) VALUES "
            "('station', 1, ?, 'fleet-plan', 'default', 1, 'test', 'test')", (project_id,),
        )


def test_review_saved_project_covers_retained_references_without_reading_bodies(storage):
    created = _create(storage)
    project = created.json()["project"]
    project_id = project["project_id"]
    origin = storage.catalog.save_revision(project_id, "origin", {"private": "not disclosed"},
                                           expected_revision=None, actor="test")
    resource = str(uuid4())
    storage.catalog.save_revision(project_id, "notes", {"detail": "not disclosed"}, resource_id=resource,
                                  expected_revision=None, actor="test", references=[
                                      {"domain": "origin", "resource_id": "default", "revision": origin["revision"]},
                                  ])
    storage.catalog.save_revision(project_id, "notes", {"changed": True}, resource_id=resource,
                                  expected_revision=1, actor="test")
    _retained_assignment(storage, project_id)
    before = _state(storage)
    response = storage.client.get(f"{_BASE}/{project_id}/review")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["etag"].startswith('"saved-project:')
    assert response.json() == {
        "project": project,
        "items": [{"domain": "fleet-plan", "resource_id": "default"},
                  {"domain": "notes", "resource_id": resource}, {"domain": "origin", "resource_id": "default"}],
        "references": [{"target_domain": "origin", "target_resource_id": "default", "domain": "notes",
                        "resource_id": resource, "reference_count": 1}],
        "has_retained_assignment": True, "archived": False, "operational_adoption": False,
    }
    assert "not disclosed" not in response.text and "192.0.2." not in response.text
    assert _state(storage) == before


def test_rename_is_transactional_and_only_changes_metadata(storage):
    original = _create(storage)
    project = original.json()["project"]
    project_id = project["project_id"]
    review_url, name_url = f"{_BASE}/{project_id}/review", f"{_BASE}/{project_id}/name"
    before = _state(storage)
    original_tag = storage.client.get(review_url).headers["etag"]
    assert storage.client.patch(name_url, json={"name": "Rehearsal"}).status_code == 428
    renamed = storage.client.patch(name_url, json={"name": " Rehearsal "}, headers={"If-Match": original_tag})
    assert renamed.status_code == 200
    assert renamed.json() == {"project": project | {"name": "Rehearsal"}, "operational_adoption": False}
    after = _state(storage)
    assert all(before[t] == after[t] for t in before if t not in {"projects", "audit_events"})
    audit = storage.catalog.audit(project_id)[-1]
    assert (audit["action"], audit["actor"], audit["revision"]) == ("rename_project", "test-admin", 1)
    assert storage.client.get(f"{_BASE}/{project_id}/configuration").headers["etag"] == original.headers["etag"]
    next_tag = storage.client.get(review_url).headers["etag"]
    assert next_tag != original_tag
    assert storage.client.patch(name_url, json={"name": "Rehearsal"}, headers={"If-Match": next_tag}).status_code == 200
    assert _state(storage) == after
    assert storage.client.patch(name_url, json={"name": project["name"]}, headers={"If-Match": next_tag}).status_code == 200
    assert storage.client.patch(name_url, json={"name": "Stale"}, headers={"If-Match": original_tag}).status_code == 409


def test_review_cannot_return_partial_data_or_authorize_a_different_project(storage, monkeypatch):
    project_id = _create(storage).json()["project"]["project_id"]
    other_id = _create(storage).json()["project"]["project_id"]
    review_url = f"{_BASE}/{project_id}/review"
    tag = storage.client.get(review_url).headers["etag"]
    before = _state(storage)
    assert storage.client.patch(f"{_BASE}/{other_id}/name", json={"name": "Stale"}, headers={"If-Match": tag}).status_code == 409
    assert storage.client.patch(f"{_BASE}/{project_id}/name", json={"name": "Bad\u0000name"},
                                headers={"If-Match": tag}).status_code == 422
    monkeypatch.setattr(library_review, "MAX_REVIEW_ITEMS", 0)
    assert storage.client.get(review_url).status_code == 413
    assert _state(storage) == before


def test_archive_moves_only_the_reviewed_copy_and_restore_preserves_its_bundle(storage):
    project = _create(storage, name="Rehearsal").json()["project"]
    other = _create(storage, name="Rehearsal").json()["project"]
    url = f"{_BASE}/{project['project_id']}"
    tag = storage.client.get(f"{url}/review").headers["etag"]
    bundle = storage.client.get(f"{url}/bundle").content
    before = _state(storage)
    archive_url = f"{url}/archive"
    assert storage.client.patch(archive_url, json={"archived": True}).status_code == 428
    assert storage.client.patch(archive_url, json={"archived": "true"}, headers={"If-Match": tag}).status_code == 422
    archived = storage.client.patch(archive_url, json={"archived": True}, headers={"If-Match": tag})
    assert archived.status_code == 200
    assert archived.headers["cache-control"] == "no-store"
    assert archived.json() == {"project": project, "archived": True, "operational_adoption": False}
    assert storage.client.get(_BASE).json()["projects"] == [other]
    assert storage.client.get(f"{_BASE}?archived=true").json()["projects"] == [project]
    zip_response = storage.client.get(f"{url}/bundle")
    assert zip_response.status_code == 200
    with ZipFile(BytesIO(bundle)) as old, ZipFile(BytesIO(zip_response.content)) as new:
        assert old.namelist() == new.namelist()
        assert all(old.read(entry) == new.read(entry) for entry in old.namelist())
    assert len(storage.catalog.list_projects()) == 2
    assert storage.client.patch(archive_url, json={"archived": False}, headers={"If-Match": tag}).status_code == 409
    review = storage.client.get(f"{url}/review")
    assert review.json()["archived"] is True
    restored = storage.client.patch(archive_url, json={"archived": False}, headers={"If-Match": review.headers["etag"]})
    assert restored.status_code == 200 and restored.json()["archived"] is False
    assert storage.client.get(f"{_BASE}?archived=true").json()["projects"] == []
    assert storage.client.get(f"{url}/review").headers["etag"] != tag
    after = _state(storage)
    assert all(before[t] == after[t] for t in before if t != "audit_events")
    assert [(a["action"], a["actor"], a["revision"]) for a in storage.catalog.audit(project["project_id"])[-2:]] == [
        ("archive_project", "test-admin", 1), ("restore_project", "test-admin", 2),
    ]
    latest = storage.client.get(f"{url}/review").headers["etag"]
    assert storage.client.patch(archive_url, json={"archived": False}, headers={"If-Match": latest}).status_code == 200
    assert _state(storage) == after


@pytest.mark.parametrize("archived", [False, True])
def test_saved_project_list_has_bounded_work_with_large_audit_history(storage, archived):
    project_ids = [f"test-copy-{index:03d}" for index in range(100)]
    archive_ids = set(project_ids[::5])
    ordinary_events = 500 * len(project_ids)
    db = storage.catalog._db
    timestamp = "2000-01-01T00:00:00+00:00"
    with storage.catalog._transaction():
        db.executemany("INSERT INTO projects VALUES (?, 'Same display name', ?)",
                       ((project_id, timestamp) for project_id in reversed(project_ids)))
        db.executemany(
            "INSERT INTO audit_events VALUES (NULL, ?, 'notes', 'default', ?, 'save', 'fixture', ?)",
            ((project_id, revision, timestamp) for project_id in project_ids for revision in range(1, 501)),
        )
        db.executemany(
            "INSERT INTO audit_events VALUES (NULL, ?, 'project-metadata', 'default', 1, 'archive_project', 'fixture', ?)",
            ((project_id, timestamp) for project_id in sorted(archive_ids)),
        )
    before = db.total_changes
    steps = 0
    stride = 1000

    def progress():
        nonlocal steps
        steps += stride
        return 0

    db.set_progress_handler(progress, stride)
    try:
        rows = library_review.list_saved_projects(storage.catalog, archived=archived)
    finally:
        db.set_progress_handler(None, 0)
    assert [row["project_id"] for row in rows] == [
        project_id for project_id in project_ids if (project_id in archive_ids) == archived
    ]
    # Allow ample space for one scan plus ordinary SQLite bookkeeping, but not
    # a full history scan for every project. Avoid a host-dependent wall clock.
    assert steps < ordinary_events * 25
    assert db.total_changes == before


@pytest.mark.parametrize("archived_first", [False, True])
def test_setup_history_keeps_copies_visible_and_blocks_archiving(storage, archived_first):
    project = _create(storage).json()["project"]
    project_id = project["project_id"]
    url = f"{_BASE}/{project_id}"
    if archived_first:
        tag = storage.client.get(f"{url}/review").headers["etag"]
        assert storage.client.patch(f"{url}/archive", json={"archived": True}, headers={"If-Match": tag}).status_code == 200
    earlier = storage.client.get(f"{url}/review").headers["etag"]
    _retained_assignment(storage, project_id)
    before = _state(storage)
    review = storage.client.get(f"{url}/review")
    assert review.json()["has_retained_assignment"] and not review.json()["archived"]
    assert review.headers["etag"] != earlier
    for tag in (earlier, review.headers["etag"]):
        assert storage.client.patch(
            f"{url}/archive", json={"archived": True}, headers={"If-Match": tag},
        ).status_code == 409
    assert storage.client.get(_BASE).json()["projects"] == [project]
    assert storage.client.get(f"{_BASE}?archived=true").json()["projects"] == []
    assert _state(storage) == before


def test_project_metadata_and_review_are_admin_only(storage):
    client = _client(storage.deps, {"role": "operator", "username": "operator"})
    storage.deps.get_project_service.reset_mock()
    assert client.get(f"{_BASE}/saved/review").status_code == 403
    assert client.patch(f"{_BASE}/saved/name", json={"name": "not allowed"}).status_code == 403
    assert client.patch(f"{_BASE}/saved/archive", json={"archived": True}).status_code == 403
    assert client.get(f"{_BASE}?archived=true").status_code == 403
    storage.deps.get_project_service.assert_not_called()



def _bundle(storage, tmp_path, name):
    project_id = _create(storage, name=name).json()["project"]["project_id"]
    path = tmp_path / f"{name}.zip"
    export_project(storage.service, project_id, path)
    return path.read_bytes()


def test_project_zip_import_round_trip_and_exact_receipt_recovery(storage, tmp_path):
    contents = _bundle(storage, tmp_path, "Demo plan")
    url = f"{_BASE}/imports/{uuid4()}"
    missing = storage.client.get(url)
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
    result = storage.client.post(url, content=contents, headers=_ZIP)
    assert result.status_code == 201, result.text
    assert result.json() == {"project": {"project_id": url.rsplit("/", 1)[1], "name": "Demo plan"},
                             "operational_adoption": False}
    before = _state(storage)
    recovered = storage.client.get(url)
    assert recovered.json() == result.json() and recovered.headers["cache-control"] == "no-store"
    assert storage.client.post(url, content=contents, headers=_ZIP).json() == result.json()
    assert _state(storage) == before
    assert len(storage.catalog.list_projects()) == 2


def test_download_then_import_on_separate_project_store_leaves_source_unchanged(storage, tmp_path):
    created = _create(storage, name="Public demo")
    project_id = created.json()["project"]["project_id"]
    before = _state(storage)
    url = f"{_BASE}/{project_id}/bundle"
    downloaded = storage.client.get(url)
    assert downloaded.status_code == 200
    assert downloaded.headers["content-type"] == "application/zip"
    assert downloaded.headers["cache-control"] == "no-store"
    assert downloaded.headers["content-disposition"] == 'attachment; filename="mds-project.zip"'
    assert _state(storage) == before
    catalog = ProjectCatalog(tmp_path / "other" / "catalog.sqlite3")
    try:
        service = ProjectService(catalog, AssetStore(tmp_path / "other" / "assets"))
        receiver = _client(SimpleNamespace(get_project_service=Mock(return_value=service), project_mode="sitl"))
        copy_id = str(uuid4())
        result = receiver.post(f"{_BASE}/imports/{copy_id}", content=downloaded.content, headers=_ZIP)
        assert result.status_code == 201
        assert result.json() == {"project": {"project_id": copy_id, "name": "Public demo"},
                                 "operational_adoption": False}
        original = created.json()["configuration"]
        copied = receiver.get(f"{_BASE}/{copy_id}/configuration").json()["configuration"]
        assert copied["payload"] == original["payload"]
        assert copied["digest"] == original["digest"]
        assert catalog._db.execute("SELECT COUNT(*) FROM configuration_assignments").fetchone()[0] == 0
        assert _state(storage) == before
    finally:
        catalog.close()


def test_download_requires_admin_and_never_creates_missing_storage():
    getter = Mock(return_value=None)
    deps = SimpleNamespace(get_project_service=getter, project_mode="sitl")
    assert _client(deps, {"role": "operator", "username": "pilot"}).get(f"{_BASE}/example/bundle").status_code == 403
    getter.assert_not_called()
    assert _client(deps).get(f"{_BASE}/example/bundle").status_code == 404
    getter.assert_called_once_with(create=False)


def test_download_reports_unsupported_or_over_limit_project_without_archive(storage, monkeypatch):
    project_id = _create(storage).json()["project"]["project_id"]
    before = _state(storage)
    url = f"{_BASE}/{project_id}/bundle"
    assert storage.client.get(f"{_BASE}/nonexistent-project/bundle").status_code == 404
    baseline = storage.client.get(url)
    assert baseline.status_code == 200
    monkeypatch.setattr(project_bundle_transfer, "BROWSER_BUNDLE_BYTES", len(baseline.content) - 1)
    rejected = storage.client.get(url)
    assert rejected.status_code == 413
    assert rejected.headers["content-type"] == "application/json"
    monkeypatch.setattr(project_bundle_transfer, "BROWSER_BUNDLE_BYTES", 1)
    assert storage.client.get(url).status_code == 413
    assert _state(storage) == before


def test_same_import_reference_rejects_different_zip_and_preserves_copy(storage, tmp_path):
    first = _bundle(storage, tmp_path, "First")
    second = _bundle(storage, tmp_path, "Second")
    url = f"{_BASE}/imports/{uuid4()}"
    assert storage.client.post(url, content=first, headers=_ZIP).status_code == 201
    before = _state(storage)
    assert storage.client.post(url, content=second, headers=_ZIP).status_code == 409
    assert storage.client.get(url).json()["project"]["name"] == "First"
    assert _state(storage) == before


@pytest.mark.parametrize("suffix,content,headers,expected", [
    ("invalid", b"invalid", _ZIP, 422),
    ("valid", b"invalid", _ZIP, 422),
    ("valid", b"", _ZIP, 422),
    ("valid", b"wrong data", {"Content-Type": "text/plain"}, 415),
    ("valid", b"big payload", _ZIP | {"Content-Length": str(project_bundle_transfer.BROWSER_BUNDLE_BYTES + 1)}, 413),
])
def test_project_zip_import_bad_requests_do_not_initialize_store(suffix, content, headers, expected):
    getter = Mock(return_value=None)
    client = _client(SimpleNamespace(get_project_service=getter, project_mode="sitl"))
    url = f"{_BASE}/imports/{uuid4() if suffix == 'valid' else suffix}"
    response = client.post(url, content=content, headers=headers)
    assert response.status_code == expected, response.text
    getter.assert_not_called()


def test_project_zip_import_rejects_over_budget_without_trusting_content_length(monkeypatch):
    monkeypatch.setattr(project_bundle_transfer, "BROWSER_BUNDLE_BYTES", 8)
    getter = Mock(return_value=None)
    client = _client(SimpleNamespace(get_project_service=getter, project_mode="sitl"))
    response = client.post(f"{_BASE}/imports/{uuid4()}", content=b"over budget",
                           headers=_ZIP | {"Content-Length": "5"})
    assert response.status_code == 413, response.text
    getter.assert_not_called()


def test_browser_rejects_oversized_expanded_show_before_creating_project(monkeypatch):
    source = Path(__file__).resolve().parents[1] / "assets/starter/sitl-project.zip"
    archive = source.read_bytes()
    monkeypatch.setattr(project_bundle_transfer, "BROWSER_BUNDLE_BYTES", len(archive) + 1)
    getter = Mock(return_value=None)
    client = _client(SimpleNamespace(get_project_service=getter, project_mode="real"))
    for endpoint in ("import-preview", f"imports/{uuid4()}"):
        response = client.post(f"{_BASE}/{endpoint}", content=archive, headers=_ZIP)
        assert response.status_code == 413
        assert "Expanded" in response.json()["detail"]
    getter.assert_not_called()


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_project_zip_routes_reject_non_admin_before_storage(method):
    getter = Mock(return_value=None)
    client = _client(SimpleNamespace(get_project_service=getter, project_mode="real"),
                     {"role": "operator", "username": "viewer"})
    response = client.request(method, f"{_BASE}/imports/{uuid4()}", content=b"invalid", headers=_ZIP)
    assert response.status_code == 403
    getter.assert_not_called()


@pytest.mark.parametrize("mode", ["real", "sitl"])
def test_listing_uninitialized_library_is_read_only_and_does_not_create_store(mode):
    getter = Mock(return_value=None)
    deps = SimpleNamespace(get_project_service=getter, project_mode=mode)
    response = _client(deps).get(_BASE)
    assert response.status_code == 200
    assert response.json() == {"mode": mode, "initialized": False, "projects": [], "operational_adoption": False}
    getter.assert_called_once_with(create=False)


def test_listing_existing_library_preserves_projects_and_plan(storage):
    created = _create(storage)
    before = _state(storage)
    storage.deps.get_project_service.reset_mock()
    response = storage.client.get(_BASE)
    assert response.status_code == 200
    assert response.json()["projects"] == [created.json()["project"]]
    assert response.json()["initialized"] is True
    assert response.json()["operational_adoption"] is False
    storage.deps.get_project_service.assert_called_once_with(create=False)
    assert _state(storage) == before


@pytest.mark.parametrize("context", [None, {}, {"role": "viewer", "username": "viewer"},
                                      {"role": "agent", "token_id": "agent-token"},
                                      {"role": "operator", "username": "operator"}, {"role": "admin"}])
@pytest.mark.parametrize("method,suffix", [("GET", ""), ("POST", ""),
                                           ("GET", "/missing/configuration"), ("PUT", "/missing/configuration")])
def test_every_route_requires_admin_and_an_auditable_actor(storage, context, method, suffix):
    client = _client(storage.deps, context)
    before = _state(storage)
    storage.deps.get_project_service.reset_mock()
    response = client.request(method, _BASE + suffix, json={"bad": "credential-must-not-echo"})
    assert response.status_code == 403
    assert response.json()["detail"] == "Admin role required for project maintenance."
    assert "credential-must-not-echo" not in response.text
    storage.deps.get_project_service.assert_not_called()
    assert _state(storage) == before


@pytest.mark.parametrize("context,actor", [
    ({"role": "admin", "username": "named-admin"}, "named-admin"),
    ({"role": "admin", "token_id": "admin-token"}, "admin-token"),
    ({"kind": "disabled", "role": "admin", "username": "auth-disabled"}, "auth-disabled"),
])
def test_complete_create_is_atomic_and_records_existing_auth_actor(storage, context, actor):
    client = _client(storage.deps, context)
    request = _creation()
    response = client.post(_BASE, json=request)
    assert response.status_code == 201
    result = response.json()
    assert result["project"]["project_id"] == request["request_id"]
    record = result["configuration"]
    assert record["domain"] == "fleet-plan"
    assert record["revision"] == 1
    assert record["actor"] == actor
    assert len(storage.catalog.audit(request["request_id"])) == 1
    assert len(storage.catalog.pending_events()) == 1
    storage.deps.get_project_service.assert_called_once_with(create=True)
    assert result["operational_adoption"] is False
    assert result["metadata"] == {
        "project_id": request["request_id"], "desired_revision": 1, "desired_digest": record["digest"],
        "authority": "project_catalog", "scope": "desired_data_only",
    }
    assert "applied" not in result and "readiness" not in result and "active_project" not in result
    assert response.headers["etag"] == (
        f'"project:{request["request_id"]}:fleet-plan:1:{record["digest"]}"'
    )


def test_get_configuration_returns_exact_desired_revision_and_etag_without_writes(storage):
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    before = _state(storage)
    response = storage.client.get(f"{_BASE}/{project_id}/configuration")
    assert response.status_code == 200
    assert response.json()["configuration"] == created.json()["configuration"]
    assert response.json()["metadata"] == created.json()["metadata"]
    assert response.headers["etag"] == created.headers["etag"]
    assert response.json()["operational_adoption"] is False
    assert _state(storage) == before


def test_put_requires_exact_reviewed_etag_and_preserves_previous_revision(storage):
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    original = created.json()["configuration"]
    candidate = _configuration()
    candidate["origin"]["alt"] = 125.0
    response = storage.client.put(
        f"{_BASE}/{project_id}/configuration", json=candidate, headers={"If-Match": created.headers["etag"]}
    )
    assert response.status_code == 200
    assert response.json()["configuration"]["revision"] == 2
    assert response.json()["configuration"]["payload"]["data"]["origin"]["alt"] == 125.0
    assert response.headers["etag"] != created.headers["etag"]
    assert storage.catalog.list_revisions(project_id, "fleet-plan")[0] == original
    assert {row["hw_id"]: row["follow"] for row in
            response.json()["configuration"]["payload"]["data"]["swarm"]} == {"1": "0", "2": "1"}
    assert response.json()["metadata"]["scope"] == "desired_data_only"


def test_configuration_edit_preserves_import_attachments_and_retry_reopens_edited_copy(storage):
    # A saved edit must not drop attachments that its form cannot display.
    created = _create(storage)
    original = created.json()["project"]["project_id"]
    file_data = b"public sample provenance"
    asset = storage.service.assets.put(BytesIO(file_data))
    storage.service.save_resource(original, "fleet-plan", _configuration(), asset_digests=(asset.sha256,),
                                  expected_revision=1, actor="fixture")
    source_zip = storage.client.get(f"{_BASE}/{original}/bundle").content
    import_url = f"{_BASE}/imports/{uuid4()}"
    headers = {"content-type": "application/zip"}
    imported = storage.client.post(import_url, content=source_zip, headers=headers)
    assert imported.status_code == 201
    copy_id = imported.json()["project"]["project_id"]
    config_url = f"{_BASE}/{copy_id}/configuration"
    loaded = storage.client.get(config_url)
    edited = loaded.json()["configuration"]["payload"]["data"]
    edited["fleet"][0]["callsign"] = "Edited callsign"
    saved = storage.client.put(config_url, json=edited, headers={"If-Match": loaded.headers["etag"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["configuration"]["assets"] == [asset.sha256]
    replay = storage.client.post(import_url, content=source_zip, headers=headers)
    assert replay.status_code == 201 and replay.json()["project"]["project_id"] == copy_id
    assert storage.client.get(config_url).json()["configuration"]["payload"]["data"]["fleet"][0]["callsign"] == "Edited callsign"
    with ZipFile(BytesIO(storage.client.get(f"{_BASE}/{copy_id}/bundle").content)) as archive:
        assert archive.read(f"objects/{asset.sha256}") == file_data


def test_app_browser_project_session_csrf_and_revision_headers(storage, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app_fastapi as gcs
    from src.security.auth import AuthService, AuthSettings
    from tests.test_mds_auth import _set_auth_env

    _set_auth_env(monkeypatch, tmp_path)
    auth = AuthService(AuthSettings.from_env())
    auth.store.upsert_user("pilot", password="test-password", role="admin")
    auth.store.upsert_user("reader", password="test-password", role="viewer")
    monkeypatch.setattr(gcs, "get_project_service", storage.deps.get_project_service)
    browser = TestClient(gcs.app)
    origin = {"Origin": "http://localhost:3030"}
    routes = "/api/v1/swarm-trajectories/project/routes"
    assert browser.get(routes).status_code == 401
    assert browser.get(_BASE).status_code == 401
    browser.post("/api/v1/auth/login", json={"username": "reader", "password": "test-password"}).raise_for_status()
    assert browser.get(routes).status_code == 403
    assert browser.get(_BASE).status_code == 403
    login = browser.post("/api/v1/auth/login", json={"username": "pilot", "password": "test-password"})
    csrf = {"X-MDS-CSRF-Token": login.json()["csrf_token"]}
    assert browser.post(_BASE, json=_creation()).status_code == 403
    project = browser.post(_BASE, json=_creation(), headers=origin | csrf)
    assert project.status_code == 201, project.text
    route = f"{_BASE}/{project.json()['project']['project_id']}/configuration"
    original = browser.get(route, headers=origin)
    exposed = {key.strip().lower() for key in original.headers["access-control-expose-headers"].split(",")}
    assert "etag" in exposed
    preflight = browser.options(route, headers=origin | {
        "Access-Control-Request-Method": "PUT",
        "Access-Control-Request-Headers": "if-match,content-type,x-mds-csrf-token",
    })
    assert preflight.status_code == 200
    saved = browser.put(route, json=_configuration(), headers=origin | csrf | {"If-Match": original.headers["etag"]})
    assert saved.status_code == 200 and saved.headers["etag"] != original.headers["etag"]

    project_id = project.json()["project"]["project_id"]
    selection = browser.get(f"{_BASE}/current", headers=origin)
    selected = browser.put(f"{_BASE}/current", json={"project_id": project_id},
                           headers=origin | csrf | {"If-Match": selection.headers["etag"]})
    selected.raise_for_status()
    route_id = str(uuid4())
    packet = {
        "project_id": project_id, "workspace_generation": selected.json()["generation"],
        "expected_revision": 0, "resource_id": route_id,
        "trajectory": {"name": "Courtyard", "route": {"format": "planner-v1", "waypoints": [
            {"latitude": 1, "longitude": 2, "altitude": 3, "timeFromStart": 0},
        ]}, "layout": None, "source": None, "outputs": {"processed": [], "plots": [], "session": None},
                       "summary": {}},
    }
    write_path = "/api/v1/swarm-trajectories/project"
    assert browser.put(write_path, json=packet, headers=origin).status_code == 403
    assert browser.get(routes, headers=origin).json()["routes"] == []
    browser.put(write_path, json=packet, headers=origin | csrf).raise_for_status()
    library = browser.get(routes, headers=origin)
    assert library.headers["cache-control"] == "no-store"
    assert [row["resource_id"] for row in library.json()["routes"]] == [route_id]


def test_missing_if_match_is_428_without_mutation(storage):
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    before = _state(storage)
    response = storage.client.put(f"{_BASE}/{project_id}/configuration", json=_configuration())
    assert response.status_code == 428
    assert _state(storage) == before


@pytest.mark.parametrize("tag", ["*", 'W/"weak"', '"unrelated"', '"one", "two"', ""])
def test_nonexact_if_match_is_409_without_mutation(storage, tag):
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    before = _state(storage)
    response = storage.client.put(
        f"{_BASE}/{project_id}/configuration", json=_configuration(), headers={"If-Match": tag}
    )
    assert response.status_code == 409
    assert _state(storage) == before


def test_cross_project_etag_cannot_authorize_identical_revision_and_digest(storage):
    first, second = _create(storage), _create(storage)
    assert first.json()["configuration"]["digest"] == second.json()["configuration"]["digest"]
    project_id = second.json()["project"]["project_id"]
    before = _state(storage)
    response = storage.client.put(
        f"{_BASE}/{project_id}/configuration", json=_configuration(), headers={"If-Match": first.headers["etag"]}
    )
    assert response.status_code == 409
    assert _state(storage) == before


def test_stale_review_and_late_catalog_cas_conflict_both_return_409(storage, monkeypatch):
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    url = f"{_BASE}/{project_id}/configuration"
    updated = storage.client.put(url, json=_configuration(), headers={"If-Match": created.headers["etag"]})
    assert updated.status_code == 200
    before = _state(storage)
    assert storage.client.put(url, json=_configuration(), headers={"If-Match": created.headers["etag"]}).status_code == 409
    monkeypatch.setattr(storage.service, "save_resource", Mock(side_effect=RevisionConflict("private-context")))
    conflict = storage.client.put(url, json=_configuration(), headers={"If-Match": updated.headers["etag"]})
    assert conflict.status_code == 409
    assert "private-context" not in conflict.text
    assert _state(storage) == before


@pytest.mark.parametrize("change", [
    {"request_id": "not-a-uuid"}, {"request_id": None}, {"active_project": "not-allowed"},
    {"project_id": "cannot-reuse"}, {"name": ""},
    {"configuration": {"fleet": [], "swarm": []}},
    {"configuration": {"fleet": [], "swarm": [], "origin": None, "apply": True}},
])
def test_malformed_create_envelopes_reject_without_writes(storage, change):
    before = _state(storage)
    response = storage.client.post(_BASE, json=_creation(**change))
    assert response.status_code == 422
    assert _state(storage) == before


def test_request_id_is_required_and_duplicate_create_has_lookup_only_recovery(storage):
    missing = _creation()
    missing.pop("request_id")
    assert storage.client.post(_BASE, json=missing).status_code == 422
    request = _creation()
    created = storage.client.post(_BASE, json=request)
    assert created.status_code == 201
    before = _state(storage)
    for candidate in (request, request | {"name": "Different data"}):
        duplicate = storage.client.post(_BASE, json=candidate)
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"]["recovery_url"] == f"{_BASE}/{request['request_id']}/configuration"
    assert _state(storage) == before
    recovered = storage.client.get(f"{_BASE}/{request['request_id']}/configuration")
    assert recovered.status_code == 200
    assert recovered.json()["configuration"] == created.json()["configuration"]
    assert len(storage.catalog.list_projects()) == 1


def test_invalid_complete_configuration_does_not_create_or_advance_any_head(storage):
    before = _state(storage)
    bad = _configuration()
    bad["fleet"] = bad["fleet"][:1]
    assert storage.client.post(_BASE, json=_creation(configuration=bad)).status_code == 422
    assert _state(storage) == before
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    before = _state(storage)
    response = storage.client.put(
        f"{_BASE}/{project_id}/configuration", json=bad, headers={"If-Match": created.headers["etag"]}
    )
    assert response.status_code == 422
    assert _state(storage) == before


def test_validation_responses_do_not_echo_credentials_or_pydantic_input(storage):
    secret = "private-credential-must-never-echo"
    malformed = _creation(configuration={"fleet": secret, "swarm": [], "origin": None, secret: secret})
    response = storage.client.post(_BASE, json=malformed)
    assert response.status_code == 422
    assert secret not in response.text
    assert "input" not in response.text
    assert all(set(error) == {"loc", "type"} for error in response.json()["detail"]["errors"])
    nested = _configuration()
    nested["fleet"][0]["ip"] = f"https://user:{secret}@example.invalid"
    response = storage.client.post(_BASE, json=_creation(configuration=nested))
    assert response.status_code == 422
    assert secret not in response.text
    assert "input" not in response.text


def test_malformed_json_is_sanitized_422(storage):
    response = storage.client.post(_BASE, content=b'{"password":"private-credential"', headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert "private-credential" not in response.text


@pytest.mark.parametrize("malformed", [
    '{"name":"first","name":"private-duplicate-value"}',
    '{"configuration":{"origin":{"alt":1,"alt":2}}}',
    '{"configuration":{"origin":{"alt":NaN}}}',
    '{"configuration":{"origin":{"alt":Infinity}}}',
    '{"configuration":{"origin":{"alt":-Infinity}}}',
])
def test_nonstandard_json_is_sanitized_422_without_store_access(storage, malformed):
    before = _state(storage)
    response = storage.client.post(_BASE, content=malformed, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert "private-duplicate-value" not in response.text
    assert "input" not in response.text
    storage.deps.get_project_service.assert_not_called()
    assert _state(storage) == before


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", "application/xml"])
def test_explicit_non_json_content_type_is_415_without_store_access(storage, content_type):
    response = storage.client.post(_BASE, content=json.dumps(_creation()), headers={"Content-Type": content_type})
    assert response.status_code == 415
    storage.deps.get_project_service.assert_not_called()


def test_json_content_type_charset_is_supported_and_auth_still_runs_first(storage):
    response = storage.client.post(
        _BASE, content=json.dumps(_creation()), headers={"Content-Type": "application/json; charset=utf-8"}
    )
    assert response.status_code == 201
    unauthorized = _client(storage.deps, {"role": "viewer", "username": "viewer"})
    assert unauthorized.post(_BASE, content="not-json", headers={"Content-Type": "text/plain"}).status_code == 403


def test_openapi_documents_manual_request_schemas_without_dangling_definitions(storage):
    paths = storage.client.app.openapi()["paths"]
    create = paths[_BASE]["post"]["requestBody"]
    update = paths[_BASE + "/{project_id}/configuration"]["put"]["requestBody"]
    assert create["required"] is True
    assert update["required"] is True
    create_schema = create["content"]["application/json"]["schema"]
    update_schema = update["content"]["application/json"]["schema"]
    assert set(create_schema["required"]) == {"request_id", "name", "configuration"}
    assert create_schema["properties"]["request_id"]["format"] == "uuid"
    assert set(create_schema["properties"]["configuration"]["properties"]) == {"fleet", "swarm", "origin", "schema_version"}
    assert set(update_schema["required"]) == {"fleet", "swarm", "origin"}
    assert update_schema["additionalProperties"] is False
    assert "#/$defs/" not in json.dumps([create_schema, update_schema])


def test_async_writes_offload_storage_provider_hashes_and_runtime_to_workers(storage, monkeypatch):
    from api_routes import projects as project_routes

    dispatch = project_routes.run_in_threadpool
    operations = []

    async def recording_dispatch(function, *args, **kwargs):
        event_loop_thread = threading.get_ident()

        def invoke():
            assert threading.get_ident() != event_loop_thread
            operations.append(function.__name__)
            return function(*args, **kwargs)

        return await dispatch(invoke)

    monkeypatch.setattr(project_routes, "run_in_threadpool", recording_dispatch)
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    response = storage.client.put(
        f"{_BASE}/{project_id}/configuration", json=_configuration(), headers={"If-Match": created.headers["etag"]}
    )
    assert response.status_code == 200
    assert operations == ["_service", "import_snapshot", "_required_service", "_configuration_record", "save_resource"]


def test_streamed_request_limit_rejects_before_store_access(storage):
    storage.deps.get_project_service.reset_mock()
    before = _state(storage)

    async def oversized_chunks():
        yield b" " * (MAX_PAYLOAD_BYTES // 2)
        yield b" " * (MAX_PAYLOAD_BYTES // 2 + 1)

    response = storage.client.post(_BASE, content=oversized_chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    storage.deps.get_project_service.assert_not_called()
    assert _state(storage) == before


def test_admin_check_precedes_even_oversized_body_consumption(storage):
    client = _client(storage.deps, {"role": "viewer", "username": "viewer"})
    response = client.post(_BASE, content=b" " * (MAX_PAYLOAD_BYTES + 1))
    assert response.status_code == 403
    storage.deps.get_project_service.assert_not_called()


def test_missing_projects_and_uninitialized_library_configuration_are_404(storage):
    assert storage.client.get(f"{_BASE}/{uuid4()}/configuration").status_code == 404
    absent = SimpleNamespace(get_project_service=Mock(return_value=None), project_mode="real")
    assert _client(absent).get(f"{_BASE}/{uuid4()}/configuration").status_code == 404
    absent.get_project_service.assert_called_once_with(create=False)


def test_storage_failures_are_sanitized_503(storage, monkeypatch):
    storage.deps.get_project_service.side_effect = OSError("private-path/password-value")
    response = storage.client.get(_BASE)
    assert response.status_code == 503
    assert "private-path" not in response.text
    storage.deps.get_project_service.side_effect = None
    monkeypatch.setattr(storage.service, "import_snapshot", Mock(side_effect=sqlite3.OperationalError("private-db-path")))
    response = storage.client.post(_BASE, json=_creation())
    assert response.status_code == 503
    assert "private-db-path" not in response.text
    assert storage.catalog.list_projects() == []


def test_failed_create_transaction_leaves_no_partial_project_or_records(storage):
    before = _state(storage)
    with sqlite3.connect(storage.catalog.path) as connection:
        connection.execute("CREATE TRIGGER fail_project_create BEFORE INSERT ON notification_outbox "
                           "BEGIN SELECT RAISE(ABORT, 'private-storage-failure'); END")
    response = storage.client.post(_BASE, json=_creation())
    assert response.status_code == 503
    assert "private-storage-failure" not in response.text
    assert _state(storage) == before


def test_project_maintenance_never_invokes_git_native_network_or_discovery(storage, monkeypatch):
    import socket
    import subprocess

    guard = Mock(side_effect=AssertionError("No operational side effects permitted"))
    monkeypatch.setattr(socket, "create_connection", guard)
    monkeypatch.setattr(socket, "getaddrinfo", guard)
    monkeypatch.setattr(subprocess, "Popen", guard)
    storage.deps.load_config = guard
    storage.deps.get_all_heartbeats = guard
    storage.deps.send_commands_to_all = guard
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    storage.client.get(_BASE)
    storage.client.get(f"{_BASE}/{project_id}/configuration")
    assert storage.client.put(
        f"{_BASE}/{project_id}/configuration", json=_configuration(), headers={"If-Match": created.headers["etag"]}
    ).status_code == 200
    guard.assert_not_called()


def test_versioned_extension_edit_export_and_reviewed_deletion(storage):
    created = _create(storage)
    project_id = created.json()["project"]["project_id"]
    url = f"{_BASE}/{project_id}/configuration"
    first = created.json()["configuration"]
    assert first["payload"]["schema_version"] == 1
    data = deepcopy(first["payload"]["data"])
    data["fleet"][0]["extensions"] = {"maintenance_tag": ["public", {"rack": 2, "active": False}]}
    data["origin"]["extensions"] = {"reference_label": "School survey"}
    updated = storage.client.put(url, json=data, headers={"If-Match": created.headers["etag"]})
    assert updated.status_code == 200, updated.text
    saved = updated.json()["configuration"]
    assert saved["payload"] == {"schema_version": 2, "data": data}
    assert storage.service.get_revision(project_id, "fleet-plan", 1) == first

    # A pre-v2 editor can still update a callsign if it forwards the complete snapshot.
    data["fleet"][0]["callsign"] = "Campus One"
    edited = storage.client.put(url, json=data, headers={"If-Match": updated.headers["etag"]})
    assert edited.status_code == 200
    current = edited.json()["configuration"]
    bundle = storage.client.get(f"{_BASE}/{project_id}/bundle")
    copy_id = str(uuid4())
    imported = storage.client.post(f"{_BASE}/imports/{copy_id}", content=bundle.content, headers=_ZIP)
    assert imported.status_code == 201, imported.text
    copy = storage.service.get_resource(copy_id, "fleet-plan")
    assert copy["payload"] == current["payload"] and copy["digest"] == current["digest"]

    del data["fleet"][0]["extensions"], data["origin"]["extensions"]
    before = _state(storage)
    for candidate in [data, dict(data, schema_version=1)]:
        response = storage.client.put(url, json=candidate, headers={"If-Match": edited.headers["etag"]})
        assert response.status_code == 422
    response = storage.client.put(url, json=dict(data, schema_version=2), headers={"If-Match": updated.headers["etag"]})
    assert response.status_code == 409
    assert _state(storage) == before
    response = storage.client.put(url, json=dict(data, schema_version=2), headers={"If-Match": edited.headers["etag"]})
    assert response.status_code == 200
    assert response.json()["configuration"]["payload"] == {"schema_version": 2, "data": data}


def test_extension_create_rejects_invalid_metadata_without_echo_or_partial_state(storage):
    config = _configuration()
    config["fleet"][0]["extensions"] = {"inspection": {"accessToken": "DO-NOT-EXPOSE"}}
    before = _state(storage)
    rejected = storage.client.post(_BASE, json=_creation(configuration=config))
    assert rejected.status_code == 422 and "DO-NOT-EXPOSE" not in rejected.text and "accessToken" not in rejected.text
    assert _state(storage) == before
    config["fleet"][0]["extensions"] = {"inspection": {"interval": 20}}
    response = _create(storage, configuration=config)
    assert response.json()["configuration"]["payload"]["schema_version"] == 2


def test_one_current_project_restore_and_rollback_fence_stale_editors(storage):
    url = _BASE + "/current"
    client = storage.client
    empty = client.get(url)
    assert empty.status_code == 200
    assert empty.json()["project"] is None and empty.json()["previous"] is None
    assert empty.json()["candidates"] == []
    assert empty.json()["etag"] == empty.headers["etag"]
    with_ids = []
    for name in ("Campus", "Survey"):
        with_ids.append(_create(storage, name=name).json()["project"]["project_id"])
    campus, survey = with_ids
    choose = lambda project, tag, **more: client.put(url, headers={"If-Match": tag},
                                                      json={"project_id": project, **more})
    initial = client.get(url)
    assert initial.json()["candidates"] == []  # New staged records are never offered as old workspaces.
    assert initial.headers["etag"] == empty.headers["etag"]
    assert client.put(url, json={"project_id": campus}).status_code == 428
    assert choose(campus, initial.headers["etag"], candidate_etag='"candidate:obsolete"').status_code == 409
    selected = choose(campus, initial.headers["etag"])
    assert selected.status_code == 200, selected.text
    station = selected.json()
    assert station["generation"] == 1 and station["candidates"] == [] and station["project"]["project_id"] == campus
    assert choose(survey, initial.headers["etag"]).status_code == 409
    same = choose(campus, station["etag"])
    assert same.json() == station
    campus_url = f"{_BASE}/{campus}/configuration"
    loaded = client.get(campus_url)
    draft = loaded.json()["configuration"]["payload"]["data"]
    draft["fleet"][0]["callsign"] = "Edited"
    updated = client.put(campus_url, headers={"If-Match": loaded.headers["etag"]}, json=draft)
    assert updated.status_code == 200, updated.text
    assert choose(survey, station["etag"]).status_code == 409
    switched = choose(survey, client.get(url).headers["etag"])
    assert switched.json()["generation"] == 2
    assert switched.json()["previous"]["project_id"] == campus
    assert client.put(campus_url, headers={"If-Match": updated.headers["etag"]}, json=draft).status_code == 409
    restored = choose(campus, switched.headers["etag"], candidate_etag=switched.json()["previous"]["etag"])
    assert restored.json()["generation"] == 3
    assert client.put(campus_url, headers={"If-Match": updated.headers["etag"]}, json=draft).status_code == 409
    assert client.get(campus_url).json()["configuration"] == updated.json()["configuration"]
    assert client.get(url).json() == restored.json()
    assert not _state(storage)["configuration_assignments"]
    assert len(storage.catalog.list_projects()) == 2


def test_normal_station_snapshot_preview_and_zip_review_leave_storage_intact(storage, tmp_path):
    source = tmp_path / "station"
    source.mkdir()
    storage.deps.BASE_DIR = source
    fleet = _configuration()["fleet"]
    (source / "config_sitl.json").write_text(json.dumps(fleet))
    (source / "swarm_sitl.json").write_text(json.dumps([]))
    before = _state(storage)
    client = storage.client
    base = _BASE + "/station"
    inventory = client.get(base + "/preview").json()
    params = {"snapshot_digest": inventory["snapshot_digest"]}
    reviewed = client.get(base + "/bundle", params=params)
    assert reviewed.status_code == 200
    missing = client.get(_BASE + "/current").json()
    preview = client.post(_BASE + "/import-preview", headers=_ZIP, content=reviewed.content)
    assert preview.status_code == 200, preview.text
    info = preview.json()
    assert info["candidate_etag"] == inventory["candidate_etag"]
    assert info["aircraft_count"] == 2 and info["swarm_count"] == 0
    assert info["name"] == "Station setup"
    assert _state(storage) == before
    old = source / "config_sitl.json"
    old.write_text(old.read_text() + " ")
    assert client.get(base + "/bundle", params=params).status_code == 409
    import_url = _BASE + "/imports/" + str(uuid4())
    headers = {**_ZIP, "If-Match": f'"bundle:{info["source_snapshot_digest"]}"'}
    assert client.post(import_url, headers={**_ZIP, "If-Match": '"stale"'}, content=reviewed.content).status_code == 409
    assert _state(storage) == before
    staged = client.post(import_url, headers=headers, content=reviewed.content)
    assert staged.status_code == 201
    assert client.get(import_url, headers={"If-Match": '"different"'}).status_code == 409
    assert client.get(import_url, headers=headers).json() == staged.json()
    assert client.get(_BASE + "/current").json()["project"] is None
    active = client.put(_BASE + "/current", headers={"If-Match": missing["etag"]},
                        json={"project_id": staged.json()["project"]["project_id"], "candidate_etag": info["candidate_etag"]})
    assert active.status_code == 200
    assert active.json()["project"]["project_id"] == staged.json()["project"]["project_id"]


def _make_active_station(source, fleet, swarm):
    path = source / "active.sqlite3"
    path.touch()
    build_staged_database(path, "sitl", fleet, swarm)
    return ActiveStationStore(path, "sitl")


def test_active_station_preview_uses_sqlite_and_packaged_origin_fallback(storage, tmp_path):
    configuration = _configuration()
    fleet, swarm, origin = (configuration[domain] for domain in ("fleet", "swarm", "origin"))
    fleet[0].update(marker_color="#abc", mavlink_port="14551", baudrate="57600",
                    extensions={"inspection": [False, 2, None]})
    source = tmp_path / "station"
    (source / "data").mkdir(parents=True)
    legacy = source / "config_sitl.json"
    legacy.write_text("[]")
    (source / "swarm_sitl.json").write_text("[]")
    origin_file = source / "data" / "origin.sitl.default.json"
    origin_file.write_text(json.dumps(origin | {"version": 2, "alt_source": "sitl_default"}))
    store = _make_active_station(source, fleet, swarm)
    (source / "data/origin.json").write_text(json.dumps(origin | {"version": 2, "lat": 88.0}))
    storage.deps.BASE_DIR = source
    storage.deps.active_station_store = Mock(return_value=store)
    client = _client(storage.deps)
    url = _BASE + "/station"
    options = {"include_custom_fields": "true"}
    before = _state(storage)
    database_before = store.path.read_bytes()

    blocked = client.get(url + "/preview").json()
    assert blocked["snapshot_digest"] is None and blocked["can_review_custom_fields"]
    assert "inspection" not in str(blocked)
    preview = client.get(url + "/preview", params=options).json()
    domains = {domain["domain"]: domain for domain in preview["domains"]}
    assert domains["fleet"]["sources"] == ["Active station SQLite (fleet)"]
    assert domains["fleet"]["reviewed_fields"] == ["inspection"]
    assert domains["swarm"]["sources"] == ["Active station SQLite (swarm)"]
    assert domains["swarm"]["count"] == 2
    assert domains["origin"]["sources"] == ["data/origin.sitl.default.json"]
    assert preview["snapshot_digest"]
    reviewed = options | {"snapshot_digest": preview["snapshot_digest"]}

    legacy.write_text("changed file ignored in active mode")
    bundle = client.get(url + "/bundle", params=reviewed)
    assert bundle.status_code == 200, bundle.text
    with ZipFile(BytesIO(bundle.content)) as archive:
        envelope = json.loads(archive.read("manifest.json"))["resources"][0]["payload"]
    assert envelope["schema_version"] == 2
    copied = envelope["data"]
    assert copied["fleet"][0]["extensions"] == {"inspection": [False, 2, None]}
    assert copied["fleet"][0]["color"] == "#aabbcc"
    assert copied["fleet"][0]["mavlink_port"] == 14551
    assert copied["fleet"][0]["baudrate"] == 57600
    assert copied["swarm"][1]["offset_z"] == 3.0
    assert copied["origin"]["alt_source"] == "sitl_default"
    assert store.path.read_bytes() == database_before

    fleet[0].update(mavlink_port=14551, baudrate=57600)
    store.write("fleet", fleet)
    assert client.get(url + "/bundle", params=reviewed).status_code == 409
    refreshed = client.get(url + "/preview", params=options).json()
    assert refreshed["snapshot_digest"] != preview["snapshot_digest"]
    assert refreshed["candidate_etag"] == preview["candidate_etag"]
    origin_file.write_text(origin_file.read_text() + " ")
    assert client.get(url + "/bundle", params=options | {"snapshot_digest": refreshed["snapshot_digest"]}).status_code == 409
    assert _state(storage) == before

    saved = _create(storage, configuration=copied).json()["project"]["project_id"]
    paths = SimpleNamespace(catalog=storage.catalog.path, assets=tmp_path / "assets", mode="sitl")
    storage.deps._project_service_provider = SimpleNamespace(paths=paths)
    compared = client.get(url + "/preview", params=options | {"project_id": saved})
    assert compared.status_code == 200, compared.text
    assert {domain["comparison"] for domain in compared.json()["domains"]} == {"same"}

    # Changing only the station origin invalidates the reviewed archive.
    reviewed = client.get(url + "/preview", params=options).json()
    override = {"lat": "0", "lon": 0.0, "version": 2, "alt": "112.0", "survey_lot": "B"}
    store.write_origin(override)
    assert client.get(url + "/bundle", params=options | {"snapshot_digest": reviewed["snapshot_digest"]}).status_code == 409
    fresh = client.get(url + "/preview", params=options).json()
    origin_domain = next(d for d in fresh["domains"] if d["domain"] == "origin")
    assert origin_domain["sources"] == ["Active station SQLite (origin)"]
    assert origin_domain["reviewed_fields"] == ["survey_lot"]
    downloaded = client.get(url + "/bundle", params=options | {"snapshot_digest": fresh["snapshot_digest"]})
    with ZipFile(BytesIO(downloaded.content)) as archive:
        origin_copy = json.loads(archive.read("manifest.json"))["resources"][0]["payload"]["data"]["origin"]
    assert origin_copy["alt"] == 112.0 and origin_copy["extensions"]["survey_lot"] == "B"
    assert origin_copy["alt_source"] == "manual"
    assert store.read_origin() == override


@pytest.mark.parametrize("failure", ["missing", "missing-table"])
def test_missing_or_unreadable_active_station_does_not_use_legacy_files(storage, tmp_path, failure):
    source = tmp_path / "station"
    source.mkdir()
    (source / "config_sitl.json").write_text(json.dumps(_configuration()["fleet"]))
    (source / "swarm_sitl.json").write_text("[]")
    storage.deps.BASE_DIR = source
    store = _make_active_station(source, [], [])
    storage.deps.active_station_store = Mock(return_value=store)
    client = _client(storage.deps)
    url = _BASE + "/station"

    viewer = _client(storage.deps, {"role": "viewer"})
    assert viewer.get(url + "/preview").status_code == 403
    storage.deps.active_station_store.assert_not_called()
    if failure == "missing":
        store.path.unlink()
    else:
        with closing(sqlite3.connect(store.path)) as connection, connection:
            connection.execute("DROP TABLE configuration")
    for endpoint, params in [("/preview", {}), ("/bundle", {"snapshot_digest": "0" * 64})]:
        result = client.get(url + endpoint, params=params)
        assert result.status_code == 503
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == {"detail": "Active station setup could not be read."}
    assert storage.deps.active_station_store.call_count == 2
    storage.deps.active_station_store.side_effect = OSError("private-db-path")
    assert client.get(url + "/preview").status_code == 503
    assert storage.deps.active_station_store.call_count == 3


@pytest.mark.parametrize("legacy_count", [0, 1, 2])
def test_v7_migration_preserves_and_only_selects_unambiguous_old_project(tmp_path, legacy_count):
    from src.project_data.workspace import read_workspace
    path = tmp_path / "test.sqlite3"
    catalog = ProjectCatalog(path)
    store = ProjectService(catalog, AssetStore(tmp_path / "assets"))
    ids = []
    for i in range(legacy_count):
        project_id = catalog.create_project("Previous " + str(i))["project_id"]
        ids.append(project_id)
        store.save_configuration(project_id, [], [], None, expected_revision=None, actor="fixture")
    catalog.close()
    with sqlite3.connect(path) as previous:
        previous.execute('ALTER TABLE configuration_assignments DROP COLUMN effective_configuration_digest')
        previous.execute("DROP TABLE station_trajectory_sessions")
        previous.execute("DROP TABLE station_trajectory")
        previous.execute("DROP TABLE station_hover")
        previous.execute("DROP TABLE station_skybrush_show")
        previous.execute("DROP TABLE station_custom_show")
        previous.execute("DROP TABLE receiver_settings_presets")
        previous.execute("DROP TABLE project_workspace_history")
        previous.execute("DROP TABLE project_workspace_legacy")
        previous.execute("DROP INDEX project_audit_sequence")
        previous.execute('ALTER TABLE configuration_assignments DROP COLUMN mission_source_digest')
        previous.execute("PRAGMA user_version=7")
        expected = previous.execute("SELECT * FROM revisions ORDER BY project_id").fetchall()
    catalog = ProjectCatalog(path)
    try:
        state = read_workspace(catalog)
        if legacy_count == 1:
            assert state["project"]["project_id"] == ids[0] and state["candidates"] == []
        else:
            assert state["project"] is None
            assert {p["project_id"] for p in state["candidates"]} == set(ids)
        with sqlite3.connect(path) as conn:
            assert conn.execute("SELECT * FROM revisions ORDER BY project_id").fetchall() == expected
            assert conn.execute("SELECT * FROM configuration_assignments").fetchall() == []
    finally:
        catalog.close()


def test_project_selection_rechecks_both_sides_after_archive_validation(storage, monkeypatch):
    """A second catalog connection can commit while a large backup is checked."""
    from src.project_data.workspace import choose_workspace, read_workspace

    first = _create(storage).json()["project"]["project_id"]
    second = _create(storage).json()["project"]["project_id"]
    tag = read_workspace(storage.catalog)["etag"]
    selected = choose_workspace(storage.service, first, expected_tag=tag, candidate_etag=None, actor="first")
    reader = ProjectCatalog(storage.catalog.path)
    try:
        concurrent = ProjectService(reader, storage.assets)
        verify = storage.service.snapshot

        def racing_snapshot(project_id):
            before = verify(project_id)
            assert project_id == second
            current = concurrent.get_resource(first, "fleet-plan")
            updated = current["payload"]["data"]
            updated["fleet"][0]["callsign"] = "From another tab"
            concurrent.save_configuration(first, **updated, expected_revision=current["revision"],
                                          expected_workspace_generation=selected["generation"], actor="second")
            return before

        monkeypatch.setattr(storage.service, "snapshot", racing_snapshot)
        with pytest.raises(RevisionConflict):
            choose_workspace(storage.service, second, expected_tag=selected["etag"], candidate_etag=None, actor="first")
        final = read_workspace(reader)
        assert final["project"]["project_id"] == first
        assert final["generation"] == selected["generation"] and final["etag"] != selected["etag"]
        assert final["previous"] is None
    finally:
        reader.close()


def test_new_workspace_requests_require_admin_and_an_empty_station_read_creates_no_store(storage):
    paths = [("get", "/current"), ("put", "/current"), ("get", "/station/preview"),
             ("get", "/station/bundle"), ("post", "/import-preview")]
    storage.deps.get_project_service.reset_mock()
    viewer = _client(storage.deps, {"role": "viewer"})
    for method, endpoint in paths:
        assert getattr(viewer, method)(_BASE + endpoint).status_code == 403
    storage.deps.get_project_service.assert_not_called()
    storage.deps.get_project_service.return_value = None
    status = storage.client.get(_BASE + "/current")
    assert status.status_code == 200
    assert status.json()["project"] is None and status.json()["candidates"] == []
    storage.deps.get_project_service.assert_called_once_with(create=False)


def test_former_workspace_retains_its_backup_and_rejects_edits_through_legacy_library(storage):
    client = storage.client
    old, new = [_create(storage).json()["project"]["project_id"] for _ in range(2)]
    url = _BASE + "/current"
    first_tag = client.get(url).headers["etag"]
    first = client.put(url, json={"project_id": old}, headers={"If-Match": first_tag})
    original_name_review = client.get(f"{_BASE}/{old}/review").headers["etag"]
    assert client.put(url, json={"project_id": new}, headers={"If-Match": first.headers["etag"]}).status_code == 200
    latest = client.get(f"{_BASE}/{old}/review").headers["etag"]
    assert latest != original_name_review
    assert client.patch(f"{_BASE}/{old}/name", json={"name":"Different name"}, headers={"If-Match":latest}).status_code == 409
    assert client.patch(f"{_BASE}/{old}/archive", json={"archived":True}, headers={"If-Match":latest}).status_code == 409
    assert client.get(f"{_BASE}/{old}/bundle").status_code == 200
    assert client.get(url).json()["previous"]["project_id"] == old


def test_first_use_on_empty_station_rechecks_absence_and_preserves_packaged_origin(storage, tmp_path):
    source = tmp_path / "empty-station"
    source.mkdir()
    (source / "data").mkdir()
    storage.deps.BASE_DIR = source
    origin = _configuration()["origin"] | {"version":2, "alt_source":"sitl_default"}
    (source / "data" / "origin.sitl.default.json").write_text(json.dumps(origin))
    url = _BASE + "/station"
    client = storage.client
    inventory = client.get(url + "/preview").json()
    assert inventory["snapshot_digest"]
    params = {"snapshot_digest": inventory["snapshot_digest"]}
    bundle = client.get(url + "/bundle", params=params)
    assert bundle.status_code == 200
    imported = client.post(_BASE + "/imports/" + str(uuid4()), headers=_ZIP, content=bundle.content)
    project_id = imported.json()["project"]["project_id"]
    saved = client.get(f"{_BASE}/{project_id}/configuration").json()["configuration"]["payload"]["data"]
    assert saved == {"fleet":[], "swarm":[], "origin":origin}
    # Even an empty file alters the reviewed source set.
    (source / "config_sitl.json").write_text("[]")
    assert client.get(url + "/bundle", params=params).status_code == 409
    (source / "config_sitl.json").write_text("{bad")
    assert not client.get(url + "/preview").json()["snapshot_digest"]


def test_confirmed_backup_content_cannot_be_replaced_by_legacy_save_before_first_setup(storage):
    client = storage.client
    source = _create(storage).json()["project"]["project_id"]
    archive = client.get(f"{_BASE}/{source}/bundle").content
    preview = client.post(_BASE + "/import-preview", headers=_ZIP, content=archive).json()
    staged_id = str(uuid4())
    staged_url = f"{_BASE}/imports/{staged_id}"
    assert client.post(staged_url, headers=_ZIP, content=archive).status_code == 201
    current = client.get(_BASE + "/current")
    def choose(candidate_tag):
        data = {"project_id": staged_id}
        if candidate_tag is not None:
            data["candidate_etag"] = candidate_tag
        return client.put(_BASE + "/current", headers={"If-Match": current.headers["etag"]}, json=data)
    assert choose(None).status_code == 428
    config_url = f"{_BASE}/{staged_id}/configuration"
    old = client.get(config_url)
    changed = old.json()["configuration"]["payload"]["data"]
    changed["fleet"][0]["callsign"] = "Changed elsewhere"
    assert client.put(config_url, headers={"If-Match": old.headers["etag"]}, json=changed).status_code == 200
    # Replay returns the original staging receipt, which alone cannot authorize recovery.
    assert client.post(staged_url, headers=_ZIP, content=archive).status_code == 201
    assert choose(preview["candidate_etag"]).status_code == 409
    assert client.get(_BASE + "/current").json()["project"] is None


_PRESET = _BASE + "/current/settings-preset"


def _select_project(client, project_id, **extra):
    workspace = client.get(_BASE + "/current")
    selected = client.put(_BASE + "/current", headers={"If-Match": workspace.headers["etag"]},
                          json={"project_id": project_id, **extra})
    assert selected.status_code == 200, selected.text
    return selected.json()


DOCS_PREF = "MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED"


def _preset_edit(view, entries):
    return {"project_id": view["project_id"], "expected_generation": view["workspace_generation"],
            "expected_revision": view["revision"], "profile": {**view["profile"], "entries": entries}}


def test_project_settings_preset_category_is_admin_only_and_idempotent(storage, monkeypatch):
    from mds_logging.constants import get_log_level
    from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, load_env_registry
    import logging

    client = storage.client
    guest = _client(storage.deps, context=None)
    assert guest.get(_PRESET).status_code == 403
    assert guest.put(_PRESET, json={}).status_code == 403
    missing = client.get(_PRESET)
    empty = {"kind": "mds-env-profile", "version": 1, "scope": "node", "entries": {}}
    assert missing.headers["cache-control"] == "no-store"
    assert missing.json()["project_id"] is None and missing.json()["profile"] == empty
    station = _create(storage, name="Logging A").json()["project"]["project_id"]
    assert client.put(_PRESET, json={**_preset_edit(missing.json(), {}), "project_id": station}).status_code == 409
    _select_project(client, station)
    initial = client.get(_PRESET).json()
    assert initial["project_name"] == "Logging A"
    fields = {field["name"]: field for field in initial["settings"]}
    definitions = load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    assert set(fields) == {entry.name for entry in definitions.list_entries(scope="node") if entry.project_portable}
    assert fields["MDS_LOG_LEVEL"]["domain"] == "logging" and fields[DOCS_PREF]["domain"] == "px4"
    assert fields["MDS_LOG_LEVEL"]["allowed_values"] == ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
    assert fields[DOCS_PREF]["title"] == "Online parameter descriptions"
    assert fields[DOCS_PREF]["value_type"] == "boolean" and fields[DOCS_PREF]["default"] == "true"
    assert fields[DOCS_PREF]["allowed_values"] == ["true", "false"]
    assert fields[DOCS_PREF]["params_attribute"] == "PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED"
    assert client.put(_PRESET, json=_preset_edit(initial, {})).json() == initial
    unchanged = storage.service.get_resource(station, "fleet-plan")
    monkeypatch.setenv("MDS_LOG_LEVEL", "INFO")
    saved = client.put(_PRESET, json=_preset_edit(initial, {"MDS_LOG_LEVEL": "critical"}))
    assert saved.status_code == 200 and saved.json()["revision"] == 1
    assert get_log_level() == "INFO"
    # Confirm the existing native logging consumer also recognizes this portable spelling.
    with monkeypatch.context() as native:
        native.setenv("MDS_LOG_LEVEL", saved.json()["profile"]["entries"]["MDS_LOG_LEVEL"])
        assert getattr(logging, get_log_level()) == logging.CRITICAL
    replay = _preset_edit(saved.json(), {"MDS_LOG_LEVEL": "CRITICAL"})
    assert client.put(_PRESET, json=replay).json() == saved.json()
    assert client.put(_PRESET, json=_preset_edit(initial, {})).status_code == 409
    cleared = client.put(_PRESET, json=_preset_edit(saved.json(), {})).json()
    assert cleared["revision"] == 2 and cleared["profile"] == empty
    assert storage.service.get_resource(station, "fleet-plan") == unchanged
    assert get_log_level() == "INFO"


def test_related_swarm_preset_error_is_actionable_without_echoing_supplied_values(storage):
    client = storage.client
    project = _create(storage).json()['project']['project_id']
    _select_project(client, project)
    view = client.get(_PRESET).json()
    field = next(row for row in view['settings'] if row['name'] == 'MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC')
    assert field['ui_visibility'] == 'advanced'
    entries = {'MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC': 12}
    result = client.put(_PRESET, json=_preset_edit(view, entries))
    assert result.status_code == 422
    assert result.json()['detail']['settings_errors'] == ['Stable recovery time must be shorter than the election wait']
    assert '12' not in result.text
    assert client.get(_PRESET).json() == view
    entries['MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC'] = 15
    # Resolving the election relationship must still respect the independent
    # requirement that Hold + recovery stability fit inside automatic rejoin.
    rejected = client.put(_PRESET, json=_preset_edit(view, entries))
    assert rejected.status_code == 422
    assert rejected.json()['detail']['settings_errors'] == [
        'Auto-rejoin maximum age must exceed leader Hold age plus stable recovery time']
    assert client.get(_PRESET).json() == view
    entries['MDS_SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC'] = 20
    saved = client.put(_PRESET, json=_preset_edit(view, entries))
    assert saved.status_code == 200
    assert saved.json()['profile']['entries']['MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC'] == '15.0'


def test_project_settings_rejects_unsafe_or_unreviewed_fields_without_echo(storage):
    client = storage.client
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    view = client.get(_PRESET).json()
    body = _preset_edit(view, {"MDS_LOG_LEVEL": "WARNING"})
    for patch in (
        {"entries": {"MDS_LOG_LEVEL": "WARNING", "MDS_GCS_API_TOKEN": "private-sentinel"}},
        {"entries": {"MDS_LOG_MAX_SIZE_MB": "100"}}, {"entries": {"MDS_HW_ID": "1"}},
        {"entries": {"MDS_LOG_LEVEL": "verbose"}}, {"entries": {"MDS_LOG_LEVEL": 3}},
        {"entries": {DOCS_PREF: "maybe"}}, {"entries": {DOCS_PREF: None}},
        {"entries": {DOCS_PREF: {"credential": "private-sentinel"}}},
        {"entries": {"MDS_PX4_PARAMETER_METADATA_CACHE_DIR": "private-sentinel"}},
        {"entries": {"MDS_LOG_LEVEL": None}}, {"scope": "gcs"}, {"version": True}, {"version": 2},
        {"hw_id": "private-sentinel"}, {"exported_at": "private-sentinel"}, {"kind": "unknown"},
    ):
        result = client.put(_PRESET, json={**body, "profile": {**body["profile"], **patch}})
        assert result.status_code == 422 and "private-sentinel" not in result.text
    assert client.put(_PRESET, json={**body, "secret": "private-sentinel"}).status_code == 422
    assert client.get(_PRESET).json() == view


def test_portable_profile_retains_explicit_false_and_accepts_prior_one_field_file(storage, monkeypatch):
    client = storage.client
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    initial = client.get(_PRESET).json()
    # Host registry overrides cannot widen or redefine the portable file format.
    monkeypatch.setenv("MDS_ENV_REGISTRY_FILE", "/nonexistent-station-registry")
    both = client.put(_PRESET, json=_preset_edit(initial, {"MDS_LOG_LEVEL": "warning", DOCS_PREF: False})).json()
    assert both["profile"]["entries"] == {"MDS_LOG_LEVEL": "WARNING", DOCS_PREF: "false"}
    assert client.put(_PRESET, json=_preset_edit(both, {"MDS_LOG_LEVEL": "WARNING", DOCS_PREF: 0})).json() == both
    # PUT represents the final reviewed selection. Old files still carry just their explicit severity.
    severity_only = client.put(_PRESET, json=_preset_edit(both, {"MDS_LOG_LEVEL": "WARNING"})).json()
    assert severity_only["revision"] == both["revision"] + 1
    assert severity_only["profile"]["entries"] == {"MDS_LOG_LEVEL": "WARNING"}
    explicit_default = client.put(_PRESET, json=_preset_edit(severity_only, {DOCS_PREF: True})).json()
    assert explicit_default["profile"]["entries"] == {DOCS_PREF: "true"}
    assert client.get(_PRESET).json() == explicit_default


def test_portable_settings_preset_concurrent_and_cross_project_guards(storage):
    from concurrent.futures import ThreadPoolExecutor

    client = storage.client
    a = _create(storage, name="A").json()["project"]["project_id"]
    b = _create(storage, name="B").json()["project"]["project_id"]
    _select_project(client, a)
    view = client.get(_PRESET).json()
    with closing(ProjectCatalog(storage.catalog.path)) as other:
        second_service = ProjectService(other, storage.assets)
        second_client = _client(SimpleNamespace(get_project_service=lambda **kwargs: second_service, project_mode="sitl"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(c.put, _PRESET, json=_preset_edit(view, {"MDS_LOG_LEVEL": severity}))
                     for c, severity in ((client, "DEBUG"), (second_client, "WARNING"))]
            assert sorted(call.result().status_code for call in calls) == [200, 409]
    latest = client.get(_PRESET).json()
    _select_project(client, b)
    assert client.put(_PRESET, json=_preset_edit(latest, {})).status_code == 409
    assert client.get(_PRESET).json()["revision"] == 0
    _select_project(client, a)
    assert client.put(_PRESET, json=_preset_edit(latest, {})).status_code == 409
    assert client.get(_PRESET).json()["profile"] == latest["profile"]


def test_portable_settings_full_backup_restore_preserves_other_project_and_category(storage):
    client = storage.client
    a = _create(storage, name="A").json()["project"]["project_id"]
    b = _create(storage, name="B").json()["project"]["project_id"]
    _select_project(client, a)
    saved_a = client.put(_PRESET, json=_preset_edit(client.get(_PRESET).json(), {"MDS_LOG_LEVEL": "WARNING"})).json()
    assert saved_a["revision"] == 1
    archive = client.get(f"{_BASE}/{a}/bundle").content
    empty_archive = client.get(f"{_BASE}/{b}/bundle").content
    _select_project(client, b)
    saved_b = client.put(_PRESET, json=_preset_edit(client.get(_PRESET).json(), {"MDS_LOG_LEVEL": "INFO"})).json()

    def restore(backup, count):
        preview = client.post(_BASE + "/import-preview", headers=_ZIP, content=backup)
        assert preview.status_code == 200
        details = preview.json()
        assert details.get("settings_preset") == ({"override_count": count} if count is not None else None)
        staged = client.post(_BASE + "/imports/" + str(uuid4()), content=backup,
                             headers={**_ZIP, "If-Match": f'"bundle:{details["source_snapshot_digest"]}"'})
        assert staged.status_code == 201
        clone = staged.json()["project"]["project_id"]
        _select_project(client, clone, candidate_etag=details["candidate_etag"])
        return clone, client.get(_PRESET).json()

    clone, restored = restore(archive, 1)
    assert clone not in (a, b)
    assert restored["profile"] == saved_a["profile"] and restored["revision"] == saved_a["revision"]
    assert storage.service.get_resource(clone, "fleet-plan")["payload"] == storage.service.get_resource(a, "fleet-plan")["payload"]
    both = client.put(_PRESET, json=_preset_edit(restored, {**restored["profile"]["entries"], DOCS_PREF: False})).json()
    two_field_clone, restored_both = restore(client.get(f"{_BASE}/{clone}/bundle").content, 2)
    assert restored_both["profile"]["entries"] == {"MDS_LOG_LEVEL": "WARNING", DOCS_PREF: "false"}
    assert restored_both["revision"] == both["revision"]
    cleared = client.put(_PRESET, json=_preset_edit(restored_both, {})).json()
    _, restored_clear = restore(client.get(f"{_BASE}/{two_field_clone}/bundle").content, 0)
    assert restored_clear["profile"] == cleared["profile"] and restored_clear["revision"] == cleared["revision"]
    _, older = restore(empty_archive, None)
    assert older["revision"] == 0 and older["profile"]["entries"] == {}
    station_preset = client.get(_PRESET + "?scope=gcs").json()
    assert station_preset["revision"] == 0 and station_preset["profile"]["entries"] == {}
    _select_project(client, b)
    assert client.get(_PRESET).json()["profile"] == saved_b["profile"]


def test_portable_settings_resource_rejects_foreign_graph_metadata(storage):
    from src.project_data.settings_preset import empty_settings_preset

    data = empty_settings_preset()
    service = storage.service
    for resource_id, assets in ((str(uuid4()), []), ("default", ["0" * 64])):
        with pytest.raises(ValueError):
            service.validate_resource_assets("settings-preset", data, assets, resource_id=resource_id)
    with pytest.raises(ValueError):
        service.validate_resource_references("settings-preset", [{"domain": "unreviewed"}])


def test_ulog_retention_is_a_bounded_project_preference(storage):
    client = storage.client
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    view = client.get(_PRESET).json()
    key = "MDS_ULOG_DOWNLOAD_MAX_JOBS"
    duration = "MDS_ULOG_DOWNLOAD_JOB_TTL_SEC"
    field = next(field for field in view["settings"] if field["name"] == key)
    assert (field["default"], field["minimum"], field["group_label"]) == ("8", 1, "Logging")
    for invalid in (0, -1, 1.5, True):
        assert client.put(_PRESET, json=_preset_edit(view, {key: invalid})).status_code == 422
    for invalid in (0, -1, "nan", True):
        assert client.put(_PRESET, json=_preset_edit(view, {duration: invalid})).status_code == 422
    response = client.put(_PRESET, json=_preset_edit(view, {key: 1, duration: 900.5}))
    assert response.status_code == 200 and response.json()["profile"]["entries"] == {key: "1", duration: "900.5"}
    assert client.get(_PRESET).json() == response.json()


def test_preset_backup_preview_rejects_rehashed_untrusted_settings_domain(storage):
    from src.project_data.contracts import content_digest

    client = storage.client
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    good = client.put(_PRESET, json=_preset_edit(client.get(_PRESET).json(), {"MDS_LOG_LEVEL": "ERROR"})).json()
    archive = client.get(f"{_BASE}/{project}/bundle").content
    with ZipFile(BytesIO(archive)) as source:
        original = json.loads(source.read("manifest.json"))
    for named in (False, True):
        manifest = deepcopy(original)
        record = next(row for row in manifest["resources"] if row["domain"] == "settings-preset")
        if named:
            bogus_id = str(uuid4())
            record["resource_id"] = bogus_id
            next(head for head in manifest["heads"] if head["domain"] == record["domain"])["resource_id"] = bogus_id
        else:
            record["payload"]["data"]["entries"]["MDS_GCS_API_TOKEN"] = "private-sentinel"
            record["digest"] = content_digest(record["payload"], (), ())
        replacement = BytesIO()
        with ZipFile(replacement, "w") as writer:
            writer.writestr("manifest.json", json.dumps(manifest))
        before = _state(storage)
        response = client.post(_BASE + "/import-preview", headers=_ZIP, content=replacement.getvalue())
        assert response.status_code == 422 and "private-sentinel" not in response.text
        assert _state(storage) == before
    assert client.get(_PRESET).json() == good


def test_preset_save_rolls_back_if_it_would_make_project_unexportable(storage, monkeypatch):
    from src.project_data import bundles

    client = storage.client
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    monkeypatch.setattr(bundles, "MAX_RESOURCES", 1)  # Existing fleet-plan uses the available slot.
    view = client.get(_PRESET).json()
    assert client.put(_PRESET, json=_preset_edit(view, {"MDS_LOG_LEVEL": "INFO"})).status_code == 413
    assert client.get(_PRESET).json() == view
    assert client.get(f"{_BASE}/{project}/bundle").status_code == 200


def test_gcs_preset_scope_save_restore_and_startup_read(storage):
    from src.project_data.settings_preset import current_gcs_overrides

    key = "MDS_GCS_GIT_STATUS_POLL_INTERVAL_SEC"
    running = {key: "10"}
    storage.deps.background_services = SimpleNamespace(gcs_settings={**running, "MDS_GCS_API_TOKEN": "private-sentinel"})
    client = storage.client
    url = _PRESET + "?scope=gcs"
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    node = client.get(_PRESET).json()
    initial = client.get(url).json()
    assert initial["profile"] == {"kind": "mds-env-profile", "version": 2, "scope": "gcs", "entries": {}}
    setting_names = [row["name"] for row in initial["settings"]]
    assert key in setting_names
    interval_setting = next(row for row in initial["settings"] if row["name"] == key)
    assert interval_setting["maximum"] == 86400
    assert initial["running_entries"] == running
    assert current_gcs_overrides(storage.service) == {}
    saved_node = client.put(_PRESET, json=_preset_edit(node, {"MDS_LOG_LEVEL": "WARNING"})).json()
    edit = _preset_edit(initial, {key: 30})
    assert client.put(_PRESET, json=edit).status_code == 422
    for bad in ({"MDS_LOG_LEVEL": "WARNING"}, {key: 0}, {key: 86401}, {key: False}):
        assert client.put(url, json=_preset_edit(initial, bad)).status_code == 422
    saved = client.put(url, json=edit)
    assert saved.status_code == 200, saved.text
    assert saved.json()["profile"]["entries"] == {key: "30"}
    assert saved.json()["running_entries"] == running
    assert current_gcs_overrides(storage.service) == {key: "30"}
    assert client.put(url, json=edit).status_code == 409
    assert client.get(_PRESET).json() == saved_node

    archive = client.get(f"{_BASE}/{project}/bundle").content
    preview = client.post(_BASE + "/import-preview", headers=_ZIP, content=archive)
    assert preview.status_code == 200, preview.text
    details = preview.json()
    assert details["settings_preset"] == {"override_count": 1, "gcs_override_count": 1}
    staged = client.post(_BASE + "/imports/" + str(uuid4()), content=archive,
                         headers={**_ZIP, "If-Match": f'"bundle:{details["source_snapshot_digest"]}"'})
    assert staged.status_code == 201, staged.text
    _select_project(client, staged.json()["project"]["project_id"], candidate_etag=details["candidate_etag"])
    assert client.get(url).json()["profile"] == saved.json()["profile"]
    assert client.get(_PRESET).json()["profile"] == saved_node["profile"]
    assert client.put(url, json=_preset_edit(saved.json(), {})).status_code == 409
    restored = client.get(url).json()
    default = next(row["default"] for row in restored["settings"] if row["name"] == key)
    explicit = client.put(url, json=_preset_edit(restored, {key: default})).json()
    assert current_gcs_overrides(storage.service) == {key: default}
    assert client.put(url, json=_preset_edit(explicit, {})).status_code == 200
    assert current_gcs_overrides(storage.service) == {}


def test_all_gcs_transport_preferences_keep_inherited_readback_and_round_trip_in_bundle(storage):
    from src.settings.gcs_preferences import resolve_gcs_settings

    key = "MDS_GCS_FLEET_RPC_CONCURRENCY"
    running = resolve_gcs_settings(SimpleNamespace(GCS_FLEET_RPC_CONCURRENCY=12), {})
    storage.deps.background_services = SimpleNamespace(
        gcs_settings=running.values, gcs_inherited_settings=running.inherited,
    )
    client = storage.client
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    url = _PRESET + "?scope=gcs"
    view = client.get(url).json()
    field = next(row for row in view["settings"] if row["name"] == key)
    assert (field["default"], field["inherited_value"], view["running_entries"][key]) == ("48", "12", "12")
    values = {row["name"]: row["default"] for row in view["settings"]}
    values.update({key: "3", "MDS_GCS_TELEMETRY_POLL_INTERVAL_SEC": "0.25",
                   "MDS_GCS_COMMAND_SUBMISSION_SHUTDOWN_GRACE_SEC": "0"})
    saved = client.put(url, json=_preset_edit(view, values))
    assert saved.status_code == 200, saved.text
    assert saved.json()["running_entries"] == running.values
    assert saved.json()["profile"]["entries"][key] == "3"
    # The same release validator forbids a value the worker would clamp.
    bad = client.put(url, json=_preset_edit(saved.json(), {**values, "MDS_GCS_TELEMETRY_POLL_INTERVAL_SEC": "0.001"}))
    assert bad.status_code == 422
    assert client.get(url).json() == saved.json()

    archive = client.get(f"{_BASE}/{project}/bundle").content
    preview = client.post(_BASE + "/import-preview", headers=_ZIP, content=archive)
    assert preview.status_code == 200, preview.text
    details = preview.json()
    assert details["settings_preset"]["gcs_override_count"] == len(values)
    staged = client.post(_BASE + "/imports/" + str(uuid4()), content=archive,
                         headers={**_ZIP, "If-Match": f'"bundle:{details["source_snapshot_digest"]}"'})
    assert staged.status_code == 201, staged.text
    _select_project(client, staged.json()["project"]["project_id"], candidate_etag=details["candidate_etag"])
    restored = client.get(url).json()
    assert restored["profile"] == saved.json()["profile"]
    assert restored["running_entries"] == running.values
    assert resolve_gcs_settings(SimpleNamespace(), restored["profile"]["entries"]).params.GCS_FLEET_RPC_CONCURRENCY == 3


def test_all_precision_preferences_round_trip_in_bundle_and_invalid_relationship_keeps_revision(storage):
    client = storage.client
    project = _create(storage).json()['project']['project_id']
    _select_project(client, project)
    view = client.get(_PRESET).json()
    values = {row['name']: row['default'] for row in view['settings'] if row['domain'] == 'precision_move'}
    assert len(values) == 17
    values.update(MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS='1.8', MDS_PRECISION_MOVE_MAX_SPEED_MPS='6',
                  MDS_PRECISION_MOVE_DEFAULT_TIMEOUT_SEC='40', MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN='0')
    saved = client.put(_PRESET, json=_preset_edit(view, values))
    assert saved.status_code == 200, saved.text
    bad = client.put(_PRESET, json=_preset_edit(saved.json(), {**values, 'MDS_PRECISION_MOVE_MAX_SPEED_MPS': '1'}))
    assert bad.status_code == 422 and 'default speed' in str(bad.json()['detail']['settings_errors'])
    assert client.get(_PRESET).json() == saved.json()
    archive = client.get(f'{_BASE}/{project}/bundle').content
    preview = client.post(_BASE + '/import-preview', headers=_ZIP, content=archive)
    assert preview.status_code == 200, preview.text
    details = preview.json()
    staged = client.post(_BASE + '/imports/' + str(uuid4()), content=archive,
                         headers={**_ZIP, 'If-Match': f'"bundle:{details["source_snapshot_digest"]}"'})
    assert staged.status_code == 201, staged.text
    _select_project(client, staged.json()['project']['project_id'], candidate_etag=details['candidate_etag'])
    restored = client.get(_PRESET).json()
    assert restored['profile'] == saved.json()['profile']
    assert restored['profile']['entries']['MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN'] == '0.0'


def test_show_preferences_survive_project_backup_restore_and_invalid_write(storage):
    client = storage.client
    project = _create(storage).json()['project']['project_id']
    _select_project(client, project)
    view = client.get(_PRESET).json()
    fields = {item['name']: item for item in view['settings'] if item['domain'] == 'drone_show'}
    assert set(fields) == {'MDS_SHOW_INITIAL_POSITION_CORRECTION', 'MDS_SHOW_INITIAL_CLIMB_MODE'}
    values = {'MDS_SHOW_INITIAL_POSITION_CORRECTION': 'false', 'MDS_SHOW_INITIAL_CLIMB_MODE': 'LOCAL_NED'}
    saved = client.put(_PRESET, json=_preset_edit(view, values))
    assert saved.status_code == 200, saved.text
    bad = client.put(_PRESET, json=_preset_edit(saved.json(), {**values, 'MDS_SHOW_INITIAL_CLIMB_MODE': 'GLOBAL'}))
    assert bad.status_code == 422 and client.get(_PRESET).json() == saved.json()
    archive = client.get(f'{_BASE}/{project}/bundle').content
    preview = client.post(_BASE + '/import-preview', headers=_ZIP, content=archive)
    assert preview.status_code == 200, preview.text
    details = preview.json()
    staged = client.post(_BASE + '/imports/' + str(uuid4()), content=archive,
                         headers={**_ZIP, 'If-Match': f'"bundle:{details["source_snapshot_digest"]}"'})
    assert staged.status_code == 201, staged.text
    _select_project(client, staged.json()['project']['project_id'], candidate_etag=details['candidate_etag'])
    assert client.get(_PRESET).json()['profile'] == saved.json()['profile']


def test_enrolled_receiver_staging_and_reviewed_dispatch(storage, monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import httpx
    from api_routes import management
    from fleet_candidates import FleetCandidateRegistry
    from schemas import FleetCandidateAnnounceRequest, FleetCandidateRecoverRequest

    client = storage.client
    deps = storage.deps
    client.app.include_router(management.create_management_router(deps))
    receiver = {"hw_id": "1", "node_uuid": "station-local-fixture-id", "runtime_mode": "sitl", "candidate_id": "enrolled-1"}
    record = dict(receiver, registration_state="accepted", first_seen=1, last_seen=1)
    registry_path = tmp_path / "candidates.json"
    registry_path.write_text(json.dumps({"version": 1, "candidates": [record]}))
    deps.fleet_candidate_registry = FleetCandidateRegistry(str(registry_path), str(tmp_path / "events.jsonl"))
    candidates = deps.fleet_candidate_registry._candidates
    fleet = [{"hw_id": 1, "pos_id": 1, "ip": "192.0.2.1"}]
    deps.load_config = lambda: fleet
    url = _PRESET + "/receiver/1"
    proxy = "/api/v1/system/env/fleet/nodes/1"
    guest = _client(deps, context=None)
    guest.app.include_router(management.create_management_router(deps))
    assert guest.get(url).status_code == 403
    assert guest.put(url, json={}).status_code == 403
    assert guest.delete(url).status_code == 403
    project = _create(storage).json()["project"]["project_id"]
    _select_project(client, project)
    key = "MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"
    preset = client.put(_PRESET, json=_preset_edit(client.get(_PRESET).json(), {key: "6", DOCS_PREF: "false"})).json()
    view = client.get(url).json()
    assert view["receiver"] == receiver and view["staged"] is None
    stage = dict(project_id=project, receiver=receiver, expected_generation=view["workspace_generation"],
                 expected_revision=1, expected_stage_id=None)
    assert client.put(url, json=dict(stage, receiver=receiver | {"host": "other"})).status_code == 422
    with closing(ProjectCatalog(storage.catalog.path)) as second:
        other = _client(SimpleNamespace(**(vars(deps) | {"get_project_service": lambda **kw: ProjectService(second, storage.assets)})))
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(c.put, url, json=stage) for c in (client, other)]
            assert sorted(call.result().status_code for call in calls) == [200, 409]
        staged = other.get(url).json()["staged"]
        assert other.put(url, json=dict(stage, expected_stage_id=staged["stage_id"])).json()["staged"] == staged
    with closing(ProjectCatalog(storage.catalog.path)) as reopened:
        restarted = _client(SimpleNamespace(**(vars(deps) | {"get_project_service": lambda **kw: ProjectService(reopened, storage.assets)})))
        assert restarted.get(url).json()["staged"] == staged
    with ZipFile(BytesIO(client.get(f"{_BASE}/{project}/bundle").content)) as archive:
        assert all(staged["stage_id"].encode() not in archive.read(n) and receiver["node_uuid"].encode() not in archive.read(n)
                   for n in archive.namelist())
    calls = []
    late_reply = threading.Event()
    release_reply = threading.Event()

    expected_host, expected_uuid = fleet[0]["ip"], receiver["node_uuid"]

    def native(request):
        body = json.loads(request.content)
        assert str(request.url.host) == expected_host
        assert body["expected_identity"] == {"node_uuid": expected_uuid, "runtime_mode": "sitl"}
        assert "staged_preset" not in body
        calls.append(body)
        if len(calls) == 3:
            late_reply.set()
            assert release_reply.wait(5)
        return httpx.Response(200, json=dict(success=True, dry_run=body["dry_run"], config_path="/local.env",
            restart_required=True, hw_id="1", revision="baseline", **body["expected_identity"],
            changes=[dict(name=key, before="4", before_present=True, after=body["updates"][key])]))

    transport = httpx.MockTransport(native)
    monkeypatch.setattr(management, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs), RequestError=httpx.RequestError))
    body = dict(expected_hw_id="1", expected_revision="baseline", updates={key: "6"}, staged_preset=staged)
    assert guest.patch(proxy, json=body).status_code == 403
    for changes in ({key: "7"}, {key: 6}, {"MDS_HW_ID": "1"}, {}):
        assert client.patch(proxy, json=dict(body, updates=changes)).status_code == 409
    assert not calls
    assert client.patch(proxy, json=dict(body, dry_run=True)).status_code == 200
    assert len(calls) == 1
    assert client.put(_PRESET, json=_preset_edit(preset, {key: "8"})).status_code == 200
    assert client.patch(proxy, json=body).status_code == 409
    stage.update(expected_revision=2, expected_stage_id=staged["stage_id"])
    latest = client.put(url, json=stage).json()["staged"]
    body["updates"] = {key: "8"}
    assert client.patch(proxy, json=body).status_code == 409
    body["staged_preset"] = latest
    assert client.patch(proxy, json=body).status_code == 200
    assert client.get(url).json()["staged"] == latest
    candidates["cloned"] = dict(record, candidate_id="cloned", hw_id="2", registration_state="conflict")
    assert client.get(url).status_code == 409
    assert client.patch(proxy, json=body).status_code == 409
    del candidates["cloned"]
    # A reply delayed in transit cannot block or clear a newer station assignment.
    with ThreadPoolExecutor(max_workers=1) as pool:
        in_flight = pool.submit(client.patch, proxy, json=body)
        try:
            assert late_reply.wait(5)
            preset = client.get(_PRESET).json()
            assert client.put(_PRESET, json=_preset_edit(preset, {key: "10"})).status_code == 200
            stage.update(expected_revision=3, expected_stage_id=latest["stage_id"])
            newest = client.put(url, json=stage).json()["staged"]
        finally:
            release_reply.set()
        assert in_flight.result().status_code == 200
    assert client.get(url).json()["staged"] == newest
    body.update(staged_preset=newest, updates={key: "10"})
    assert client.delete(url).status_code == 428
    assert client.delete(url, headers={"If-Match": f'"{latest["stage_id"]}"'}).status_code == 409
    assert client.get(url).json()["staged"] == newest
    cleared = client.delete(url, headers={"If-Match": f'"{newest["stage_id"]}"'})
    assert cleared.status_code == 200 and cleared.json()["staged"] is None
    assert client.patch(proxy, json=body).status_code == 409
    with closing(ProjectCatalog(storage.catalog.path)) as reopened:
        restarted = _client(SimpleNamespace(**(vars(deps) | {"get_project_service": lambda **kw: ProjectService(reopened, storage.assets)})))
        assert restarted.get(url).json()["staged"] is None
    restaged = client.put(url, json=dict(stage, expected_stage_id=None)).json()["staged"]
    assert restaged["stage_id"] != newest["stage_id"]
    body["staged_preset"] = restaged
    expected_host, expected_uuid = "192.0.2.12", "reinstalled-companion"
    registry = deps.fleet_candidate_registry
    reinstalled = registry.announce_candidate(FleetCandidateAnnounceRequest(
        runtime_mode="sitl", hw_id="1", node_uuid=expected_uuid, primary_control_ip=expected_host,
    ), load_config=deps.load_config)

    def save_fleet(updated):
        fleet[:] = updated

    registry.recover_candidate(reinstalled.candidate_id, FleetCandidateRecoverRequest(ip=expected_host),
                               load_config=deps.load_config, save_config=save_fleet,
                               validate_and_process_config=lambda rows: {"updated_config": rows})
    recovered = client.get(url).json()
    assert recovered["receiver"]["node_uuid"] == expected_uuid and recovered["staged"] is None
    assert client.patch(proxy, json=body).status_code == 409
    assert client.put(url, json=dict(stage, expected_stage_id=None)).status_code == 409
    stage.update(receiver=recovered["receiver"], expected_stage_id=None)
    body["staged_preset"] = client.put(url, json=stage).json()["staged"]
    assert client.patch(proxy, json=body).status_code == 200
    other_project = _create(storage).json()["project"]["project_id"]
    _select_project(client, other_project)
    _select_project(client, project)
    assert client.patch(proxy, json=body).status_code == 409
    assert len(calls) == 4


def test_px4_access_preferences_survive_full_project_transfer(storage):
    from tests.test_px4_access_settings import FIELDS
    client = storage.client
    project = _create(storage).json()['project']['project_id']
    _select_project(client, project)
    view = client.get(_PRESET).json()
    values = {'MDS_PX4_PARAMETER_' + suffix: proposed for suffix, (_, proposed) in FIELDS.items()}
    saved = client.put(_PRESET, json=_preset_edit(view, values))
    assert saved.status_code == 200, saved.text
    bad = client.put(_PRESET, json=_preset_edit(saved.json(), {**values, 'MDS_PX4_PARAMETER_METADATA_FETCH_TIMEOUT_SEC': 0.49}))
    assert bad.status_code == 422
    assert client.get(_PRESET).json() == saved.json()
    backup = client.get(f'{_BASE}/{project}/bundle').content
    details = client.post(_BASE + '/import-preview', headers=_ZIP, content=backup).json()
    clone = client.post(_BASE + '/imports/' + str(uuid4()), content=backup,
                        headers={**_ZIP, 'If-Match': f'"bundle:{details["source_snapshot_digest"]}"'})
    assert clone.status_code == 201, clone.text
    _select_project(client, clone.json()['project']['project_id'], candidate_etag=details['candidate_etag'])
    assert client.get(_PRESET).json()['profile'] == saved.json()['profile']


def test_read_only_mode_comparison_does_not_create_or_switch_projects(storage, tmp_path):
    from src.project_data.paths import ProjectPaths
    root = tmp_path / 'comparison'
    current = ProjectPaths(root, 'sitl')
    storage.deps._project_service_provider = SimpleNamespace(paths=current)
    route = f'{_PRESET}/comparison'
    assert _client(storage.deps, context=None).get(f'{route}/real').status_code == 403
    assert storage.client.get(f'{route}/real').json() is None
    assert not root.exists()
    current.initialize()
    catalog = ProjectCatalog(current.catalog)
    try:
        service = ProjectService(catalog, AssetStore(current.assets))
        storage.deps.get_project_service.return_value = service
        pid = _create(storage, name='Synthetic SITL project').json()['project']['project_id']
        _select_project(storage.client, pid)
        before = current.catalog.read_bytes()
        receipt = storage.client.get(f'{route}/sitl?scope=gcs')
        assert receipt.status_code == 200 and receipt.json()['project_id'] == pid
        assert receipt.json()['running_entries'] == {}
        assert current.catalog.read_bytes() == before and not (root / 'real').exists()
        assert storage.client.get(f'{route}/other').status_code == 422
    finally:
        catalog.close()


def test_defaults_reference_survives_reviewed_catalog_bundle_transfer(storage, tmp_path, monkeypatch):
    from src.settings.defaults_history import shipped_reference
    src = shipped_reference('a' * 40)
    storage.deps.Params = SimpleNamespace(GCS_COMMAND_STATE_DIR=str(tmp_path))
    storage.deps.BASE_DIR = Path(__file__).resolve().parents[1]
    from station_software_update import StationSoftwareUpdates
    monkeypatch.setattr(StationSoftwareUpdates, 'defaults_references', lambda self: (None, src))
    project = _create(storage).json()['project']['project_id']
    _select_project(storage.client, project)
    original = storage.client.get(_PRESET).json()
    saved = storage.client.put(_PRESET, json=_preset_edit(original, {'MDS_LOG_LEVEL': 'INFO'}))
    assert saved.status_code == 200, saved.text
    profile = saved.json()['profile']
    ref = profile['defaults_reference']
    assert ref['source_commit'] == 'a' * 40 and 'MDS_LOG_LEVEL' in ref['fields']
    archive = storage.client.get(f'{_BASE}/{project}/bundle').content
    from src.settings import defaults_history
    from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, load_env_registry
    shipped = json.loads(DEFAULT_ENV_REGISTRY_PATH.read_text())
    next(e for e in shipped['entries'] if e['name'] == 'MDS_LOG_LEVEL')['default'] = 'WARNING'
    other_path = tmp_path / 'destination-registry.json'
    other_path.write_text(json.dumps(shipped))
    other = load_env_registry(other_path)
    dest = shipped_reference('b' * 40, registry=other)
    monkeypatch.setattr(defaults_history, 'load_env_registry', lambda path: other)
    monkeypatch.setattr(StationSoftwareUpdates, 'defaults_references', lambda self: (None, dest))
    destination_ref = defaults_history.portable_reference((None, dest), 'node')
    assert destination_ref['fields']['MDS_LOG_LEVEL'] != ref['fields']['MDS_LOG_LEVEL']
    with closing(ProjectCatalog(tmp_path/'destination'/'catalog.sqlite3')) as catalog:
        storage.deps.get_project_service.return_value = ProjectService(catalog, AssetStore(tmp_path/'destination'/'assets'))
        preview = storage.client.post(_BASE + '/import-preview', headers=_ZIP, content=archive).json()
        staged = storage.client.post(_BASE + '/imports/' + str(uuid4()), content=archive,
            headers={**_ZIP, 'If-Match': f'"bundle:{preview["source_snapshot_digest"]}"'})
        assert staged.status_code == 201, staged.text
        _select_project(storage.client, staged.json()['project']['project_id'], candidate_etag=preview['candidate_etag'])
        assert storage.client.get(_PRESET).json()['profile'] == profile
        bad = _preset_edit(storage.client.get(_PRESET).json(), profile['entries'])
        bad['profile']['defaults_reference'] = {**ref, 'fields': {'MDS_AUTH_SESSION_SECRET_FILE': {
            'value_type':'string','value':'unsafe'}}}
        assert storage.client.put(_PRESET,json=bad).status_code == 422


def test_retired_public_override_remains_in_catalog_zip_but_never_becomes_running(storage, tmp_path, monkeypatch):
    from src.project_data import settings_preset
    from src.settings.defaults_history import shipped_reference
    from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, load_env_registry
    from src.settings.gcs_preferences import resolve_gcs_settings
    from station_software_update import StationSoftwareUpdates
    key = 'MDS_GCS_FLEET_RPC_CONCURRENCY'
    import subprocess
    # The test creates a small, isolated Git repository so it also runs in source-only CI checkouts.
    repo = tmp_path / 'old-release'
    path = repo/'resources/config/mds_env_registry.json'
    path.parent.mkdir(parents=True)
    path.write_bytes(DEFAULT_ENV_REGISTRY_PATH.read_bytes())
    def git(*args):
        return subprocess.check_output(['git', *args],cwd=repo,text=True,stderr=subprocess.PIPE).strip()
    git('init','--initial-branch=main');git('config','user.name','Local fixture');git('config','user.email','fixture@localhost')
    git('add','.');git('commit','-m','Public registry fixture');sha=git('rev-parse','HEAD')
    old = load_env_registry(path)
    ref = shipped_reference(sha, old)
    storage.deps.Params = SimpleNamespace(GCS_COMMAND_STATE_DIR=str(tmp_path))
    storage.deps.BASE_DIR = repo
    monkeypatch.setattr(StationSoftwareUpdates,'defaults_references',lambda self:(None,ref))
    project = _create(storage).json()['project']['project_id']; client=storage.client
    _select_project(client,project)
    url=_PRESET+'?scope=gcs';initial=client.get(url).json()
    saved=client.put(url,json=_preset_edit(initial,{key:'3'})).json()
    raw=json.loads(path.read_text());row=next(e for e in raw['entries'] if e['name']==key)
    row.update(deprecated=True,editable=False,project_portable=False);new_path=tmp_path/'new-schema.json';new_path.write_text(json.dumps(raw));new=load_env_registry(new_path)
    monkeypatch.setattr(settings_preset,'DEFAULT_ENV_REGISTRY_PATH',path)
    monkeypatch.setattr(settings_preset,'_registry',lambda:new)
    inactive=client.get(url);assert inactive.status_code==200,inactive.text
    assert inactive.json()['profile']['entries'][key]=='3'
    assert key not in settings_preset.current_gcs_overrides(storage.service)
    assert resolve_gcs_settings(SimpleNamespace(GCS_FLEET_RPC_CONCURRENCY=12), settings_preset.current_gcs_overrides(storage.service)).values[key]=='12'
    assert client.put(url,json=_preset_edit(inactive.json(),{key:'4'})).status_code==422
    archive=client.get(f'{_BASE}/{project}/bundle');assert archive.status_code==200,archive.text
    with closing(ProjectCatalog(tmp_path/'new-install'/'catalog.sqlite3')) as catalog:
        service=ProjectService(catalog,AssetStore(tmp_path/'new-install'/'assets'))
        storage.deps.get_project_service.return_value=service
        preview=client.post(_BASE+'/import-preview',headers=_ZIP,content=archive.content);assert preview.status_code==200,preview.text
        meta=preview.json();staged=client.post(_BASE+'/imports/'+str(uuid4()),content=archive.content,
            headers={**_ZIP,'If-Match':f'"bundle:{meta["source_snapshot_digest"]}"'})
        assert staged.status_code==201,staged.text
        _select_project(client,staged.json()['project']['project_id'],candidate_etag=meta['candidate_etag'])
        assert client.get(url).json()['profile']==saved['profile']
        assert key not in settings_preset.current_gcs_overrides(service)
        monkeypatch.setattr(settings_preset,'_registry',lambda:old)
        assert settings_preset.current_gcs_overrides(service)[key]=='3'


def test_legacy_unclassified_value_is_preserved_in_history_and_requires_named_retirement(storage):
    from src.project_data import settings_preset
    client = storage.client
    pid = _create(storage).json()['project']['project_id']
    _select_project(client, pid)
    url = _PRESET + '?scope=gcs'
    initial = client.get(url).json()
    name = 'MDS_REMOVED_HISTORICAL_OPTION'
    key = 'MDS_GCS_FLEET_RPC_CONCURRENCY'
    legacy = {**initial['profile'], 'entries': {key: '3', name: 'sensitive-old-value'}}
    record = storage.catalog.save_revision(pid, settings_preset.SETTINGS_PRESET_DOMAIN, {'schema_version':1,'data':legacy},
                resource_id=settings_preset.preset_resource_id('gcs'), expected_revision=None, actor='legacy fixture')
    before = client.get(url)
    assert before.status_code == 200 and before.json()['unverified_keys'] == [name] and 'sensitive-old-value' not in before.text
    assert settings_preset.current_gcs_overrides(storage.service) == {key:'3'}
    assert client.get(f'{_BASE}/{pid}/bundle').status_code != 200
    body = _preset_edit(before.json(), {key:'3'})
    assert client.put(url,json=body).status_code == 409
    assert client.put(url,json={**body,'retire_unverified':['MDS_OTHER']}).status_code == 409
    fixed = client.put(url,json={**body,'retire_unverified':[name]});assert fixed.status_code == 200,fixed.text
    assert not fixed.json()['unverified_keys'] and fixed.json()['profile']['entries'] == {key:'3'}
    old = storage.catalog.get_revision(pid,settings_preset.SETTINGS_PRESET_DOMAIN,record['revision'],resource_id=settings_preset.preset_resource_id('gcs'))
    assert old['payload']['data'] == legacy
    assert client.get(f'{_BASE}/{pid}/bundle').status_code == 200
