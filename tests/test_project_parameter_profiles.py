"""Portable parameter file contracts using isolated project catalogs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import json
from types import SimpleNamespace
from uuid import uuid4
from zipfile import ZipFile

import pytest

from src.project_data import bundles
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import MAX_PAYLOAD_BYTES, content_digest
from src.project_data.parameter_profile import PARAMETER_PROFILE_DOMAIN, profile_resource_id
from src.project_data.service import ProjectService
from tests.test_gcs_project_routes import _BASE, _ZIP, _client, _create, _select_project, storage


_PROFILES = _BASE + "/current/parameter-profiles"
_FILE = {
    "profile_id": "archive.v1", "name": "Archive fixture", "description": "Typed file",
    "tags": ["archive"], "compatibility": "Example format, edition 1", "recommended_scope": "single",
    "entries": [
        {"component_id": 1, "name": "TEST_INT", "value_type": "int", "value": 0, "expected_current_value": -2},
        {"component_id": 2, "name": "TEST_FLOAT", "value_type": "float", "value": 0.125},
        {"component_id": 7, "name": "TEST_TEXT", "value_type": "custom", "value": "001", "expected_current_value": ""},
    ],
}


def _edit(view, profile=_FILE, revision=0):
    return {"project_id": view["project_id"], "expected_generation": view["workspace_generation"],
            "expected_revision": revision, "profile": profile}


def _selected(storage, name):
    project_id = _create(storage, name=name).json()["project"]["project_id"]
    _select_project(storage.client, project_id)
    return storage.client.get(_PROFILES).json()


def test_parameter_profile_archive_requires_admin_and_current_project(storage):
    guest = _client(storage.deps, context=None)
    detail = _PROFILES + "/archive.v1"
    assert guest.get(_PROFILES).status_code == 403
    assert guest.get(detail).status_code == 403
    assert guest.put(detail, content=b"malformed").status_code == 403
    empty = {"project_id": None, "project_name": None, "workspace_generation": 0, "profiles": []}
    assert storage.client.get(_PROFILES).json() == empty
    storage.deps.get_project_service.return_value = None
    assert storage.client.get(_PROFILES).json() == empty
    assert storage.client.get(detail).status_code == 404
    assert storage.client.put(detail, json={**_edit(empty), "project_id": "unselected"}).status_code == 409
    assert all(call.kwargs == {"create": False} for call in storage.deps.get_project_service.call_args_list)


def test_parameter_profile_archive_exact_round_trip_and_reviewed_restore(storage):
    client = storage.client
    library = _selected(storage, "Source")
    assert library["project_name"] == "Source" and library["profiles"] == []
    detail = _PROFILES + "/archive.v1"
    saved = client.put(detail, json=_edit(library))
    assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
    assert saved.json()["profile"] == _FILE and saved.json()["revision"] == 1
    assert type(saved.json()["profile"]["entries"][0]["value"]) is int
    updated = {**_FILE, "description": "Second revision"}
    saved = client.put(detail, json=_edit(library, updated, 1))
    assert saved.json()["revision"] == 2
    assert client.put(detail, json=_edit(library, updated, 2)).json() == saved.json()
    assert client.get(detail).json() == saved.json()

    other = {**_FILE, "profile_id": "archive-two", "name": "Earlier alphabetically"}
    other.pop("compatibility")
    assert client.put(_PROFILES + "/archive-two", json=_edit(library, other)).json()["profile"] == other
    assert client.get(_PROFILES).json()["profiles"] == [
        {"profile_id": "archive.v1", "name": "Archive fixture", "entry_count": 3, "revision": 2},
        {"profile_id": "archive-two", "name": "Earlier alphabetically", "entry_count": 3, "revision": 1},
    ]
    archive = client.get(f"{_BASE}/{library['project_id']}/bundle").content
    preview = client.post(_BASE + "/import-preview", content=archive, headers=_ZIP).json()
    assert preview["parameter_profile_count"] == 2
    clone = str(uuid4())
    staged = client.post(_BASE + "/imports/" + clone, content=archive,
                         headers={**_ZIP, "If-Match": f'"bundle:{preview["source_snapshot_digest"]}"'})
    assert staged.status_code == 201 and client.get(detail).json()["project_id"] == library["project_id"]
    _select_project(client, clone, candidate_etag=preview["candidate_etag"])
    restored = client.get(detail).json()
    assert restored["project_id"] == clone and restored["revision"] == 2 and restored["profile"] == updated
    assert client.get(_PROFILES + "/archive-two").json()["profile"] == other


def test_parameter_profile_archive_rejects_bad_files_before_writing(storage):
    library = _selected(storage, "Validation")
    client = storage.client
    detail = _PROFILES + "/archive.v1"
    item = _FILE["entries"][0]
    for patch in (
        {"profile_id": "different"}, {"profile_id": "../path"}, {"name": " "}, {"compatibility": "z" * 513},
        {"tags": [""]}, {"entries": []}, {"extra": "unknown"}, {"recommended_scope": []},
        {"entries": [item, {**item, "name": "test_int"}]}, {"entries": [{**item, "value": 1.5}]},
        {"entries": [{**item, "component_id": False}]}, {"entries": [{**item, "expected_current_value": "01"}]},
        {"entries": [{**item, "value_type": "float", "value": 1e100}]},
    ):
        assert client.put(detail, json=_edit(library, {**_FILE, **patch})).status_code == 422, patch
    rejected = client.put(detail, json=_edit(library, {**_FILE, "entries": [{**item, "private-key": "private-value"}]}))
    assert "Parameter entry 1" in rejected.json()["detail"] and "private" not in rejected.text
    assert client.put(detail, content=b" " * (1 + MAX_PAYLOAD_BYTES)).status_code == 413
    assert client.get(_PROFILES).json()["profiles"] == []


def test_parameter_profile_archive_concurrent_create_and_project_switch(storage, monkeypatch):
    first = _selected(storage, "One")
    detail = _PROFILES + "/archive.v1"
    with closing(ProjectCatalog(storage.catalog.path)) as second_catalog:
        second = ProjectService(second_catalog, storage.assets)
        client = _client(SimpleNamespace(get_project_service=lambda **kwargs: second, project_mode="sitl"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(c.put, detail, json=_edit(first, {**_FILE, "description": title}))
                      for c, title in ((client, "one"), (storage.client, "two"))]
            assert sorted(call.result().status_code for call in writes) == [200, 409]
    saved = storage.client.get(detail).json()
    second = _selected(storage, "Two")
    assert storage.client.get(detail).status_code == 404
    assert storage.client.put(detail, json=_edit(first, _FILE, 1)).status_code == 409
    _select_project(storage.client, first["project_id"])
    assert storage.client.put(detail, json=_edit(first, _FILE, 1)).status_code == 409
    assert storage.client.get(detail).json()["profile"] == saved["profile"]

    _select_project(storage.client, second["project_id"])
    view = storage.client.get(_PROFILES).json()
    with monkeypatch.context() as limits:
        limits.setattr(bundles, "MAX_RESOURCES", 1)
        assert storage.client.put(detail, json=_edit(view)).status_code == 413
    assert storage.client.get(_PROFILES).json()["profiles"] == []
    backup = storage.client.get(f"{_BASE}/{second['project_id']}/bundle").content
    preview = storage.client.post(_BASE + "/import-preview", content=backup, headers=_ZIP).json()
    assert "parameter_profile_count" not in preview


@pytest.mark.parametrize("change", ["future-schema", "resource-id", "nested-type"])
def test_profile_archive_rejects_invalid_rehashed_backups(storage, change):
    library = _selected(storage, "Bundle validation")
    client = storage.client
    assert client.put(_PROFILES + "/archive.v1", json=_edit(library)).status_code == 200
    with ZipFile(BytesIO(client.get(f"{_BASE}/{library['project_id']}/bundle").content)) as source:
        manifest = json.loads(source.read("manifest.json"))
    row = next(resource for resource in manifest["resources"] if resource["domain"] == PARAMETER_PROFILE_DOMAIN)
    if change == "future-schema":
        row["payload"]["schema_version"] = 2
    elif change == "resource-id":
        row["resource_id"] = profile_resource_id("other")
        next(head for head in manifest["heads"] if head["domain"] == PARAMETER_PROFILE_DOMAIN)["resource_id"] = row["resource_id"]
    else:
        row["payload"]["data"]["entries"][0]["value"] = "0"
    row["digest"] = content_digest(row["payload"], (), ())
    body = BytesIO()
    with ZipFile(body, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    assert client.post(_BASE + "/import-preview", headers=_ZIP, content=body.getvalue()).status_code == 422
    assert client.get(_PROFILES + "/archive.v1").json()["profile"] == _FILE


def test_profile_list_reads_summaries_with_constant_query_count(storage):
    view = _selected(storage, "List")
    client = storage.client
    expected = []
    query_counts = []
    for index in range(10):
        slug = f"archive-{index}"
        name = f"Sample {9 - index}"
        profile = {**_FILE, "profile_id": slug, "name": name}
        assert client.put(_PROFILES + "/" + slug, json=_edit(view, profile)).status_code == 200
        expected.insert(0, {"profile_id": slug, "name": name, "revision": 1, "entry_count": len(profile["entries"])})
        if index in (0, 9):
            sql = []
            storage.catalog._db.set_trace_callback(sql.append)
            try:
                listed = client.get(_PROFILES)
            finally:
                storage.catalog._db.set_trace_callback(None)
            assert listed.json() == {**view, "profiles": expected}
            query_counts.append(sum(statement.lstrip().upper().startswith("SELECT") for statement in sql))
    assert query_counts[0] == query_counts[1] and 1 <= query_counts[0] <= 3


@pytest.mark.parametrize("version,slug", [(2, "archive.v1"), (True, "archive.v1"), (1, "different"), (1, "../bad")])
def test_profile_list_rejects_unsupportable_summary_heads(storage, version, slug):
    view = _selected(storage, "Invalid catalog")
    storage.catalog.save_revision(
        view["project_id"], PARAMETER_PROFILE_DOMAIN,
        {"schema_version": version, "data": {**_FILE, "profile_id": slug}}, actor="test", expected_revision=None,
        resource_id=profile_resource_id("archive.v1"),
    )
    assert storage.client.get(_PROFILES).status_code == 503
