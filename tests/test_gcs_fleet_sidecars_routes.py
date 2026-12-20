import json
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI
import pytest

import api_routes.fleet_sidecars as fleet_sidecars
from api_routes.fleet_sidecars import create_fleet_sidecars_router
from src.project_data.contracts import content_digest
from tests.conftest import SyncASGITestClient

MUTATION_HEADERS = {"x-fleet-ops-token": "test-token"}


def _make_deps(tmp_path, runtime=None):
    runtime = runtime or {
        "tool": "smart-wifi-manager",
        "service_state": "active",
        "mode": "fleet-merge",
        "drift_state": "in_sync",
        "installed_ref": "v2.1.11",
        "profile_source": "node-local",
        "desired_hash": "desiredhash",
        "local_hash": "localhash",
        "profile_summary": {
            "network_count": 2,
            "profiles": [
                {"id": "field", "ssid": "Demo Field", "priority": 90, "secret_status": "stored"},
                {"id": "backup", "ssid": "Demo Backup", "priority": 10, "secret_status": "external file"},
            ],
        },
        "dashboard_access_mode": "direct",
        "dashboard_url": "http://198.51.100.11:9080/",
        "dashboard_listen": "0.0.0.0:9080",
    }
    return SimpleNamespace(
        BASE_DIR=str(tmp_path),
        Params=SimpleNamespace(TELEMETRY_POLLING_TIMEOUT=5),
        load_config=lambda: [{"hw_id": "1", "pos_id": 1, "ip": "198.51.100.11"}],
        get_all_heartbeats=lambda: {"1": {"timestamp": int(time.time() * 1000)}},
        git_status_data_all_drones={"1": {"connectivity_runtime": runtime}},
        data_lock_git_status=threading.Lock(),
    )


def _client(deps, monkeypatch):
    monkeypatch.setenv("MDS_FLEET_OPS_MUTATION_TOKEN", "test-token")
    fleet_sidecars._jobs.clear()
    app = FastAPI()
    app.include_router(create_fleet_sidecars_router(deps))
    return SyncASGITestClient(app)


def test_fleet_sidecar_table_uses_last_known_runtime(monkeypatch, tmp_path):
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.get("/api/v1/fleet/sidecars/smart-wifi-manager")

    assert response.status_code == 200
    row = response.json()["rows"][0]
    assert row["hw_id"] == "1"
    assert row["service_state"] == "active"
    assert row["mode"] == "fleet-merge"
    assert row["station_policy_mode"] is None
    assert row["reported_policy_mode"] == "fleet-merge"
    assert row["desired_hash"] == "desiredhash"
    assert row["local_hash"] == "localhash"
    assert row["drift_state"] == "in_sync"
    assert row["profile_count"] == 2
    assert [profile["ssid"] for profile in row["profiles"]] == ["Demo Field", "Demo Backup"]
    assert row["presence"]["state"] == "online"


@pytest.mark.parametrize("explicit_url", [None, "http://198.51.100.11:9080/settings"])
def test_fleet_sidecar_generated_dashboard_url_preserves_root_path(monkeypatch, tmp_path, explicit_url):
    runtime = {"dashboard_listen": "0.0.0.0:9080", "dashboard_url": explicit_url}
    client = _client(_make_deps(tmp_path, runtime), monkeypatch)

    row = client.get("/api/v1/fleet/sidecars/smart-wifi-manager").json()["rows"][0]

    assert row["dashboard"]["url"] == (explicit_url or "http://198.51.100.11:9080/")
    assert row["dashboard"]["access_mode"] == "direct"


def test_requested_ref_never_substitutes_for_running_dashboard(monkeypatch, tmp_path):
    runtime = {"ref": "v2.2.4", "installed_ref": "v2.2.4", "dashboard_version": "v2.1.14"}
    client = _client(_make_deps(tmp_path, runtime), monkeypatch)
    url = "/api/v1/fleet/sidecars/smart-wifi-manager"
    row = client.get(url).json()["rows"][0]
    assert (row["requested_ref"], row["dashboard_version"]) == ("v2.2.4", "v2.1.14")
    del runtime["dashboard_version"]
    assert client.get(url).json()["rows"][0]["dashboard_version"] is None


@pytest.mark.parametrize(("present", "reported_count", "count"), [
    (None, None, None), (None, 0, None), (False, 0, None), (True, 0, 0), (None, 5, 5), (True, 5, 5),
])
def test_fleet_mavlink_table_preserves_observed_count_and_infers_local_only(monkeypatch, tmp_path, present, reported_count, count):
    deps = _make_deps(tmp_path)
    deps.git_status_data_all_drones = {"1": {"mavlink_runtime": {
        "dashboard_enabled": True, "dashboard_listen": "127.0.0.1:9070", "dashboard_service_status": "active",
        "profile_summary": {"router_config_present": present, "endpoint_count": reported_count,
                            "source_count": 0, "endpoints": [], "sources": []},
    }}}
    response = _client(deps, monkeypatch).get("/api/v1/fleet/sidecars/mavlink-anywhere")
    assert response.status_code == 200
    row = response.json()["rows"][0]
    assert row["profile_count"] == count
    assert row["dashboard"] == {"access_mode": "local_only", "url": None, "port": 9070, "listen": "127.0.0.1:9070"}


def test_fleet_sidecar_baseline_is_redacted(monkeypatch, tmp_path):
    baseline = tmp_path / "deployment/connectivity/smart-wifi-manager/profile.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text(
        '{"profiles":[{"id":"field","ssid":"DemoField","priority":100,"password":"redacted-demo-value"}]}',
        encoding="utf-8",
    )
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.get("/api/v1/fleet/sidecars/smart-wifi-manager/baseline")

    assert response.status_code == 200
    data = response.json()
    assert data["present"] is True
    assert data["profile_count"] == 1
    assert data["profiles"][0]["connection_name"] == ""
    assert data["profiles"][0]["disabled"] is False
    assert data["profiles"][0]["secret_status"] == "stored"
    assert "password" not in data["profiles"][0]
    assert "redacted-demo-value" not in response.text


def test_smart_wifi_hash_treats_service_mode_as_fleet_merge():
    fleet_profile = {
        "mode": "fleet-merge",
        "profiles": [{"id": "field", "ssid": "Demo Field", "priority": 90, "password": "one"}],
    }
    service_profile = {
        "mode": "manage",
        "profiles": [{"id": "field", "ssid": "Demo Field", "priority": 90, "password": "two"}],
    }

    assert fleet_sidecars._sanitized_hash("smart-wifi-manager", fleet_profile) == fleet_sidecars._sanitized_hash(
        "smart-wifi-manager",
        service_profile,
    )


def test_preferred_config_fleet_baseline_wins_over_legacy_path(monkeypatch, tmp_path):
    preferred = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    legacy = tmp_path / "deployment/connectivity/smart-wifi-manager/profile.json"
    preferred.parent.mkdir(parents=True)
    legacy.parent.mkdir(parents=True)
    preferred.write_text(
        '{"profiles":[{"id":"preferred","ssid":"PreferredDemo","priority":100,"password":"redacted-demo-value"}]}',
        encoding="utf-8",
    )
    legacy.write_text(
        '{"profiles":[{"id":"legacy","ssid":"LegacyDemo","priority":10,"password":"redacted-demo-value"}]}',
        encoding="utf-8",
    )
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.get("/api/v1/fleet/sidecars/smart-wifi-manager/baseline")

    assert response.status_code == 200
    data = response.json()
    assert data["path"] == "config/fleet-profiles/smart-wifi-manager/config.json"
    assert data["profiles"][0]["id"] == "preferred"
    assert "redacted-demo-value" not in response.text


def test_policy_apply_rejects_fleet_strict_without_advanced_ack(monkeypatch, tmp_path):
    client = _client(_make_deps(tmp_path), monkeypatch)
    dry_run = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/policy/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["1"], "mode": "fleet-strict"},
    )
    assert dry_run.status_code == 200

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/policy/apply",
        headers=MUTATION_HEADERS,
        json={
            "dry_run_id": dry_run.json()["job_id"],
            "confirmation": {
                "acknowledged_risks": True,
                "advanced_strict_ack": False,
                "confirmation_token": dry_run.json()["confirmation_token"],
            },
        },
    )

    assert response.status_code == 400
    assert "advanced confirmation" in response.text


def test_mutating_routes_require_operator_token(monkeypatch, tmp_path):
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/policy/dry-run",
        json={"node_ids": ["1"], "mode": "fleet-merge"},
    )

    assert response.status_code == 403


def test_reconcile_requires_explicit_selected_nodes(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={"mode": "fleet-merge"},
    )

    assert response.status_code == 400
    assert "select at least one node" in response.text


def test_reconcile_rejects_observe_and_local_modes(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)

    for mode in ("observe", "local"):
        response = client.post(
            "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
            headers=MUTATION_HEADERS,
            json={"node_ids": ["1"], "mode": mode},
        )

        assert response.status_code == 400
        assert "inspect-only" in response.text


def test_policy_requires_explicit_selected_nodes(monkeypatch, tmp_path):
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/policy/dry-run",
        headers=MUTATION_HEADERS,
        json={"mode": "observe"},
    )

    assert response.status_code == 400
    assert "select at least one node" in response.text


def test_policy_apply_persists_selected_mode(monkeypatch, tmp_path):
    client = _client(_make_deps(tmp_path), monkeypatch)
    dry_run = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/policy/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["1"], "mode": "observe"},
    )
    assert dry_run.status_code == 200

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/policy/apply",
        headers=MUTATION_HEADERS,
        json={
            "dry_run_id": dry_run.json()["job_id"],
            "confirmation": {
                "acknowledged_risks": True,
                "confirmation_token": dry_run.json()["confirmation_token"],
            },
        },
    )
    assert response.status_code == 200

    table = client.get("/api/v1/fleet/sidecars/smart-wifi-manager")
    assert table.status_code == 200
    row = table.json()["rows"][0]
    assert row["mode"] == "observe"
    assert row["station_policy_mode"] == "observe"
    assert row["reported_policy_mode"] == "fleet-merge"


def test_missing_companion_policy_is_unknown(monkeypatch, tmp_path):
    deps = _make_deps(tmp_path)
    deps.git_status_data_all_drones.clear()
    row = _client(deps, monkeypatch).get("/api/v1/fleet/sidecars/smart-wifi-manager").json()["rows"][0]
    assert row["mode"] == "fleet-merge"
    assert row["station_policy_mode"] is None
    assert row["reported_policy_mode"] is None


def test_reconcile_dry_run_rejects_caller_supplied_baseline(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={
            "node_ids": ["1"],
            "mode": "fleet-merge",
            "baseline": {"profiles": [{"id": "rogue", "ssid": "Rogue"}]},
        },
    )

    assert response.status_code == 422


def test_reconcile_dry_run_uses_node_api_sidecar_proxy(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"mode":"fleet-merge","interface":"wlan-fleet","profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)
    captured = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"dry_run_id": "node-plan", "confirmation_token": "node-token", "diff": {"drift_state": "in_sync"}}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["timeout"] = kwargs.get("timeout")
        return FakeResponse()

    monkeypatch.setattr(fleet_sidecars.requests, "post", fake_post)

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["1"], "mode": "fleet-merge"},
    )

    assert response.status_code == 200
    assert captured["url"] == "http://198.51.100.11:7070/api/v1/sidecars/smart-wifi-manager/profiles/import"
    assert response.json()["mode"] == "fleet-merge"
    assert captured["json"]["mode"] == "fleet-merge"
    assert captured["json"]["baseline"]["mode"] == "manage"
    assert "interface" not in captured["json"]["baseline"]
    assert captured["json"]["dry_run"] is True
    assert captured["timeout"] == 10
    assert response.json()["results"]["1"]["ok"] is True


def test_reconcile_apply_allows_node_proxy_reconcile_refresh_time(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)
    captured_timeouts = []

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, **kwargs):
        captured_timeouts.append((url, kwargs.get("timeout")))
        if url.endswith("/profiles/import"):
            return FakeResponse({"dry_run_id": "node-plan", "confirmation_token": "node-token"})
        return FakeResponse({"applied": True, "mds_reconcile_refresh": {"ok": True, "status": "success"}})

    monkeypatch.setattr(fleet_sidecars.requests, "post", fake_post)

    dry_run = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["1"], "mode": "fleet-merge"},
    )
    assert dry_run.status_code == 200

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/apply",
        headers=MUTATION_HEADERS,
        json={
            "dry_run_id": dry_run.json()["job_id"],
            "confirmation": {
                "acknowledged_risks": True,
                "confirmation_token": dry_run.json()["confirmation_token"],
            },
        },
    )

    assert response.status_code == 200
    assert captured_timeouts[-1] == (
        "http://198.51.100.11:7070/api/v1/sidecars/smart-wifi-manager/profiles/apply",
        90,
    )
    assert response.json()["results"]["1"]["ok"] is True


def test_reconcile_apply_rejects_expired_dry_run(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)
    dry_run = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["missing"], "mode": "fleet-merge"},
    )
    assert dry_run.status_code == 200
    fleet_sidecars._jobs[dry_run.json()["job_id"]]["created_at"] = int(time.time() * 1000) - fleet_sidecars.JOB_TTL_MS - 1

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/apply",
        headers=MUTATION_HEADERS,
        json={
            "dry_run_id": dry_run.json()["job_id"],
            "confirmation": {
                "acknowledged_risks": True,
                "confirmation_token": dry_run.json()["confirmation_token"],
            },
        },
    )

    assert response.status_code == 409
    assert "expired" in response.text


@pytest.mark.parametrize("updates", [{"ssid": "ChangedDemo"}, {"password": "replaced-fixture-value"}])
def test_reconcile_apply_rejects_changed_baseline(monkeypatch, tmp_path, updates):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    profile = {"id": "field", "ssid": "DemoField", "password": "original-fixture-value"}
    original = {"profiles": [profile]}
    baseline.write_text(json.dumps(original), encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)
    dry_run = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["missing"], "mode": "fleet-merge"},
    )
    assert dry_run.status_code == 200
    # Neither the credential nor a hash of the unredacted input is public.
    job = client.get(f"/api/v1/fleet/sidecars/jobs/{dry_run.json()['job_id']}")
    for response in (dry_run, job):
        assert profile["password"] not in response.text
        assert content_digest(original, ()) not in response.text

    changed = {"profiles": [{**profile, **updates}]}
    baseline.write_text(json.dumps(changed), encoding="utf-8")
    if "password" in updates:
        assert fleet_sidecars._sanitized_hash("smart-wifi-manager", original) == (
            fleet_sidecars._sanitized_hash("smart-wifi-manager", changed)
        )

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/apply",
        headers=MUTATION_HEADERS,
        json={
            "dry_run_id": dry_run.json()["job_id"],
            "confirmation": {
                "acknowledged_risks": True,
                "confirmation_token": dry_run.json()["confirmation_token"],
            },
        },
    )

    assert response.status_code == 409
    assert "baseline changed" in response.text


def test_table_and_job_responses_redact_runtime_secret_fields(monkeypatch, tmp_path):
    runtime = {
        "tool": "smart-wifi-manager",
        "service_state": "active",
        "mode": "fleet-merge",
        "drift_state": "in_sync",
        "profile_summary": {
            "network_count": 1,
            "profiles": [{"id": "field", "ssid": "Demo Field", "password": "redacted-demo-value"}],
            "password": "redacted-demo-value",
            "password_file": "/root/secret",
        },
        "operator_state": {"summary": "ok", "token": "redacted-demo-value"},
        "last_apply_result": {"status": "success", "confirmation_token": "redacted-demo-value"},
    }
    client = _client(_make_deps(tmp_path, runtime=runtime), monkeypatch)

    table = client.get("/api/v1/fleet/sidecars/smart-wifi-manager")

    assert table.status_code == 200
    body = table.text
    assert "redacted-demo-value" not in body
    assert "/root/secret" not in body
    row = table.json()["rows"][0]
    assert row["profile_summary"]["password"] == "redacted"
    assert row["profile_summary"]["password_file"] == "external file"
    assert row["profiles"][0]["password"] == "redacted"
    assert row["operator_state"]["token"] == "redacted"
    assert row["last_apply_result"]["confirmation_token"] == "redacted"


def test_mavlink_node_table_exposes_sanitized_sources_and_endpoints(monkeypatch, tmp_path):
    deps = _make_deps(tmp_path)
    deps.git_status_data_all_drones = {
        "1": {
            "mavlink_runtime": {
                "tool": "mavlink-anywhere",
                "service_state": "active",
                "mode": "local",
                "drift_state": "unmanaged",
                "dashboard_access_mode": "direct",
                "dashboard_listen": "0.0.0.0:9070",
                "profile_summary": {
                    "source_count": 1,
                    "endpoint_count": 1,
                    "sources": [
                        {"name": "px4", "type": "UartEndpoint", "device": "/dev/ttyS0", "baud": 921600, "role": "source"},
                    ],
                    "endpoints": [
                        {
                            "name": "gcs_vpn",
                            "type": "UdpEndpoint",
                            "mode": "normal",
                            "address": "192.0.2.10",
                            "port": 24550,
                            "token": "redacted-demo-value",
                        },
                    ],
                },
            }
        }
    }
    client = _client(deps, monkeypatch)

    response = client.get("/api/v1/fleet/sidecars/mavlink-anywhere")

    assert response.status_code == 200
    assert "redacted-demo-value" not in response.text
    row = response.json()["rows"][0]
    assert row["profile_count"] == 1
    assert row["sources"][0]["name"] == "px4"
    assert row["endpoints"][0]["name"] == "gcs_vpn"
    assert row["endpoints"][0]["token"] == "redacted"


def test_sidecar_error_details_are_sanitized(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"field","ssid":"DemoField"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)

    class FakeResponse:
        status_code = 400
        text = '{"password":"redacted-demo-value"}'

        def json(self):
            return {"error": "bad profile", "password": "redacted-demo-value"}

    monkeypatch.setattr(fleet_sidecars.requests, "post", lambda *args, **kwargs: FakeResponse())

    response = client.post(
        "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run",
        headers=MUTATION_HEADERS,
        json={"node_ids": ["1"], "mode": "fleet-merge"},
    )

    assert response.status_code == 200
    assert "redacted-demo-value" not in response.text
    assert response.json()["results"]["1"]["error"]["password"] == "redacted"


def test_mavlink_baseline_ignores_hardware_input_overlay_for_hash(monkeypatch, tmp_path):
    baseline = tmp_path / "deployment/mavlink-anywhere/profile.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text(
        """
        {
          "kind": "mavlink-anywhere-profile",
          "general": {"tcpServerPort": 5760, "reportStats": false},
          "endpoints": [
            {"name":"input","type":"UdpEndpoint","mode":"server","address":"0.0.0.0","port":14550,"enabled":true},
            {"name":"gcs_vpn","type":"UdpEndpoint","mode":"normal","address":"192.0.2.10","port":24550,"category":"gcs","enabled":true}
          ],
          "auth": {"token": "redacted-demo-value"}
        }
        """,
        encoding="utf-8",
    )
    deps = _make_deps(tmp_path)
    deps.git_status_data_all_drones = {
        "1": {
            "mavlink_runtime": {
                "tool": "mavlink-anywhere",
                "service_state": "active",
                "mode": "local",
                "drift_state": "in_sync",
                "dashboard_access_mode": "direct",
                "dashboard_listen": "0.0.0.0:9070",
            }
        }
    }
    client = _client(deps, monkeypatch)

    response = client.get("/api/v1/fleet/sidecars/mavlink-anywhere/baseline")

    assert response.status_code == 200
    data = response.json()
    assert data["present"] is True
    assert data["profile_count"] == 1
    assert [endpoint["name"] for endpoint in data["endpoints"]] == ["gcs_vpn"]
    assert "redacted-demo-value" not in response.text

    first_hash = data["hash"]
    baseline.write_text(
        baseline.read_text(encoding="utf-8").replace('"address":"0.0.0.0","port":14550', '"address":"127.0.0.1","port":14551'),
        encoding="utf-8",
    )
    second = client.get("/api/v1/fleet/sidecars/mavlink-anywhere/baseline")
    assert second.status_code == 200
    assert second.json()["hash"] == first_hash


@pytest.mark.parametrize('outcome', ['saved', 'rolled-back', 'native-unknown', 'timeout', 'changed-address', 'went-offline', 'old-companion'])
def test_managed_reconcile_uses_one_native_path(tmp_path, monkeypatch, outcome):
    root = tmp_path / 'station'
    root.mkdir()
    sidecar_dir = tmp_path / 'fleet-sidecars'
    sidecar_dir.mkdir(mode=0o700)
    sidecar = 'smart-wifi-manager'
    for name, value in ((f'{sidecar}.json', {'profiles': [{'id': 'demo', 'ssid': 'Demo'}]}),
                        (f'{sidecar}.policy.json', {'node_modes': {}})):
        path = sidecar_dir / name
        path.write_text(json.dumps(value))
        path.chmod(0o600)
    monkeypatch.setenv('MDS_FLEET_SIDECAR_DIR', str(sidecar_dir))
    deps = _make_deps(root)
    client = _client(deps, monkeypatch)
    calls = []

    def native_post(url, **kwargs):
        calls.append(url)
        assert '/managed-profiles/' in url
        action = url.rsplit('/', 1)[-1]
        if outcome == 'old-companion':
            return SimpleNamespace(status_code=404, json=lambda: {'detail': 'Not Found'})
        if action == 'apply' and outcome == 'timeout':
            raise fleet_sidecars.requests.Timeout('reply lost')
        receipt = {'managed_profile': True}
        if action == 'import':
            receipt.update(dry_run_id='native-test-id', confirmation_token='native-test-approval')
        elif outcome == 'rolled-back':
            receipt.update(applied=False, outcome='rolled_back', error='Previous Wi-Fi connection restored.')
        elif outcome == 'native-unknown':
            receipt.update(applied=False, outcome='unknown', error='Wi-Fi recovery could not be confirmed.')
        else:
            receipt['applied'] = True
        return SimpleNamespace(status_code=200, json=lambda: receipt)

    monkeypatch.setattr(fleet_sidecars.requests, 'post', native_post)
    route = f'/api/v1/fleet/sidecars/{sidecar}/reconcile'
    review = client.post(f'{route}/dry-run', json={'node_ids': ['1']}, headers=MUTATION_HEADERS).json()
    assert 'reviewed_addresses' not in review
    if outcome == 'changed-address':
        deps.load_config = lambda: [{'hw_id': '1', 'pos_id': 1, 'ip': '198.51.100.22'}]
    if outcome == 'went-offline':
        deps.get_all_heartbeats = lambda: {}
    result = client.post(f'{route}/apply', headers=MUTATION_HEADERS, json={
        'dry_run_id': review['job_id'], 'confirmation': {
            'acknowledged_risks': True, 'confirmation_token': review['confirmation_token'],
        },
    }).json()['results']['1']
    if outcome == 'rolled-back':
        replay = client.post(f'{route}/apply', headers=MUTATION_HEADERS, json={
            'dry_run_id': review['job_id'], 'confirmation': {
                'acknowledged_risks': True, 'confirmation_token': review['confirmation_token'],
            },
        })
        assert replay.status_code == 409
    if outcome == 'saved':
        assert result['ok'] and result['result']['applied']
    elif outcome == 'rolled-back':
        assert result == {'ok': False, 'outcome': 'rolled_back', 'error': 'Previous Wi-Fi connection restored.'}
    elif outcome == 'native-unknown':
        assert result == {'ok': False, 'outcome': 'unknown', 'error': 'Wi-Fi recovery could not be confirmed.'}
    elif outcome == 'timeout':
        assert not result['ok'] and result['outcome'] == 'unknown'
        assert 'Refresh the aircraft profile' in result['error']
    else:
        assert result['skipped'] and not result['ok']
        if outcome == 'old-companion':
            assert 'Update the companion' in result['error']
    assert len(calls) == (2 if outcome in {'saved', 'rolled-back', 'native-unknown', 'timeout'} else 1)


def test_shared_wifi_edits_remove_previous_and_imported_adapter_settings():
    previous = {"mode": "fleet-merge", "interface": "wlan-previous", "profiles": []}
    imported = {"interface": "wlan-source", "profiles": [{"id": "field", "ssid": "Field"}]}
    copied = fleet_sidecars._portable_baseline("smart-wifi-manager", imported, previous)
    edited = fleet_sidecars._edit_wifi_network(previous, fleet_sidecars.WifiNetworkEdit(ssid="Field", priority=100))
    for result in (copied, edited):
        assert "interface" not in result
        assert result["profiles"][0]["ssid"] == "Field"
    assert previous["interface"] == "wlan-previous"


@pytest.mark.parametrize("adapter", ["", "wlan0", "mac:00:11:22:33:44:55"])
def test_legacy_wifi_baseline_hash_excludes_board_adapter_but_keeps_networks(adapter):
    baseline = {"mode": "fleet-merge", "profiles": [{"id": "field", "ssid": "Field"}]}
    legacy = {**baseline, "interface": adapter}
    assert fleet_sidecars._sanitized_hash("smart-wifi-manager", legacy) == (
        fleet_sidecars._sanitized_hash("smart-wifi-manager", baseline)
    )
    changed = {**legacy, "profiles": [{"id": "field", "ssid": "Other"}]}
    assert fleet_sidecars._sanitized_hash("smart-wifi-manager", changed) != (
        fleet_sidecars._sanitized_hash("smart-wifi-manager", baseline)
    )


def test_legacy_apply_lost_proxy_reply_is_not_sent_to_raw_sidecar(monkeypatch, tmp_path):
    baseline = tmp_path / "config/fleet-profiles/smart-wifi-manager/config.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"profiles":[{"id":"demo","ssid":"Demo"}]}', encoding="utf-8")
    client = _client(_make_deps(tmp_path), monkeypatch)
    apply_calls = []

    def node_post(url, **kwargs):
        if url.endswith("/profiles/import"):
            return SimpleNamespace(status_code=200, json=lambda: {
                "dry_run_id": "node-review", "confirmation_token": "node-confirmation"})
        apply_calls.append(url)
        raise fleet_sidecars.requests.ReadTimeout("Lost the reply after submission")

    monkeypatch.setattr(fleet_sidecars.requests, "post", node_post)
    route = "/api/v1/fleet/sidecars/smart-wifi-manager/reconcile"
    review = client.post(route + "/dry-run", headers=MUTATION_HEADERS, json={"node_ids": ["1"]}).json()
    request = {"dry_run_id": review["job_id"], "confirmation": {
        "acknowledged_risks": True, "confirmation_token": review["confirmation_token"]}}
    result = client.post(route + "/apply", headers=MUTATION_HEADERS, json=request)
    assert result.status_code == 200
    assert apply_calls == ["http://198.51.100.11:7070/api/v1/sidecars/smart-wifi-manager/profiles/apply"]
    assert result.json()["results"]["1"] == {
        "ok": False, "error": "Apply outcome is unknown. Refresh the aircraft profile before retrying."}
    assert client.post(route + "/apply", headers=MUTATION_HEADERS, json=request).status_code == 409
    assert len(apply_calls) == 1
