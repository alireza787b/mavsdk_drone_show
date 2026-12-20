import threading
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

import api_routes.management as management_module
from api_routes.management import create_management_router
from schemas import GCSRunningSoftware
from src.gcs_api_routes import GCS_SOFTWARE_APPROVAL_ROUTE
from station_software_update import StationSoftwareUpdates
from tests.conftest import SyncASGITestClient as TestClient


def _make_deps():
    return SimpleNamespace(
        MDS_VERSION="5.2",
        Params=SimpleNamespace(
            sim_mode=False,
            gcs_api_port=5030,
            GIT_AUTO_PUSH=True,
            acceptable_deviation=2.0,
            GIT_REPO_URL="https://github.com/demo/customer-mds.git",
            GIT_BRANCH="customer-demo",
        ),
        get_network_info_from_heartbeats=lambda: [{"hw_id": "1", "wifi": {"ssid": "mds"}}],
        load_config=lambda: [{"hw_id": 1, "pos_id": 1}, {"hw_id": 2, "pos_id": 2}],
        data_lock_git_status=threading.RLock(),
        git_status_data_all_drones={},
        log_system_event=lambda *args, **kwargs: None,
        log_system_error=lambda *args, **kwargs: None,
    )


def test_management_router_registers_expected_routes():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    routes = {route.path for route in app.routes}

    assert "/api/v1/system/gcs-config" in routes
    assert "/api/v1/system/runtime-status" in routes
    assert "/api/v1/system/env/registry" in routes
    assert "/api/v1/system/env/gcs" in routes
    assert "/api/v1/system/env/fleet/plan" in routes
    assert "/api/v1/system/env/fleet/nodes/{hw_id}" in routes
    assert "/api/v1/system/env/gcs/apply" in routes
    assert "/api/v1/system/gcs-config/apply" in routes
    assert "/api/v1/system/runtime-update" in routes
    assert "/api/v1/fleet/network-details" in routes


def test_management_router_proxies_single_node_env(monkeypatch):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    async def fake_proxy(proxy_deps, hw_id, *, method, payload=None, include_hidden=False):
        assert proxy_deps is deps
        assert hw_id == "2"
        assert method == "GET"
        assert include_hidden is True
        return "http://192.0.2.20:7070/api/v1/system/env", {
            "config_path": "/etc/mds/local.env",
            "config_present": True,
            "registry_version": 1,
            "registry_hash": "abc",
            "values": [],
            "unknown_keys": [],
            "deprecated_keys": [],
            "summary": {"status_source": "registry"},
            "warnings": [],
        }

    monkeypatch.setattr(management_module, "_proxy_node_env_request", fake_proxy)

    with TestClient(app) as client:
        response = client.get("/api/v1/system/env/fleet/nodes/2?include_hidden=true")

    assert response.status_code == 200
    data = response.json()
    assert data["hw_id"] == "2"
    assert data["reachable"] is True
    assert data["endpoint"].endswith("/api/v1/system/env")
    assert data["config_present"] is True


@pytest.mark.parametrize("identity, revision, expected_status, retains", [
    ({"hw_id": "2"}, "native-rev", 200, True),
    ({"hw_id": "2", "node_uuid": "other", "summary": {"runtime_mode": "sitl", "hw_id": 2}},
     "native-rev", 200, True),
    ({"hw_id": "2"}, None, 200, False),
    ({"hw_id": "2"}, "   ", 200, False),
    ({"hw_id": "2"}, {"bad": "revision"}, 200, False),
    ({"hw_id": None}, None, 200, False),
    ({"hw_id": None, "summary": {"hw_id": 2}}, "native-rev", 200, False),
    ({"hw_id": "1"}, "native-rev", 409, False),
    ({"hw_id": "2", "summary": {"hw_id": 1}}, "native-rev", 409, False),
])
def test_management_preserves_settings_readback_only_for_verified_native_target(
    monkeypatch, identity, revision, expected_status, retains
):
    from src.settings.env_status import build_env_value_payload
    from src.settings.env_registry import load_env_registry

    keys = ("MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS",
            "MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES", "MDS_LOG_LEVEL",
            "MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED", "MDS_LOG_MAX_SIZE_MB")
    registry = load_env_registry()
    entries = [build_env_value_payload(registry.require(key), {}) for key in keys]
    for entry, value in zip(entries, ("0.5", "5", "DEBUG", "false", "10")):
        entry.update(effective_value=value, effective_source="running_companion")
    # A companion may describe a different installation path for its saved setting.
    entries[2]["source_of_truth"] = "/srv/mds/local.env"

    async def fake_proxy(*args, **kwargs):
        return "http://192.0.2.20:7070/api/v1/system/env", {
            **identity, "revision": revision, "values": entries,
        }

    monkeypatch.setattr(management_module, "_proxy_node_env_request", fake_proxy)
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        response = client.get("/api/v1/system/env/fleet/nodes/2")
    assert response.status_code == expected_status
    if expected_status == 200:
        values = response.json()["values"]
        assert response.json()["revision"] == (revision if retains else None)
        for row, value in zip(values[:4], ("0.5", "5", "DEBUG", "false")):
            assert row["effective_value"] == (value if retains else None)
            assert row["effective_source"] == ("running_companion" if retains else None)
        assert values[4]["effective_value"] is None
        assert values[4]["effective_source"] is None


def test_management_retains_all_registry_bound_native_running_preferences(monkeypatch):
    from src.settings.env_registry import load_env_registry, coerce_value
    from src.settings.env_status import build_env_value_payload
    registry = load_env_registry()
    definitions = [entry for entry in registry.list_entries(scope='node')
                   if entry.params_attribute and not entry.secret and not entry.deprecated]
    entries = [dict(build_env_value_payload(entry, {}),
                    effective_value=coerce_value(entry, entry.default, canonical_choices=True),
                    effective_source='running_companion') for entry in definitions]
    assert sum(entry.domain == "precision_move" for entry in definitions) == 17
    async def proxy(*args, **kwargs):
        return 'http://127.0.0.2:7070/api/v1/system/env', {'hw_id': '2', 'revision': 'native-r1', 'values': entries}
    monkeypatch.setattr(management_module, '_proxy_node_env_request', proxy)
    app = FastAPI(); app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        result = client.get('/api/v1/system/env/fleet/nodes/2')
    assert result.status_code == 200
    rows = result.json()['values']
    assert {row['name']: row['effective_value'] for row in rows} == {
        entry.name: coerce_value(entry, entry.default, canonical_choices=True) for entry in definitions}
    assert all(row['effective_source'] == 'running_companion' for row in rows)


@pytest.mark.parametrize("key, overrides", [
    ("MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS", {"effective_value": "0", "exclusive_minimum": -1}),
    ("MDS_PRECISION_MOVE_CONTROL_RATE_HZ", {"effective_value": "1", "minimum": 0}),
    ("MDS_SMART_SWARM_POSITION_GAIN", {"effective_value": "nan"}),
    ("MDS_LOG_LEVEL", {"effective_source": "registry"}),
    ("MDS_LOG_LEVEL", {"effective_source": {"bad": "source"}}),
    ("MDS_LOG_LEVEL", {"effective_value": None}),
    ("MDS_LOG_LEVEL", {"effective_value": ["DEBUG"]}),
    ("MDS_LOG_LEVEL", {"effective_value": "NOTSET", "allowed_values": ["NOTSET"]}),
    ("MDS_LOG_LEVEL", {"effective_value": "debug"}),
    ("MDS_LOG_LEVEL", {"secret": True}),
    ("MDS_LOG_LEVEL", {"scope": "gcs"}),
    ("MDS_LOG_LEVEL", {"value_type": "integer"}),
    ("MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED", {"effective_value": "maybe"}),
    ("MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED", {"effective_value": False}),
    ("MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED", {"effective_value": "yes"}),
    ("MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS", {"effective_value": "nan"}),
    ("MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS", {"effective_value": "0"}),
    ("MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES", {"effective_value": "0"}),
    ("MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES", {"effective_value": "1.5"}),
])
def test_management_ignores_invalid_native_settings_readback(monkeypatch, key, overrides):
    from src.settings.env_status import build_env_value_payload
    from src.settings.env_registry import shipped_setting

    entry = build_env_value_payload(shipped_setting(key), {})
    entry.update(effective_value=str(entry["default"]), effective_source="running_companion")
    entry.update(overrides)
    entry.update(value="saved", value_present=True)

    async def fake_proxy(*args, **kwargs):
        return "http://192.0.2.20:7070/api/v1/system/env", {
            "hw_id": "2", "revision": "native-rev", "values": [entry],
        }

    monkeypatch.setattr(management_module, "_proxy_node_env_request", fake_proxy)
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        response = client.get("/api/v1/system/env/fleet/nodes/2")
    assert response.status_code == 200
    row = response.json()["values"][0]
    assert row["effective_value"] is None
    assert row["effective_source"] is None
    assert row["value"] == "saved"


def test_management_router_proxies_single_node_env_update(monkeypatch):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    async def fake_proxy(proxy_deps, hw_id, *, method, payload=None, include_hidden=False):
        assert proxy_deps is deps
        assert hw_id == "2"
        assert method == "PUT"
        assert payload == {"updates": {"MDS_CONNECTIVITY_BACKEND": "none"}, "dry_run": False}
        return "http://192.0.2.20:7070/api/v1/system/env", {
            "success": True,
            "dry_run": False,
            "config_path": "/etc/mds/local.env",
            "updated_keys": ["MDS_CONNECTIVITY_BACKEND"],
            "changed_keys": ["MDS_CONNECTIVITY_BACKEND"],
            "restart_required": True,
            "apply_actions": ["restart_node_service"],
            "warnings": [],
        }

    monkeypatch.setattr(management_module, "_proxy_node_env_request", fake_proxy)

    with TestClient(app) as client:
        response = client.put(
            "/api/v1/system/env/fleet/nodes/2",
            json={"updates": {"MDS_CONNECTIVITY_BACKEND": "none"}},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["hw_id"] == "2"
    assert data["changed_keys"] == ["MDS_CONNECTIVITY_BACKEND"]
    assert data["restart_required"] is True


def test_management_node_env_resolver_keeps_config_ip_when_raw_status_lacks_host():
    deps = _make_deps()
    deps.load_config = lambda: [
        {"hw_id": 1, "pos_id": 1, "ip": "192.0.2.10"},
        {"hw_id": 2, "pos_id": 2, "ip": "198.51.100.12"},
    ]
    deps.git_status_data_all_drones = {
        "2": {
            "hw_id": "2",
            "pos_id": 2,
            "branch": "main",
            "env_runtime": {
                "registry_hash": "abc",
                "local_env_present": True,
            },
        },
    }

    record = management_module._resolve_node_record(deps, "2")

    assert record["ip"] == "198.51.100.12"
    assert record["branch"] == "main"
    assert management_module._extract_node_host(record) == "198.51.100.12"


def test_node_settings_review_routes_only_to_hardware_and_preserves_accepted_address(monkeypatch):
    deps = _make_deps()
    deps.load_config = lambda: [
        {"hw_id": 1, "pos_id": 2, "ip": "192.0.2.1"},
        {"hw_id": 2, "pos_id": 3, "ip": "192.0.2.2"},
    ]
    deps.git_status_data_all_drones = {"2": {"hw_id": 2, "ip": "192.0.2.9"}}
    calls = []
    key = "MDS_LOG_MAX_SIZE_MB"
    payload = {"expected_hw_id": "2", "expected_revision": "baseline",
               "updates": {key: 120}, "dry_run": True}
    receipt = {"success": True, "dry_run": True, "hw_id": "2", "revision": "baseline", "restart_required": True,
               "config_path": "/etc/mds/local.env",
               "changes": [{"name": key, "before": "100", "before_present": True, "after": "120"}]}

    def native(request):
        calls.append((request.method, request.url.host, json.loads(request.content)))
        return httpx.Response(200, json=receipt)

    transport = httpx.MockTransport(native)
    monkeypatch.setattr(management_module, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs),
        RequestError=httpx.RequestError))
    app = FastAPI()
    app.include_router(create_management_router(deps))
    with TestClient(app) as client:
        url = "/api/v1/system/env/fleet/nodes/2"
        assert client.patch(url, json={**payload, "expected_hw_id": "1"}).status_code == 409
        assert client.patch(url, json={"updates": {key: 120}}).status_code == 422
        assert client.put(url, json=payload).status_code == 422
        assert not calls
        result = client.patch(url, json=payload)
        assert result.status_code == 200 and result.json()["changes"] == receipt["changes"]
        assert calls == [("PATCH", "192.0.2.2", payload)]
        deps.load_config = lambda: [{"hw_id": 2}, {"hw_id": "2"}]
        assert client.patch(url, json=payload).status_code == 409
        assert len(calls) == 1


@pytest.mark.parametrize(("native_status", "expected_status"), [(404, 409), (405, 409), (409, 409), (422, 422)])
def test_review_never_falls_back_to_unconditional_write(monkeypatch, native_status, expected_status):
    deps = _make_deps()
    deps.load_config = lambda: [{"hw_id": 2, "ip": "192.0.2.2"}]
    methods = []

    def native(request):
        methods.append(request.method)
        return httpx.Response(native_status, json={"detail": "Refresh the reviewed settings."})

    transport = httpx.MockTransport(native)
    monkeypatch.setattr(management_module, "httpx", SimpleNamespace(
        AsyncClient=lambda **kwargs: httpx.AsyncClient(transport=transport, **kwargs),
        RequestError=httpx.RequestError))
    app = FastAPI()
    app.include_router(create_management_router(deps))
    with TestClient(app) as client:
        result = client.patch("/api/v1/system/env/fleet/nodes/2", json={
            "expected_hw_id": "2", "expected_revision": "baseline", "updates": {"MDS_LOG_MAX_SIZE_MB": 120}})
        assert result.status_code == expected_status
        assert methods == ["PATCH"]


def test_node_settings_withhold_unverified_revision_and_reject_wrong_receiver(monkeypatch):
    native = {"hw_id": None, "revision": "unverified", "summary": {"hw_id": 2}}

    async def proxy(*args, **kwargs):
        return "http://192.0.2.2:7070/api/v1/system/env", native.copy()

    monkeypatch.setattr(management_module, "_proxy_node_env_request", proxy)
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        url = "/api/v1/system/env/fleet/nodes/2"
        assert client.get(url).json()["revision"] is None
        native["hw_id"] = "2"
        assert client.get(url).json()["revision"] == "unverified"
        native["hw_id"] = "1"
        assert client.get(url).status_code == 409
        native.clear()
        assert client.patch(url, json={"expected_hw_id": "2", "expected_revision": "reviewed",
                                       "updates": {"MDS_LOG_MAX_SIZE_MB": 120}}).status_code == 502


def test_management_router_get_gcs_config_uses_live_params_after_router_creation(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    monkeypatch.setattr(management_module, "_get_gcs_config_path", lambda: gcs_env)
    monkeypatch.setattr(management_module, "_list_sitl_instance_count", lambda deps: 0)
    monkeypatch.setattr(
        management_module,
        "resolve_runtime_mode",
        lambda: SimpleNamespace(mode="sitl", sim_mode=True, source="default:sitl"),
    )

    deps.Params = SimpleNamespace(gcs_api_port=3030, GIT_AUTO_PUSH=False, acceptable_deviation=4.5)

    with TestClient(app) as client:
        response = client.get("/api/v1/system/gcs-config")

    assert response.status_code == 200
    assert response.json() == {
        "sim_mode": True,
        "mode": "sitl",
        "mode_source": "default:sitl",
        "configured_mode": "sitl",
        "configured_sim_mode": True,
        "gcs_port": 3030,
        "git_auto_push": False,
        "configured_git_auto_push": False,
        "acceptable_deviation": 4.5,
        "gcs_config_path": str(gcs_env),
        "gcs_config_present": False,
        "sitl_instance_count": 0,
        "restart_required": False,
    }


def test_management_router_save_gcs_config_persists_safe_subset(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    gcs_env.write_text("MDS_MODE=real\nMDS_GIT_AUTO_PUSH=true\n", encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))
    monkeypatch.setattr(
        management_module,
        "resolve_runtime_mode",
        lambda: SimpleNamespace(mode="real", sim_mode=False, source="env:MDS_MODE"),
    )

    with TestClient(app) as client:
        response = client.put("/api/v1/system/gcs-config", json={"sim_mode": True, "git_auto_push": False})

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["status"] == "success"
    assert data["persisted"] is True
    assert data["updated_keys"] == ["MDS_MODE"]
    assert "Git auto-push is retired" in data["warnings"][0]
    assert data["configured_mode"] == "sitl"
    assert data["configured_git_auto_push"] is False
    assert data["restart_required"] is True
    assert gcs_env.read_text(encoding="utf-8").splitlines() == [
        "MDS_MODE=sitl",
        "MDS_GIT_AUTO_PUSH=true",
    ]


@pytest.mark.parametrize("mode", ["real", "sitl"])
@pytest.mark.parametrize("legacy_value", ["true", "false"])
def test_retired_git_auto_push_cannot_write_or_schedule_restart(monkeypatch, tmp_path, mode, legacy_value):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    before = f"MDS_MODE={mode}\nMDS_GIT_AUTO_PUSH={legacy_value}\n"
    gcs_env.write_text(before, encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))
    monkeypatch.setattr(management_module, "resolve_runtime_mode", lambda: SimpleNamespace(
        mode=mode, sim_mode=mode == "sitl", source="test",
    ))
    monkeypatch.setattr(management_module, "_list_sitl_instance_count", lambda deps: 0)
    restart = Mock(side_effect=AssertionError("A retired option must not restart the station"))
    monkeypatch.setattr(management_module, "_schedule_gcs_restart", restart)

    with TestClient(app) as client:
        config = client.get("/api/v1/system/gcs-config").json()
        assert config["git_auto_push"] is False
        assert config["configured_git_auto_push"] is False
        for requested in (True, False):
            result = client.put("/api/v1/system/gcs-config", json={"git_auto_push": requested})
            assert result.status_code == 200
            assert result.json()["status"] == "no_changes"
            assert not result.json()["persisted"]
            assert not result.json()["restart_required"]
            assert "retired" in result.json()["warnings"][0]
        result = client.post("/api/v1/system/gcs-config/apply")
        assert result.status_code == 200
        assert result.json()["status"] == "no_restart_required"

    restart.assert_not_called()
    assert gcs_env.read_text(encoding="utf-8") == before


def test_management_router_save_gcs_config_warns_for_unsupported_fields(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))
    monkeypatch.setattr(
        management_module,
        "resolve_runtime_mode",
        lambda: SimpleNamespace(mode="real", sim_mode=False, source="env:MDS_MODE"),
    )

    with TestClient(app) as client:
        response = client.put(
            "/api/v1/system/gcs-config",
            json={"gcs_port": 9000, "acceptable_deviation": 7.0},
        )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "no_changes"
    assert data["persisted"] is False
    assert data["restart_required"] is False
    assert data["warnings"]


def test_management_router_apply_gcs_config_reports_no_restart_when_running_matches(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    gcs_env.write_text("MDS_MODE=real\nMDS_GIT_AUTO_PUSH=true\n", encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))
    monkeypatch.setattr(
        management_module,
        "resolve_runtime_mode",
        lambda: SimpleNamespace(mode="real", sim_mode=False, source="env:MDS_MODE"),
    )

    with TestClient(app) as client:
        response = client.post("/api/v1/system/gcs-config/apply")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "no_restart_required"
    assert data["scheduled"] is False
    assert data["restart_required"] is False


def test_management_router_apply_gcs_config_schedules_restart(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    gcs_env.write_text("MDS_MODE=real\nMDS_GIT_AUTO_PUSH=false\n", encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))
    monkeypatch.setattr(
        management_module,
        "resolve_runtime_mode",
        lambda: SimpleNamespace(mode="sitl", sim_mode=True, source="env:MDS_MODE"),
    )
    monkeypatch.setattr(management_module, "_schedule_gcs_restart", lambda *, target_mode: True)
    monkeypatch.setattr(management_module, "_list_sitl_instance_count", lambda deps: 4)

    with TestClient(app) as client:
        response = client.post("/api/v1/system/gcs-config/apply")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "scheduled"
    assert data["scheduled"] is True
    assert data["configured_mode"] == "real"
    assert data["configured_git_auto_push"] is False
    assert data["restart_required"] is True
    assert data["restart_delay_ms"] == management_module._RESTART_DELAY_MS
    assert data["warnings"]


def test_management_router_runtime_update_schedules_safe_fast_forward(monkeypatch, tmp_path):
    deps = _make_deps()
    deps.Params.GCS_COMMAND_STATE_DIR = str(tmp_path)
    deps.running_gcs_software = GCSRunningSoftware(
        launch_id=uuid4(), commit="a" * 40, branch="customer-demo", tracked_changes=False,
    )
    app = FastAPI()
    app.include_router(create_management_router(deps))
    monkeypatch.setattr(
        management_module,
        "_build_runtime_status_response",
        lambda deps: SimpleNamespace(
            mode="real",
            restart_required=False,
            repo_sync_status=SimpleNamespace(
                commit="abc12345",
                tracking_branch="origin/customer-demo",
                update_readiness="ready_to_fast_forward",
            ),
        ),
    )
    monkeypatch.setattr(
        management_module,
        "_refresh_repo_sync_status",
        lambda deps: management_module.RuntimeRepoSyncStatusResponse(
            branch="customer-demo",
            commit="a" * 40,
            remote_url="https://github.com/demo/customer-mds.git",
            tracking_branch="origin/customer-demo",
            status="clean",
            commits_ahead=0,
            commits_behind=2,
            update_readiness="ready_to_fast_forward",
            update_summary="Tracking branch is ahead by 2 commit(s); a controlled fast-forward update is available.",
            fast_forward_update_available=True,
        ),
    )
    def diff(current_commit, target_commit):
        assert (current_commit, target_commit) == ("a" * 40, "b" * 40)
        return ["src/runtime.py", "docs/guides/runtime.md"]

    def schedule(*, target_mode, current_commit, target_commit, branch, state_dir, running):
        assert (target_mode, current_commit, target_commit, branch) == ("real", "a" * 40, "b" * 40, "customer-demo")
        assert state_dir == str(tmp_path) and running == deps.running_gcs_software
        return True

    monkeypatch.setattr(management_module, "_list_pending_update_paths", diff)
    monkeypatch.setattr(management_module, "_resolve_target_commit", lambda tracking_branch: "b" * 40)
    monkeypatch.setattr(management_module, "_schedule_gcs_runtime_update", schedule)

    with TestClient(app) as client:
        response = client.post("/api/v1/system/runtime-update")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "scheduled"
    assert data["scheduled"] is True
    assert data["target_commit"] == "b" * 40
    assert data["previous_launch_id"] == str(deps.running_gcs_software.launch_id)
    assert data["pending_paths_count"] == 2
    assert data["blocked_paths"] == []
    assert data["restart_delay_ms"] == management_module._RESTART_DELAY_MS

    deps.running_gcs_software = deps.running_gcs_software.model_copy(update={"commit": "d" * 40})
    with TestClient(app) as client:
        assert client.post("/api/v1/system/runtime-update").status_code == 409


def test_management_router_runtime_update_blocks_manual_paths(monkeypatch):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    monkeypatch.setattr(
        management_module,
        "_build_runtime_status_response",
        lambda deps: SimpleNamespace(
            mode="real",
            restart_required=False,
            repo_sync_status=SimpleNamespace(
                commit="abc12345",
                tracking_branch="origin/customer-demo",
                update_readiness="ready_to_fast_forward",
            ),
        ),
    )
    monkeypatch.setattr(
        management_module,
        "_refresh_repo_sync_status",
        lambda deps: management_module.RuntimeRepoSyncStatusResponse(
            branch="customer-demo",
            commit="a" * 40,
            remote_url="https://github.com/demo/customer-mds.git",
            tracking_branch="origin/customer-demo",
            status="clean",
            commits_ahead=0,
            commits_behind=2,
            update_readiness="ready_to_fast_forward",
            update_summary="Tracking branch is ahead by 2 commit(s); a controlled fast-forward update is available.",
            fast_forward_update_available=True,
        ),
    )
    blocked = ["app/dashboard/drone-dashboard/src/App.js", ".github/workflows/test.yml",
               "src/project_data/station_recovery.py", "src/settings/env_files.py",
               "resources/config/mds_env_registry.json"]
    monkeypatch.setattr(management_module, "_list_pending_update_paths",
                        lambda current_commit, target_commit: [*blocked, "src/runtime.py"])
    monkeypatch.setattr(management_module, "_resolve_target_commit", lambda tracking_branch: "b" * 40)

    with TestClient(app) as client:
        response = client.post("/api/v1/system/runtime-update")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "manual_update_required"
    assert data["scheduled"] is False
    assert data["pending_paths_count"] == len(blocked) + 1
    assert data["blocked_paths"] == blocked
    assert data["warnings"]


def test_runtime_update_blocks_all_installed_recovery_bundle_leaves():
    from src.project_data.station_recovery import bundle_leaves

    leaves = bundle_leaves(management_module._REPO_ROOT)
    assert leaves
    assert management_module._blocked_gcs_update_paths([
        *leaves, "src/fleet_telemetry_paths.py", "src/settings/runtime.py",
    ]) == leaves


def test_read_only_station_approval_retains_previous_source_until_matched_relaunch(tmp_path, monkeypatch):
    deps = _make_deps()
    deps.Params.GCS_COMMAND_STATE_DIR = str(tmp_path)
    monkeypatch.setattr(management_module, "_REPO_ROOT", tmp_path / "source")
    journal = StationSoftwareUpdates(tmp_path, tmp_path / "source")
    app = FastAPI()
    app.include_router(create_management_router(deps))
    before = GCSRunningSoftware(
        launch_id=uuid4(), commit="a" * 40, branch="main", tracked_changes=False,
        repository="github.com/team/mds", source_ref="refs/heads/main",
    )
    after = before.model_copy(update={"launch_id": uuid4(), "commit": "b" * 40})
    with TestClient(app) as client:
        assert client.get(GCS_SOFTWARE_APPROVAL_ROUTE).json() is None
        journal.begin(before, after.commit)
        pending = client.get(GCS_SOFTWARE_APPROVAL_ROUTE)
        assert pending.headers["cache-control"] == "no-store"
        assert pending.json() == {
            "approval_id": str(before.launch_id), "repository": before.repository,
            "source_ref": before.source_ref, "branch": before.branch, "commit": before.commit,
        }
        wrong_source = after.model_copy(update={"repository": "github.com/other/mds"})
        assert journal.observe_startup(wrong_source).phase == "unconfirmed"
        assert client.get(GCS_SOFTWARE_APPROVAL_ROUTE).json() == pending.json()
        journal.begin(before, after.commit)
        assert journal.observe_startup(after).phase == "verified"
        assert client.get(GCS_SOFTWARE_APPROVAL_ROUTE).json()["commit"] == after.commit
        assert client.post(GCS_SOFTWARE_APPROVAL_ROUTE).status_code == 405


def test_management_router_save_gcs_config_rejects_conflicting_mode_inputs(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(tmp_path / "gcs.env"))

    with TestClient(app) as client:
        response = client.put("/api/v1/system/gcs-config", json={"mode": "real", "sim_mode": True})

    assert response.status_code == 422
    assert response.json()["detail"] == "mode and sim_mode describe different runtime modes"


def test_management_router_env_registry_and_gcs_env(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    gcs_env.write_text("MDS_MODE=real\nGCS_PORT=5030\nMDS_AUTH_ENABLED=false\nMDS_GCS_API_TOKEN=legacy\n", encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))

    with TestClient(app) as client:
        registry_response = client.get("/api/v1/system/env/registry")
        env_response = client.get("/api/v1/system/env/gcs")

    assert registry_response.status_code == 200
    registry_data = registry_response.json()
    registry_entries = {entry["name"]: entry for entry in registry_data["entries"]}
    assert registry_entries["MDS_ULOG_DOWNLOAD_MAX_JOBS"]["params_attribute"] == "ULOG_DOWNLOAD_MAX_JOBS"
    assert registry_data["version"] >= 1
    assert any(entry["name"] == "MDS_AUTH_ENABLED" for entry in registry_data["entries"])

    assert env_response.status_code == 200
    env_data = env_response.json()
    port = next(entry for entry in env_data["values"] if entry["name"] == "MDS_GCS_API_PORT")
    assert port["params_attribute"] == "gcs_api_port"
    assert port["group_label"] == "Runtime"
    assert port.get("effective_value") is None
    assert env_data["config_path"] == str(gcs_env)
    assert "MDS_GCS_API_TOKEN" in env_data["unknown_keys"]
    assert "GCS_PORT" in env_data["deprecated_keys"]
    mode_entry = next(entry for entry in env_data["values"] if entry["name"] == "MDS_MODE")
    assert mode_entry["value"] == "real"
    assert mode_entry["editable"] is True
    assert mode_entry["allowed_values"] == ["real", "sitl"]
    agent_entry = next(entry for entry in env_data["values"] if entry["name"] == "MDS_AGENT_ACTION_CIRCUIT_BREAKER")
    assert agent_entry["scope"] == "agent"
    assert agent_entry["value_type"] == "boolean"
    assert agent_entry["ui_visibility"] == "operator"


@pytest.mark.parametrize("legacy_value", ["false", "true"])
def test_gcs_retained_setting_is_informational(monkeypatch, tmp_path, legacy_value):
    config = tmp_path / "gcs.env"
    original = f"MDS_GIT_AUTO_PUSH={legacy_value}\n"
    config.write_text(original)
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(config))
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        response = client.get("/api/v1/system/env/gcs")
        assert response.status_code == 200
        assert response.json()["deprecated_keys"] == ["MDS_GIT_AUTO_PUSH"]
        assert response.json()["warnings"] == []
        assert config.read_text() == original
        config.write_text(original + "GCS_PORT=5030\n")
        response = client.get("/api/v1/system/env/gcs")
        assert any("MDS_GCS_API_PORT" in warning for warning in response.json()["warnings"])


def test_reserved_auth_settings_are_not_editable(monkeypatch, tmp_path):
    keys = ("MDS_AUTH_ALLOWED_CIDRS", "MDS_AUTH_TRUSTED_PROXY_CIDRS")
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    file = tmp_path / "gcs.env"
    original = "\n".join(f"{key}=192.0.2.0/24" for key in keys) + "\n"
    file.write_text(original)
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(file))
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        endpoint = "/api/v1/system/env/gcs"
        data = client.get(endpoint).json()
        assert set(data["deprecated_keys"]) == set(keys)
        assert all(row["name"] not in keys for row in data["values"])
        assert len(data["warnings"]) == 1
        assert "deployment" in data["warnings"][0]
        for key in keys:
            for dry_run in (True, False):
                response = client.put(endpoint, json={"dry_run": dry_run, "updates": {key: "192.0.2.0/24"}})
                assert response.status_code == 422
        assert file.read_text() == original
        file.write_text("\n".join(f"{key}=" for key in keys) + "\n")
        assert client.get(endpoint).json()["warnings"] == []
        for key in keys:
            with monkeypatch.context() as running:
                running.setenv(key, "192.0.2.0/24")
                warnings = client.get(endpoint).json()["warnings"]
                assert warnings == data["warnings"]
                assert "192.0.2.0/24" not in warnings[0]
        assert client.get(endpoint).json()["warnings"] == []


def test_management_router_gcs_env_update_validates_and_persists(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    gcs_env = tmp_path / "gcs.env"
    gcs_env.write_text("MDS_MODE=real\nMDS_AUTH_ENABLED=false\n", encoding="utf-8")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))

    with TestClient(app) as client:
        dry_run = client.put(
            "/api/v1/system/env/gcs",
            json={"dry_run": True, "updates": {"MDS_AUTH_ENABLED": True}},
        )
        response = client.put(
            "/api/v1/system/env/gcs",
            json={
                "updates": {
                    "MDS_AUTH_ENABLED": True,
                    "MDS_AUTH_SESSION_TTL_HOURS": "24",
                    "MDS_AGENT_PROVIDER": "mock",
                    "MDS_AGENT_ACTION_CIRCUIT_BREAKER": True,
                }
            },
        )

    assert dry_run.status_code == 200
    assert dry_run.json()["changed_keys"] == []
    assert dry_run.json()["restart_required"] is True

    assert response.status_code == 200
    data = response.json()
    assert data["changed_keys"] == [
        "MDS_AUTH_ENABLED",
        "MDS_AUTH_SESSION_TTL_HOURS",
        "MDS_AGENT_PROVIDER",
        "MDS_AGENT_ACTION_CIRCUIT_BREAKER",
    ]
    assert data["restart_required"] is True
    assert "MDS_AUTH_ENABLED=true" in gcs_env.read_text(encoding="utf-8")
    assert "MDS_AUTH_SESSION_TTL_HOURS=24" in gcs_env.read_text(encoding="utf-8")
    assert "MDS_AGENT_PROVIDER=mock" in gcs_env.read_text(encoding="utf-8")
    assert "MDS_AGENT_ACTION_CIRCUIT_BREAKER=true" in gcs_env.read_text(encoding="utf-8")


@pytest.mark.parametrize(("running", "saved", "pending"), [
    (10, "20", True), (20, None, True), (20, "20", False), (10, None, False),
])
def test_env_apply_uses_running_and_saved_project_settings(monkeypatch, tmp_path, running, saved, pending):
    from src.settings.gcs_preferences import resolve_gcs_settings

    deps = _make_deps()
    baseline = SimpleNamespace()
    current = resolve_gcs_settings(baseline, {"MDS_GCS_GIT_STATUS_POLL_INTERVAL_SEC": running})
    deps.background_services = SimpleNamespace(settings_restart_required=lambda overrides:
        current.values != resolve_gcs_settings(baseline, overrides).values)
    deps.get_project_service = Mock(return_value=None)
    key = "MDS_GCS_GIT_STATUS_POLL_INTERVAL_SEC"
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(tmp_path / "gcs.env"))
    monkeypatch.setattr(management_module, "current_gcs_overrides", lambda service: {} if saved is None else {key: saved})
    schedule = Mock(return_value=True)
    monkeypatch.setattr(management_module, "_schedule_gcs_restart", schedule)
    app = FastAPI()
    app.include_router(create_management_router(deps))
    with TestClient(app) as client:
        response = client.post("/api/v1/system/env/gcs/apply")
        host_write = client.put("/api/v1/system/env/gcs", json={"updates": {key: 20}})
    assert response.status_code == 200
    assert response.json()["scheduled"] is pending
    assert schedule.call_count == int(pending)
    deps.get_project_service.assert_called_once_with(create=False)
    assert host_write.status_code == 422
    assert not (tmp_path / "gcs.env").exists()


def test_restart_checks_transport_capacity_and_rejects_a_second_installation_editor(monkeypatch, tmp_path):
    from app_fastapi import BackgroundServices
    from src.settings.gcs_preferences import resolve_gcs_settings

    key = "MDS_GCS_FLEET_RPC_CONCURRENCY"
    saved = {key: "6"}
    deps = _make_deps()
    deps.background_services = BackgroundServices()
    deps.background_services.configure_runtime(resolve_gcs_settings(SimpleNamespace(), {key: "3"}))
    deps.get_project_service = Mock(return_value=None)
    monkeypatch.setattr(management_module, "current_gcs_overrides", lambda _: saved)
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(tmp_path / "gcs.env"))
    schedule = Mock(return_value=True)
    monkeypatch.setattr(management_module, "_schedule_gcs_restart", schedule)
    app = FastAPI()
    app.include_router(create_management_router(deps))
    with TestClient(app) as client:
        changed = client.post("/api/v1/system/env/gcs/apply")
        assert changed.status_code == 200 and changed.json()["scheduled"] is True
        saved[key] = "3"
        same = client.post("/api/v1/system/env/gcs/apply")
        assert same.status_code == 200 and same.json()["status"] == "no_restart_required"
        installation_write = client.put("/api/v1/system/env/gcs", json={"updates": {key: 6}})
        assert installation_write.status_code == 422
    assert schedule.call_count == 1
    assert not (tmp_path / "gcs.env").exists()


def test_management_router_gcs_env_update_rejects_unknown_or_unsafe(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(tmp_path / "gcs.env"))

    with TestClient(app) as client:
        unknown = client.put("/api/v1/system/env/gcs", json={"updates": {"GCS_PORT": 5030}})
        retired = client.put("/api/v1/system/env/gcs", json={"updates": {"MDS_GIT_AUTO_PUSH": True}})
        raw_secret = client.put("/api/v1/system/env/gcs", json={"updates": {"MDS_GCS_API_TOKEN": "raw"}})
        node_key = client.put("/api/v1/system/env/gcs", json={"updates": {"MDS_HW_ID": 2}})

    assert unknown.status_code == 422
    assert "deprecated" in unknown.json()["detail"]
    assert "MDS_GCS_API_PORT" in unknown.json()["detail"]
    assert retired.status_code == 422
    assert "deprecated" in retired.json()["detail"]
    assert raw_secret.status_code == 422
    assert "not registered" in raw_secret.json()["detail"]
    assert node_key.status_code == 422
    assert "node key" in node_key.json()["detail"]


def test_management_router_fleet_env_plan_validates_node_keys_without_mutation():
    deps = _make_deps()
    registry_hash = management_module.load_env_registry().content_hash
    deps.git_status_data_all_drones = {
        "1": {
            "env_runtime": {
                "status_source": "local",
                "registry_version": 1,
                "registry_hash": registry_hash,
                "local_env_present": True,
                "unknown_keys": [],
                "deprecated_keys": [],
            }
        }
    }
    app = FastAPI()
    app.include_router(create_management_router(deps))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/system/env/fleet/plan",
            json={
                "target_hw_ids": [1, 2],
                "updates": {"MDS_GCS_API_TOKEN_FILE": "/root/.mds/keys/gcs_api_token"},
            },
        )

    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["dry_run"] is True
    assert data["mutation_enabled"] is False
    assert data["validated_keys"] == ["MDS_GCS_API_TOKEN_FILE"]
    assert data["target_count"] == 2
    assert data["blocked_count"] == 1
    node_status = {item["hw_id"]: item["status"] for item in data["node_plans"]}
    assert node_status == {"1": "planned", "2": "unavailable"}


def test_management_router_fleet_env_plan_rejects_gcs_or_unknown_keys():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    with TestClient(app) as client:
        gcs_key = client.post("/api/v1/system/env/fleet/plan", json={"updates": {"MDS_AUTH_ENABLED": True}})
        unknown = client.post("/api/v1/system/env/fleet/plan", json={"updates": {"MDS_GCS_API_TOKEN": "raw"}})

    assert gcs_key.status_code == 422
    assert "cannot be planned for fleet-node env" in gcs_key.json()["detail"]
    assert unknown.status_code == 422
    assert "not registered" in unknown.json()["detail"]


def test_management_router_runtime_status_uses_live_runtime_and_profile(monkeypatch, tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    gcs_env = tmp_path / "gcs.env"
    gcs_env.write_text("MDS_MODE=real\n", encoding="utf-8")
    token_file = tmp_path / "token.txt"
    token_file.write_text("demo", encoding="utf-8")

    monkeypatch.setattr(
        management_module,
        "resolve_runtime_mode",
        lambda: SimpleNamespace(mode="real", sim_mode=False, source="env:MDS_MODE"),
    )
    monkeypatch.setattr(
        management_module,
        "load_deployment_profile",
        lambda: SimpleNamespace(
            profile_id="customer-alpha",
            source="file:/tmp/deployment.env",
            connectivity_backend="smart-wifi-manager",
            smart_wifi_manager_repo_url_https="https://github.com/demo/smart-wifi-manager.git",
            smart_wifi_manager_ref="v1.2.3",
            smart_wifi_manager_mode="fleet-merge",
            smart_wifi_manager_import_mode="merge",
            smart_wifi_manager_install_dir="/opt/demo-smartwifi",
            smart_wifi_manager_dashboard_listen="0.0.0.0:9080",
            smart_wifi_manager_profile_path="deployment/connectivity/demo/profile.json",
            mavlink_management_mode="fleet-merge",
            mavlink_anywhere_repo_url_https="https://github.com/demo/mavlink-anywhere.git",
            mavlink_anywhere_ref="v9.9.9",
            mavlink_anywhere_install_dir="/opt/demo-mavlink",
            mavlink_anywhere_dashboard_listen="0.0.0.0:9070",
            mavlink_anywhere_skip_dashboard=False,
        ),
    )
    monkeypatch.setattr(
        management_module,
        "_build_mavlink_runtime_status",
        lambda profile: {
            "status_source": "script",
            "management_mode": profile.mavlink_management_mode,
            "repo_url": profile.mavlink_anywhere_repo_url_https,
            "ref": profile.mavlink_anywhere_ref,
            "repo_web_url": "https://github.com/demo/mavlink-anywhere/tree/v9.9.9",
            "install_dir": profile.mavlink_anywhere_install_dir,
            "install_dir_present": True,
            "runtime_present": True,
            "runtime_head": "abc1234",
            "router_binary_present": True,
            "router_service_status": "active",
            "dashboard_enabled": True,
            "dashboard_listen": profile.mavlink_anywhere_dashboard_listen,
            "dashboard_service_status": "active",
        },
    )
    monkeypatch.setattr(
        management_module,
        "_build_connectivity_runtime_status",
        lambda profile: {
            "status_source": "script",
            "backend": profile.connectivity_backend,
            "repo_url": profile.smart_wifi_manager_repo_url_https,
            "ref": profile.smart_wifi_manager_ref,
            "repo_web_url": "https://github.com/demo/smart-wifi-manager/tree/v1.2.3",
            "install_dir": profile.smart_wifi_manager_install_dir,
            "install_dir_present": True,
            "mode": profile.smart_wifi_manager_mode,
            "import_mode": profile.smart_wifi_manager_import_mode,
            "profile_path": "/tmp/demo-profile.json",
            "profile_present": True,
            "dashboard_listen": profile.smart_wifi_manager_dashboard_listen,
            "service_status": "active",
        },
    )
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(gcs_env))
    monkeypatch.setenv("MDS_INSTALL_DIR", "/opt/demo-gcs")
    monkeypatch.setenv("MDS_GIT_AUTH_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("MDS_GIT_SSH_KEY_FILE", raising=False)
    request_loop_thread = threading.get_ident()

    def instance_count(_deps):
        # The ASGI test client runs the request loop on this test's thread.
        assert threading.get_ident() != request_loop_thread
        return 3

    monkeypatch.setattr(management_module, "_list_sitl_instance_count", instance_count)
    deps.get_gcs_git_report = lambda: {
        "branch": "customer-demo",
        "commit": "abcdef12",
        "remote_url": "https://github.com/demo/customer-mds.git",
        "tracking_branch": "origin/customer-demo",
        "status": "clean",
        "commits_ahead": 0,
        "commits_behind": 2,
    }

    with TestClient(app) as client:
        response = client.get("/api/v1/system/runtime-status")

    assert response.status_code == 200
    data = response.json()
    assert data["version"] == "5.2"
    assert data["mode"] == "real"
    assert data["mode_source"] == "env:MDS_MODE"
    assert data["configured_mode"] == "real"
    assert data["configured_sim_mode"] is False
    assert data["repo_url"] == "https://github.com/demo/customer-mds.git"
    assert data["repo_branch"] == "customer-demo"
    assert data["repo_access_mode"] == "https_token_file"
    assert data["configured_git_auto_push"] is False
    assert data["restart_required"] is False
    assert data["sitl_instance_count"] == 3
    assert data["gcs_config_path"] == str(gcs_env)
    assert data["gcs_config_present"] is True
    assert data["git_auth_token_file"] == str(token_file)
    assert data["git_auth_token_file_readable"] is True
    assert data["git_auth_health"]["status"] == "healthy"
    assert data["repo_sync_status"]["update_readiness"] == "ready_to_fast_forward"
    assert data["repo_sync_status"]["fast_forward_update_available"] is True
    assert data["fleet_defaults"]["connectivity_backend"] == "smart-wifi-manager"
    assert data["fleet_defaults"]["smart_wifi_manager_mode"] == "fleet-merge"
    assert data["fleet_defaults"]["mavlink_anywhere_ref"] == "v9.9.9"
    assert data["mavlink_runtime"]["router_service_status"] == "active"
    assert data["connectivity_runtime"]["service_status"] == "active"
    assert data["docs"]["mds_init_setup"] == "https://github.com/demo/customer-mds/blob/customer-demo/docs/guides/mds-init-setup.md"


def test_management_router_save_gcs_config_rejects_non_object_payload():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    with TestClient(app) as client:
        response = client.put("/api/v1/system/gcs-config", json=["not", "an", "object"])

    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "model_attributes_type"


def test_management_router_get_network_info_uses_live_dependency_after_router_creation():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_management_router(deps))

    replacement = Mock(return_value=[{"hw_id": "9", "ethernet": {"interface": "eth0"}}])
    deps.get_network_info_from_heartbeats = replacement

    with TestClient(app) as client:
        response = client.get("/api/v1/fleet/network-details")

    assert response.status_code == 200
    replacement.assert_called_once()
    assert response.json()[0]["hw_id"] == "9"


def test_gcs_settings_review_distinguishes_saved_default_effective_and_partial_save(monkeypatch, tmp_path):
    url = "/api/v1/system/env/gcs"
    key = "MDS_ULOG_PROXY_TIMEOUT_SEC"
    file = tmp_path / "station.env"
    file.write_text("MDS_MODE=real\nMDS_PRIVATE_EXTRA=private-sentinel\n")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(file))
    monkeypatch.setenv(key, "45")
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        baseline = client.get(url).json()
        entry = next(item for item in baseline["values"] if item["name"] == key)
        assert not entry["value_present"]
        assert entry["effective_value"] == "45.0" and entry["effective_source"] == "process"
        assert entry["default"] == 30 and entry["exclusive_minimum"] == 0
        assert next(item for item in baseline["values"] if item["name"] == "MDS_MODE")["effective_source"] is None
        updates = {key: 30, "MDS_MODE": "real", "MDS_AUTH_ENABLED": True}
        plan = client.put(url, json=dict(updates=updates, dry_run=True, expected_revision=baseline["revision"])).json()
        assert plan["revision"] == baseline["revision"]
        assert plan["changes"] == [
            dict(name=key, before=None, before_present=False, after="30.0"),
            dict(name="MDS_AUTH_ENABLED", before=None, before_present=False, after="true"),
        ]
        saved = client.put(url, json=dict(updates={key: "30.0"}, expected_revision=plan["revision"])).json()
        assert saved["changes"] == plan["changes"][:1] and saved["changed_keys"] == [key]
        current = client.get(url).json()
        assert current["revision"] == saved["revision"] != plan["revision"]
        entry = next(item for item in current["values"] if item["name"] == key)
        assert entry["effective_value"] == "45.0" and entry["value"] == "30.0"
        assert "MDS_AUTH_ENABLED" not in file.read_text()
        assert "private-sentinel" not in str([baseline, plan, saved, current])
        noop = client.put(url, json=dict(updates={key: 30}, dry_run=True, expected_revision=saved["revision"])).json()
        assert noop["changes"] == [] and not noop["restart_required"]


def test_sign_in_duration_review_and_running_readback(monkeypatch, tmp_path):
    url = "/api/v1/system/env/gcs"
    key = "MDS_AUTH_SESSION_TTL_HOURS"
    config = tmp_path / "gcs.env"
    original = f"# Existing station\n{key}=721\n"
    config.write_text(original)
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(config))
    monkeypatch.setenv(key, "721")
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        def read():
            data = client.get(url).json()
            return next(row for row in data["values"] if row["name"] == key), data["revision"]

        legacy, revision = read()
        for value in (0, 721, 1.5, None, "", True):
            for dry_run in (True, False):
                response = client.put(url, json=dict(updates={key: value}, dry_run=dry_run, expected_revision=revision))
                assert response.status_code == 422
                assert config.read_text() == original
        assert legacy["value"] == "721" and legacy["effective_value"] == "720"
        assert (legacy["minimum"], legacy["maximum"], legacy["default"]) == (1, 720, 12)
        for value in (1, 7, 720):
            response = client.put(url, json=dict(updates={key: value}, dry_run=True, expected_revision=revision))
            assert response.status_code == 200 and response.json()["restart_required"]
        assert config.read_text() == original
        saved = client.put(url, json=dict(updates={key: 7}, expected_revision=revision))
        assert saved.status_code == 200 and saved.json()["changed_keys"] == [key]
        current, new_revision = read()
        assert current["value"] == "7" and current["effective_value"] == "720"
        assert new_revision != revision
        stale = client.put(url, json=dict(updates={key: 8}, expected_revision=revision))
        assert stale.status_code == 409 and config.read_text() == f"# Existing station\n{key}=7\n"
        for raw, expected in (("7", ("7", "process")), ("12", ("12", "process")), ("invalid", ("12", "default"))):
            monkeypatch.setenv(key, raw)
            row, _ = read()
            assert (row["effective_value"], row["effective_source"]) == expected
        monkeypatch.delenv(key)
        row, _ = read()
        assert (row["effective_value"], row["effective_source"]) == ("12", "default")


@pytest.mark.parametrize(("key", "legacy_on", "legacy_off", "default"), [
    ("MDS_AUTH_ENABLED", " YES ", "off", False),
    ("MDS_AUTH_SECURE_COOKIES", "on", "disabled", False),
    ("MDS_AUTH_CSRF_ENABLED", "enabled", "0", True),
])
def test_browser_auth_settings_report_saved_and_running_policy(monkeypatch, tmp_path, key, legacy_on, legacy_off, default):
    endpoint = "/api/v1/system/env/gcs"
    config = tmp_path / "gcs.env"
    config.write_text(f"{key}='{legacy_on}'\n")
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(config))
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        def read():
            response = client.get(endpoint)
            assert response.status_code == 200
            data = response.json()
            return next(row for row in data["values"] if row["name"] == key), data["revision"]

        for raw, value, source in (
            (legacy_on, "true", "process"),
            (legacy_off, "false", "process"),
            ("invalid", str(default).lower(), "default"),
            ("", str(default).lower(), "default"),
            (None, str(default).lower(), "default"),
        ):
            if raw is None:
                monkeypatch.delenv(key)
            else:
                monkeypatch.setenv(key, raw)
            row, _ = read()
            assert row["value"] == legacy_on
            assert row["default"] is default
            assert (row["effective_value"], row["effective_source"]) == (value, source)

        monkeypatch.setenv(key, legacy_on)
        _, revision = read()
        payload = {"updates": {key: False}, "expected_revision": revision}
        preview = client.put(endpoint, json={**payload, "dry_run": True})
        assert preview.status_code == 200 and preview.json()["restart_required"]
        assert config.read_text() == f"{key}='{legacy_on}'\n"
        result = client.put(endpoint, json=payload)
        assert result.status_code == 200 and result.json()["changed_keys"] == [key]
        row, _ = read()
        assert row["value"] == "false" and row["effective_value"] == "true"
        assert config.read_text() == f"{key}=false\n"
        monkeypatch.setenv(key, "false")
        row, _ = read()
        assert (row["effective_value"], row["effective_source"]) == ("false", "process")


def test_stale_station_reviews_never_write_across_file_mode_or_station_changes(monkeypatch, tmp_path):
    url = "/api/v1/system/env/gcs"
    first = tmp_path / "one.env"
    second = tmp_path / "two.env"
    alias = tmp_path / "gcs.env"
    original = "# station\nMDS_MODE=real\n"
    first.write_text(original)
    second.write_text(original)
    alias.symlink_to(first)
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(alias))
    monkeypatch.setenv("MDS_MODE", "real")
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        def review():
            return dict(updates={"MDS_MODE": "sitl"}, expected_revision=client.get(url).json()["revision"])

        request = review()
        first.write_text(original + "# external edit\n")
        for dry_run in (True, False):
            assert client.put(url, json={**request, "dry_run": dry_run}).status_code == 409
        assert first.read_text() == original + "# external edit\n"

        request = review()
        second.write_bytes(first.read_bytes())
        alias.unlink()
        alias.symlink_to(second)
        assert client.put(url, json=request).status_code == 409
        request = review()
        monkeypatch.setenv("MDS_MODE", "sitl")
        assert client.put(url, json=request).status_code == 409
        assert first.read_bytes() == second.read_bytes()
        request = review()
        second.unlink()
        assert client.put(url, json=request).status_code == 409
        assert alias.is_symlink() and not second.exists()
        missing = tmp_path / "missing-dir" / "gcs.env"
        monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(missing))
        assert client.put(url, json=request).status_code == 409
        assert not missing.parent.exists()


def test_gcs_review_allows_only_one_concurrent_save_from_baseline(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    url = "/api/v1/system/env/gcs"
    file = tmp_path / "station.env"
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(file))
    app = FastAPI()
    app.include_router(create_management_router(_make_deps()))
    with TestClient(app) as client:
        rev = client.get(url).json()["revision"]
        assert not file.exists()

    def save(value):
        with TestClient(app) as client:
            return client.put(url, json=dict(updates={"MDS_ULOG_PROXY_TIMEOUT_SEC": value}, expected_revision=rev))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, (31, 32)))
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result.json() for result in results if result.status_code == 200)
    assert f"MDS_ULOG_PROXY_TIMEOUT_SEC={winner['changes'][0]['after']}\n" in file.read_text()
