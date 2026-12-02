"""Reviewed native settings using isolated processes' identity inputs and local ASGI requests."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI

from src.drone_api_routes import DRONE_ENV_ROUTE
from src.settings.node_env_api import create_node_env_router
from src.settings.runtime import reset_preloaded_local_env_state
from tests.conftest import SyncASGITestClient


LEVEL = "MDS_LOG_LEVEL"
SIZE = "MDS_LOG_MAX_SIZE_MB"


@pytest.fixture
def companion(tmp_path, monkeypatch):
    reset_preloaded_local_env_state()
    path = tmp_path / "local.env"
    manifest = tmp_path / "node_identity.json"
    manifest.write_text(json.dumps({"hw_id": 11, "node_uuid": "test-companion"}))
    monkeypatch.setenv("MDS_HW_ID", "11")
    monkeypatch.setenv("MDS_MODE", "sitl")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(path))
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(manifest))
    running = {"hw_id": 11}
    app = FastAPI()
    app.include_router(create_node_env_router(lambda: running["hw_id"]))
    yield SyncASGITestClient(app), path, manifest, running
    reset_preloaded_local_env_state()


def review(client, **updates):
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    return dict(expected_hw_id=snapshot["hw_id"], expected_revision=snapshot["revision"], updates=updates)


def test_operator_view_get_includes_searchable_advanced_settings_for_this_node(companion):
    client, _, _, _ = companion
    response = client.get(DRONE_ENV_ROUTE, params={"include_hidden": "false"})
    assert response.status_code == 200
    entries = {item["name"]: item for item in response.json()["values"]}
    assert entries["MDS_ULOG_DOWNLOAD_MAX_JOBS"]["ui_visibility"] == "advanced"
    assert entries["MDS_ULOG_DOWNLOAD_MAX_JOBS"]["params_attribute"] == "ULOG_DOWNLOAD_MAX_JOBS"
    assert entries["MDS_LOG_LEVEL"]["group_label"] == "Logging"
    assert entries["MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED"]["group_label"] == "PX4"
    assert entries["MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS"]["params_attribute"] == "PX4_PARAMETER_METADATA_CACHE_TTL_DAYS"
    assert entries["MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"]["params_attribute"] == "PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES"
    assert entries["MDS_LOG_LEVEL"].get("params_attribute") is None
    assert all(item["scope"] == "node" and item["ui_visibility"] != "hidden" for item in entries.values())
    assert "MDS_GCS_API_PORT" not in entries


def test_native_review_partial_save_keeps_baseline_secret_and_default_distinct(companion):
    client, path, _, _ = companion
    path.write_text(f"# mirror\nMDS_PRIVATE_TEST=test-secret\n{LEVEL}=INFO\nexport {LEVEL}=DEBUG # effective\n")
    original = path.read_bytes()
    req = review(client, **{SIZE: 100, LEVEL: "INFO"})
    preview = client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=True))
    assert preview.status_code == 200 and path.read_bytes() == original
    plan = preview.json()
    assert plan["hw_id"] == "11" and plan["revision"] == req["expected_revision"]
    assert plan["changed_keys"] == []
    assert plan["changes"] == [
        dict(name=SIZE, before=None, before_present=False, after="100"),
        dict(name=LEVEL, before="DEBUG", before_present=True, after="INFO"),
    ]
    assert "test-secret" not in str([client.get(DRONE_ENV_ROUTE).json(), plan])
    saved = client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={SIZE: "100"}))
    assert saved.status_code == 200
    assert saved.json()["changed_keys"] == [SIZE]
    assert saved.json()["revision"] == client.get(DRONE_ENV_ROUTE).json()["revision"] != plan["revision"]
    assert path.read_bytes() == original + b"\nMDS_LOG_MAX_SIZE_MB=100\n"
    noop = client.patch(DRONE_ENV_ROUTE, json=review(client, **{SIZE: 100})).json()
    assert noop["changes"] == [] and not noop["restart_required"]


def test_retired_logging_key_is_preserved_and_excluded_from_reviewed_writes(companion):
    client, path, _, _ = companion
    legacy = "MDS_LOG_BACKUP_COUNT"
    original = f"{legacy}=20\n{LEVEL}=INFO\n"
    path.write_text(original)
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    assert legacy in snapshot["deprecated_keys"]
    req = review(client, **{SIZE: 120, legacy: 22})
    for dry_run in (True, False):
        assert client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=dry_run)).status_code == 422
        assert path.read_text() == original
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={SIZE: 120})).status_code == 200
    assert path.read_text().startswith(original)


def test_native_patch_requires_guards_and_rejects_stale_file_mode_or_target(companion, monkeypatch):
    client, path, _, _ = companion
    req = review(client, **{SIZE: "101"})
    for key in ("expected_revision", "expected_hw_id"):
        partial = {field: value for field, value in req.items() if field != key}
        assert client.patch(DRONE_ENV_ROUTE, json=partial).status_code == 422
        assert client.patch(DRONE_ENV_ROUTE, json=dict(req, **{key: " "})).status_code == 422
    assert client.put(DRONE_ENV_ROUTE, json=req).status_code == 422
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, expected_hw_id="12")).status_code == 409
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={"MDS_HW_ID": 12})).status_code == 422
    assert not path.exists()
    path.write_text("# external edit\n")
    for dry_run in (True, False):
        assert client.patch(DRONE_ENV_ROUTE, json=dict(req, dry_run=dry_run)).status_code == 409
    req = review(client, **{SIZE: "101"})
    monkeypatch.setenv("MDS_MODE", "real")
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    monkeypatch.setenv("MDS_MODE", "sitl")
    second = path.with_name("second.env")
    second.write_bytes(path.read_bytes())
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(second))
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    assert second.read_bytes() == path.read_bytes() == b"# external edit\n"


def test_native_identity_sources_must_identify_the_same_companion(companion, monkeypatch):
    client, path, manifest, running = companion
    req = review(client, **{SIZE: 101})
    manifest.write_text(json.dumps({"hw_id": "12", "node_uuid": "other"}))
    snapshot = client.get(DRONE_ENV_ROUTE).json()
    assert snapshot["hw_id"] is None and snapshot["revision"] is None
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    manifest.write_text("invalid json")
    assert client.get(DRONE_ENV_ROUTE).json()["revision"] is None
    manifest.unlink()
    assert client.get(DRONE_ENV_ROUTE).json()["hw_id"] == "11"
    monkeypatch.delenv("MDS_HW_ID")
    assert client.get(DRONE_ENV_ROUTE).json()["revision"] is None
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409

    path.write_text("MDS_HW_ID=9\nexport MDS_HW_ID=11\n")
    assert client.get(DRONE_ENV_ROUTE).json()["hw_id"] == "11"
    running["hw_id"] = 0
    assert client.get(DRONE_ENV_ROUTE).json()["revision"] is None


def test_same_config_path_is_bound_to_measured_id_and_manifest_uuid(companion, monkeypatch):
    client, path, manifest, running = companion
    req = review(client, **{SIZE: 102})
    original = manifest.read_text()
    monkeypatch.setenv("MDS_HW_ID", "12")
    running["hw_id"] = 12
    manifest.write_text(json.dumps({"hw_id": 12, "node_uuid": "other"}))
    snap = client.get(DRONE_ENV_ROUTE).json()
    assert snap["hw_id"] == "12" and snap["revision"] != req["expected_revision"]
    assert client.patch(DRONE_ENV_ROUTE, json=dict(req, expected_hw_id="12")).status_code == 409
    assert not path.exists()
    monkeypatch.setenv("MDS_HW_ID", "11")
    running["hw_id"] = 11
    manifest.write_text(original)
    monkeypatch.setattr("os.fsync", lambda fd: manifest.write_text(original.replace("test-companion", "replaced")))
    assert client.patch(DRONE_ENV_ROUTE, json=req).status_code == 409
    assert not path.exists()


def test_only_one_reviewed_node_writer_can_commit_same_revision(companion):
    client, path, _, _ = companion
    req = review(client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda mb: client.patch(DRONE_ENV_ROUTE, json=dict(req, updates={SIZE: mb})),
                                (102, 103)))
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result.json() for result in results if result.status_code == 200)
    assert f"{SIZE}={winner['changes'][0]['after']}\n" in path.read_text()
