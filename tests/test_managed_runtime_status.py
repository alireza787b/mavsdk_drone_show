from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src import managed_runtime_status as runtime_status
from src.managed_runtime_status import (
    build_connectivity_runtime_summary,
    build_mavlink_runtime_summary,
    read_git_sync_runtime_summary,
    resolve_dashboard_access,
    smart_wifi_profile_payload_hash,
)


@pytest.mark.parametrize(
    ("file_name", "probe"),
    [
        ("router", "stat"), ("router", "read"),
        ("wifi", "stat"), ("wifi", "read"), ("wifi", "resolve"),
        ("git", "stat"), ("git", "read"), ("script", "stat"),
    ],
)
def test_git_status_preserves_software_when_advisory_files_are_private(
    monkeypatch, tmp_path, test_client, api_server, file_name, probe
):
    from src import drone_api_server

    files = {
        "router": tmp_path / "private-router" / "main.conf",
        "wifi": tmp_path / "private-wifi" / "profile.json",
        "git": tmp_path / "private-git" / "last_result.env",
        "script": tmp_path / "tools" / "reconcile_connectivity.sh",
    }
    contents = {
        "router": "[UdpEndpoint input]\nMode=Server\nPort=14550\n",
        "wifi": '{"profiles":[{"id":"demo","ssid":"Demo Wi-Fi"}]}',
        "git": "status=success\nmessage=completed\n",
        "script": "#!/bin/sh\nexit 0\n",
    }
    for name, path in files.items():
        path.parent.mkdir()
        path.write_text(contents[name], encoding="utf-8")
    monkeypatch.setenv("MDS_GIT_SYNC_STATE_FILE", str(files["git"]))
    monkeypatch.setattr(drone_api_server, "BASE_DIR", str(tmp_path))
    software = {"branch": "candidate", "commit": "a" * 40, "status": "clean"}
    monkeypatch.setattr(drone_api_server, "get_local_git_report", lambda **_: software)
    monkeypatch.setattr(api_server, "_running_software", {"commit": software["commit"]})

    original_reconcile = runtime_status.read_reconcile_status
    original_stat, original_open, original_resolve = Path.stat, Path.open, Path.resolve
    denied = files[file_name]
    failed_reads = []

    def reconcile(repo, script):
        if script.endswith("mavlink_runtime.sh"):
            return {"status_source": "script", "runtime_present": "true", "router_service": "active",
                    "router_config": str(files["router"])}
        if file_name == "script":
            return original_reconcile(repo, script)
        report = {"status_source": "script", "backend": "smart-wifi-manager", "service_status": "active",
                  "install_dir": str(tmp_path), "mode": "fleet-merge", "profile_path": str(files["wifi"])}
        if probe == "resolve":
            del report["profile_path"]
        return report

    def guarded_stat(path, *args, **kwargs):
        if path == denied and probe in {"stat", "resolve"}:
            raise PermissionError("Advisory path cannot be inspected")
        return original_stat(path, *args, **kwargs)

    def guarded_open(path, mode="r", *args, **kwargs):
        if path == denied and probe == "read":
            failed_reads.append(mode)
            raise PermissionError("Advisory file cannot be read")
        return original_open(path, mode, *args, **kwargs)

    def guarded_resolve(path, *args, **kwargs):
        if path == denied and probe == "resolve":
            raise PermissionError("Advisory path cannot be resolved")
        return original_resolve(path, *args, **kwargs)

    profile = replace(runtime_status.load_deployment_profile(), smart_wifi_manager_profile_path=str(files["wifi"]))
    monkeypatch.setattr(runtime_status, "load_deployment_profile", lambda: profile)
    monkeypatch.setattr(runtime_status, "read_reconcile_status", reconcile)
    monkeypatch.setattr(Path, "stat", guarded_stat)
    monkeypatch.setattr(Path, "open", guarded_open)
    monkeypatch.setattr(Path, "resolve", guarded_resolve)

    response = test_client.get("/api/v1/git/status")

    assert response.status_code == 200
    body = response.json()
    assert body["commit"] == body["running_software"]["commit"] == software["commit"]
    assert body["status"] == "clean"
    mavlink = body["mavlink_runtime"]
    assert mavlink["service_state"] == "active"
    assert mavlink["runtime_present"] is True
    if file_name == "router":
        assert mavlink["profile_summary"]["router_config_present"] is (True if probe == "read" else None)
        assert mavlink["profile_summary"]["sources"] == []
    elif file_name == "wifi":
        wifi = body["connectivity_runtime"]
        assert wifi["service_state"] == "active"
        assert wifi["profile_present"] is (True if probe == "read" else None)
        assert wifi["profile_hash"] is None
        assert wifi["profile_summary"]["profiles"] == []
        if probe == "read":
            assert "r" in failed_reads and "rb" in failed_reads
        else:
            assert wifi["profile_source"] is None
            assert wifi["drift_state"] == "unreachable"
    elif file_name == "git":
        git_sync = body["git_sync_runtime"]
        assert git_sync["status"] == "unknown"
        assert git_sync["summary"] == "Node-local git sync runtime state is unreadable."
    else:
        wifi = body["connectivity_runtime"]
        assert wifi["status_source"] == "invoke_error"
        assert wifi["drift_state"] == "unreachable"


def test_missing_advisory_files_keep_reported_absence(monkeypatch, tmp_path):
    missing = tmp_path / "missing"
    monkeypatch.setenv("MDS_GIT_SYNC_STATE_FILE", str(missing))

    assert runtime_status.file_sha256(missing) is None
    assert runtime_status.read_json_object(missing) == {}
    assert runtime_status.summarize_mavlink_router_config(missing)["router_config_present"] is False
    assert runtime_status.read_reconcile_status(tmp_path, missing.name)["status_source"] == "missing_script"
    assert read_git_sync_runtime_summary()["summary"] == "No node-local git sync runtime state has been recorded yet."


def test_read_git_sync_runtime_summary_defaults_to_home_state_path(monkeypatch, tmp_path):
    home_dir = tmp_path / "home"
    state_file = home_dir / ".local" / "state" / "mds" / "git-sync" / "last_result.env"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("status=success\nmessage=ok\ntimestamp_ms=1770000000000\n", encoding="utf-8")
    monkeypatch.delenv("MDS_GIT_SYNC_STATE_FILE", raising=False)
    monkeypatch.setenv("HOME", str(home_dir))

    result = read_git_sync_runtime_summary()

    assert result["status"] == "success"
    assert result["phase"] == "unknown"
    assert result["summary"] == "ok"


def test_resolve_dashboard_access_for_wildcard_listener_uses_node_ip():
    result = resolve_dashboard_access("10.0.0.21", "0.0.0.0:9070")

    assert result == {
        "dashboard_access_mode": "direct",
        "dashboard_url": "http://10.0.0.21:9070",
    }


def test_resolve_dashboard_access_for_loopback_listener_stays_local_only():
    result = resolve_dashboard_access("10.0.0.21", "127.0.0.1:9080")

    assert result == {
        "dashboard_access_mode": "local_only",
        "dashboard_url": None,
    }


def test_resolve_dashboard_access_for_explicit_remote_host_keeps_host():
    result = resolve_dashboard_access("10.0.0.21", "198.51.100.20:9070")

    assert result == {
        "dashboard_access_mode": "direct",
        "dashboard_url": "http://198.51.100.20:9070",
    }


@pytest.mark.parametrize("listen", ["http://[::1", "127.0.0.1:99999", "ftp://127.0.0.1:9070"])
def test_malformed_dashboard_listens_remain_unknown(listen):
    assert resolve_dashboard_access("10.0.0.21", listen) == {
        "dashboard_access_mode": "unknown", "dashboard_url": None,
    }


@pytest.mark.parametrize("result", ["summary", "empty", "unauthorized", "timeout", "redirect", "bad_json", "oversized"])
def test_private_router_profile_uses_bounded_native_summary(monkeypatch, tmp_path, result):
    router = tmp_path / "private" / "main.conf"
    original_stat = Path.stat

    def private_stat(path, *args, **kwargs):
        if path == router:
            raise PermissionError("private router directory")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", private_stat)
    monkeypatch.setattr(runtime_status, "read_reconcile_status", lambda *_: {
        "router_config": str(router), "router_service": "active", "dashboard_service": "active",
        "dashboard_listen": "127.0.0.1:19070", "status_source": "script",
    })
    monkeypatch.setenv("MAVLINK_ANYWHERE_API_TOKEN", "example-token")
    monkeypatch.delenv("MDS_SIDECAR_PROFILE_TOKEN", raising=False)
    calls = []

    class ManagerConnection:
        def __init__(self, host, port, *, timeout):
            assert (host, port) == ("127.0.0.1", 19070)
            assert 0 < timeout <= 1

        def request(self, method, path, *, headers):
            calls.append((method, path, headers))
            if result == "timeout":
                raise TimeoutError

        def getresponse(self):
            def read(limit):
                assert 0 < limit <= 256 * 1024 + 1
                if result == "bad_json":
                    return b"not json"
                if result == "oversized":
                    return b"x" * limit
                outputs = [{"name": "GCS", "type": "udp", "port": 14550, "token": "drop-me"}]
                inputs = [{"name": "PX4", "type": "uart", "device": "/dev/ttyAMA0", "baud": 921600}]
                return json.dumps({"schema": "mds.sidecar_profile.v1", "backend": "mavlink-anywhere", "present": True,
                    "endpoints": outputs if result == "summary" else [],
                    "overlay": {"hardware_source": inputs if result == "summary" else []}}).encode()

            return SimpleNamespace(status={"unauthorized": 401, "redirect": 302}.get(result, 200), read=read)

        def close(self):
            pass

    monkeypatch.setattr(runtime_status, "HTTPConnection", ManagerConnection, raising=False)
    summary = build_mavlink_runtime_summary(tmp_path)["profile_summary"]
    assert calls == [("GET", "/api/v1/profiles/summary", {"Authorization": "Bearer example-token"})]
    if result == "summary":
        assert summary["endpoint_count"] == summary["source_count"] == 1
        assert summary["endpoints"][0]["name"] == "GCS"
        assert "token" not in summary["endpoints"][0]
        assert summary["sources"][0]["device"] == "/dev/ttyAMA0"
    else:
        assert summary["endpoint_count"] == summary["source_count"] == (0 if result == "empty" else None)


@pytest.mark.parametrize("dashboard_service", ["active", "inactive"])
def test_router_profile_prefers_readable_empty_file_or_skips_inactive_dashboard(monkeypatch, tmp_path, dashboard_service):
    router = tmp_path / "main.conf"
    if dashboard_service == "active":
        router.write_text("[General]\n", encoding="utf-8")
    monkeypatch.setattr(runtime_status, "read_reconcile_status", lambda *_: {
        "router_config": str(router), "dashboard_service": dashboard_service,
    })
    def unexpected_connection(*args, **kwargs):
        raise AssertionError("native dashboard must not be queried")
    monkeypatch.setattr(runtime_status, "HTTPConnection", unexpected_connection, raising=False)
    summary = build_mavlink_runtime_summary(tmp_path)["profile_summary"]
    assert summary["endpoint_count"] == summary["source_count"] == (0 if dashboard_service == "active" else None)


def test_build_connectivity_runtime_summary_prefers_reconcile_dashboard_listen(monkeypatch, tmp_path):
    profile = tmp_path / "wifi-profile.json"
    profile.write_text(
        '{"profiles":[{"id":"field","ssid":"Demo Field","priority":90,"password":"redacted-demo-value"}]}',
        encoding="utf-8",
    )
    monkeypatch.delenv("MDS_SMART_WIFI_MANAGER_DASHBOARD_LISTEN", raising=False)
    monkeypatch.setattr(
        "src.managed_runtime_status.read_reconcile_status",
        lambda repo_root, script_relative_path: {
            "status_source": "script",
            "backend": "smart-wifi-manager",
            "dashboard_listen": "0.0.0.0:9080",
            "service_status": "active",
            "profile_path": str(profile),
        },
    )

    result = build_connectivity_runtime_summary(tmp_path)

    assert result["dashboard_listen"] == "0.0.0.0:9080"
    assert result["tool"] == "smart-wifi-manager"
    assert result["service_state"] == "active"
    assert result["drift_state"] in {"in_sync", "missing_fleet_baseline", "unmanaged"}
    assert result["profile_summary"]["network_count"] == 1
    assert result["profile_summary"]["profiles"][0]["ssid"] == "Demo Field"
    assert result["profile_summary"]["profiles"][0]["secret_status"] == "stored"
    assert "redacted-demo-value" not in str(result["profile_summary"])


def test_smart_wifi_profile_payload_hash_ignores_secret_values(tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(
        '{"mode":"fleet-merge","profiles":[{"id":"field","ssid":"Demo Field","priority":90,"password":"one"}]}',
        encoding="utf-8",
    )
    second.write_text(
        '{"mode":"fleet-merge","profiles":[{"id":"field","ssid":"Demo Field","priority":90,"password":"two"}]}',
        encoding="utf-8",
    )

    assert smart_wifi_profile_payload_hash(first) == smart_wifi_profile_payload_hash(second)


def test_smart_wifi_profile_payload_hash_treats_service_mode_as_fleet_merge(tmp_path):
    fleet_profile = tmp_path / "fleet.json"
    service_profile = tmp_path / "service.json"
    fleet_profile.write_text(
        '{"mode":"fleet-merge","profiles":[{"id":"field","ssid":"Demo Field","priority":90,"password":"one"}]}',
        encoding="utf-8",
    )
    service_profile.write_text(
        '{"mode":"manage","profiles":[{"id":"field","ssid":"Demo Field","priority":90,"password":"two"}]}',
        encoding="utf-8",
    )

    assert smart_wifi_profile_payload_hash(fleet_profile) == smart_wifi_profile_payload_hash(service_profile)


def test_build_connectivity_runtime_summary_reports_outdated_not_local_extra_for_stale_apply(monkeypatch, tmp_path):
    profile = tmp_path / "wifi-profile.json"
    install_dir = tmp_path / "smart-wifi-manager"
    install_dir.mkdir()
    profile.write_text(
        '{"mode":"fleet-merge","profiles":[{"id":"field","ssid":"Demo Field","priority":90,"password":"redacted-demo-value"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "src.managed_runtime_status.read_reconcile_status",
        lambda repo_root, script_relative_path: {
            "status_source": "script",
            "backend": "smart-wifi-manager",
            "service_status": "active",
            "install_dir": str(install_dir),
            "profile_path": str(profile),
            "mode": "fleet-merge",
            "desired_config_hash": "desired-control",
            "applied_config_hash": "old-control",
            "config_hash_match": "false",
        },
    )

    result = build_connectivity_runtime_summary(tmp_path)

    assert result["drift_state"] == "outdated"
    assert result["desired_hash"] == result["local_hash"]
    assert result["applied_hash"] is None
    assert "redacted-demo-value" not in str(result)


def test_build_mavlink_runtime_summary_reports_sidecar_contract(monkeypatch, tmp_path):
    router_config = tmp_path / "main.conf"
    router_config.write_text(
        """
[UdpEndpoint input]
Mode = Server
Address = 0.0.0.0
Port = 14550

[UartEndpoint px4]
Device = /dev/ttyS0
Baud = 921600

[UdpEndpoint gcs_vpn]
Mode = Normal
Address = 192.0.2.10
Port = 24550
        """,
        encoding="utf-8",
    )
    monkeypatch.setenv("MAVLINK_ROUTER_CONFIG", str(router_config))
    monkeypatch.setattr(
        "src.managed_runtime_status.read_reconcile_status",
        lambda repo_root, script_relative_path: {
            "status_source": "script",
            "mode": "fleet-merge",
            "ref": "v3.0.10",
            "runtime_present": "true",
            "router_service": "active",
            "dashboard_service": "active",
            "desired_config_hash": "abc123",
            "applied_config_hash": "abc123",
            "config_hash_match": "true",
        },
    )

    result = build_mavlink_runtime_summary(tmp_path)

    assert result["tool"] == "mavlink-anywhere"
    assert result["mode"] == "fleet-merge"
    assert result["service_state"] == "active"
    assert result["drift_state"] == "in_sync"
    assert result["profile_summary"]["source_count"] == 2
    assert result["profile_summary"]["endpoint_count"] == 1
    assert [item["name"] for item in result["profile_summary"]["sources"]] == ["input", "px4"]
    assert result["profile_summary"]["endpoints"][0]["name"] == "gcs_vpn"


@pytest.mark.parametrize(
    ("reported_present", "expected_present", "expected_drift"),
    [("true", True, "in_sync"), ("false", False, "unmanaged"), (None, False, "unreachable")],
)
def test_mavlink_runtime_status_with_unreadable_checkout(
    monkeypatch, tmp_path, reported_present, expected_present, expected_drift
):
    install_dir = tmp_path / "mavlink-anywhere"
    install_dir.mkdir()
    checkout = install_dir / ".git"
    status = {
        "status_source": "script",
        "mode": "fleet-merge",
        "install_dir": str(install_dir),
        "config_hash_match": "true",
    }
    if reported_present is not None:
        status["runtime_present"] = reported_present
    monkeypatch.setattr("src.managed_runtime_status.read_reconcile_status", lambda *_: status)
    original_stat = Path.stat
    checkout_probes = []

    def stat_with_private_checkout(path, *args, **kwargs):
        if path == checkout:
            checkout_probes.append(path)
            raise PermissionError(f"Cannot access {path}")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_with_private_checkout)

    result = build_mavlink_runtime_summary(tmp_path)

    assert result["install_dir_present"] is True
    assert result["runtime_present"] is expected_present
    assert result["drift_state"] == expected_drift
    assert checkout_probes == ([checkout] if reported_present is None else [])


def test_connectivity_runtime_status_with_unreadable_install_dir(monkeypatch, tmp_path):
    install_dir = tmp_path / "smart-wifi-manager"
    monkeypatch.setattr(
        "src.managed_runtime_status.read_reconcile_status",
        lambda *_: {
            "status_source": "script",
            "backend": "smart-wifi-manager",
            "install_dir": str(install_dir),
            "profile_path": str(tmp_path / "wifi-profile.json"),
            "service_status": "active",
        },
    )
    original_stat = Path.stat

    def stat_with_private_install(path, *args, **kwargs):
        if path == install_dir:
            raise PermissionError(f"Cannot access {path}")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_with_private_install)

    result = build_connectivity_runtime_summary(tmp_path)

    assert result["install_dir_present"] is False
    assert result["service_state"] == "active"
    assert result["drift_state"] == "unreachable"


def test_read_git_sync_runtime_summary_reads_local_state(monkeypatch, tmp_path):
    state_file = tmp_path / "last_result.env"
    state_file.write_text(
        "\n".join(
            [
                "status=success",
                "phase=runtime_reconcile",
                "phase_message=Reconciling runtime sidecars",
                "message=Git synchronization completed successfully",
                "timestamp_ms=1770000000000",
                "updated_units=coordinator.service,git_sync_mds.service",
                "service_reload_status=updated",
                "service_reload_message=Systemd unit updates were applied successfully.",
                "deferred_unit_actions=git_sync_mds.service:next_invocation,coordinator.service:manual_restart_required",
                "coordinator_restart_scheduled=true",
                "connectivity_reconcile_status=success",
                "mavlink_runtime_reconcile_status=warning",
                "mavsdk_runtime_status=provisioned",
                "requirements_update_status=updated",
                "recovery_action=clean_reclone",
                f"recovery_backup_path={tmp_path}/backup",
                "disk_available_status=ok",
                "disk_free_kb=424242",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MDS_GIT_SYNC_STATE_FILE", str(state_file))

    result = read_git_sync_runtime_summary()

    assert result["status"] == "success"
    assert result["phase"] == "runtime_reconcile"
    assert result["phase_message"] == "Reconciling runtime sidecars"
    assert "Phase: Reconciling runtime sidecars" in result["summary"]
    assert result["service_reload_status"] == "updated"
    assert result["mavsdk_runtime_status"] == "provisioned"
    assert result["coordinator_restart_scheduled"] is True
    assert result["updated_units"] == ["coordinator.service", "git_sync_mds.service"]
    assert result["deferred_unit_actions"] == [
        "git_sync_mds.service:next_invocation",
        "coordinator.service:manual_restart_required",
    ]
    assert result["recovery_action"] == "clean_reclone"
    assert result["recovery_backup_path"] == f"{tmp_path}/backup"
    assert result["disk_available_status"] == "ok"
    assert result["disk_free_kb"] == 424242
    assert "Coordinator restart scheduled" in result["summary"]
    assert "Recovery: clean_reclone" in result["summary"]
    assert "MAVSDK runtime: provisioned" in result["summary"]
    assert "Deferred apply: git_sync_mds.service:next_invocation, coordinator.service:manual_restart_required" in result["summary"]


@pytest.mark.parametrize("mode", ["fleet-merge", "fleet-strict", "observe"])
def test_wifi_profile_source_distinguishes_optional_bootstrap_from_missing_file(monkeypatch, tmp_path, mode):
    status = {
        "status_source": "script", "backend": "smart-wifi-manager", "install_dir": str(tmp_path),
        "mode": mode, "service_status": "active", "profile_path": "", "config_hash_match": "true",
    }
    monkeypatch.setattr(runtime_status, "read_reconcile_status", lambda *_: status)
    optional = build_connectivity_runtime_summary(tmp_path)
    assert optional["profile_present"] is False
    assert optional["profile_source"] == "no-node-profile"
    assert optional["drift_state"] not in {"missing_fleet_baseline", "in_sync"}
    assert optional["config_hash_match"] is True

    status["profile_path"] = str(tmp_path / "explicit-profile.json")
    assert build_connectivity_runtime_summary(tmp_path)["profile_source"] == "missing"
    status.pop("profile_path")
    assert build_connectivity_runtime_summary(tmp_path)["profile_source"] == "missing"
    status.update(status_source="script_error", profile_path="")
    failed = build_connectivity_runtime_summary(tmp_path)
    assert failed["profile_source"] != "no-node-profile"
    assert failed["drift_state"] == "unreachable"
