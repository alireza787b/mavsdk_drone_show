"""Unassigned presence must not borrow a shipped fleet or stale flight state."""
from unittest.mock import Mock
import os
import subprocess
import sys

import pytest

from src.heartbeat_sender import HeartbeatSender
from tests.test_companion_configuration_pull import endpoint, setup


def test_unassigned_presence_uses_installed_identity_without_fleet_reads(setup, monkeypatch):
    _, identity, state = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    monkeypatch.setattr("src.drone_config.config_loader.ConfigLoader.read_config",
                        Mock(side_effect=AssertionError("checkout read")))
    runtime = Mock(side_effect=AssertionError("unassigned node has no live swarm"))
    monkeypatch.setattr("src.heartbeat_sender.read_runtime_swarm_assignment", runtime)
    sender = HeartbeatSender(identity=identity)
    identity["hw_id"] = 99
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    monkeypatch.setattr(sender, "_get_network_info", lambda: {})
    monkeypatch.setattr("src.heartbeat_sender.netifaces.interfaces", lambda: [])
    sender.send_heartbeat()
    received = state["seen"][0]["body"]
    assert received["hw_id"] == "1"
    assert received["pos_id"] == 0 and received["detected_pos_id"] == 0
    assert received["ip"] is None
    assert received["network_info"]["enrollment_endpoints"]["node_uuid"] == "node-a"
    assert received["network_info"]["enrollment_endpoints"]["addresses"] == []
    runtime.assert_not_called()


@pytest.mark.parametrize("change", [{"node_uuid": ""}, {"hw_id": 0}, {"runtime_mode": "sitl"}])
def test_unassigned_presence_rejects_bad_or_other_mode_identity(setup, monkeypatch, change):
    _, identity, _ = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    with pytest.raises(ValueError):
        HeartbeatSender(identity={**identity, **change})


def test_presence_requires_exactly_one_configuration_source(setup):
    _, identity, _ = setup
    with pytest.raises(ValueError):
        HeartbeatSender()
    with pytest.raises(ValueError):
        HeartbeatSender(Mock(), identity=identity)


def test_unassigned_heartbeat_uses_one_identity_snapshot(setup, monkeypatch):
    _, identity, state = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    load = Mock(side_effect=[identity, {**identity, "node_uuid": "replacement"}])
    monkeypatch.setattr("src.heartbeat_sender.load_node_identity", load)
    sender = HeartbeatSender(identity=identity)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    monkeypatch.setattr(sender, "_get_network_info", lambda: {})
    monkeypatch.setattr("src.heartbeat_sender.netifaces.interfaces", lambda: [])
    sender.send_heartbeat()
    assert state["seen"][0]["body"]["network_info"]["enrollment_endpoints"]["node_uuid"] == "node-a"
    assert load.call_count == 1


def test_interface_probe_failure_preserves_uuid_bound_presence(setup, monkeypatch):
    _, identity, state = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    sender = HeartbeatSender(identity=identity)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    monkeypatch.setattr(sender, "_get_network_info", lambda: {})
    monkeypatch.setattr("src.heartbeat_sender.netifaces.interfaces", Mock(side_effect=OSError("unavailable")))
    sender.send_heartbeat()
    report = state["seen"][0]["body"]["network_info"]["enrollment_endpoints"]
    assert report["node_uuid"] == "node-a"
    assert report["addresses"] == []


def test_reinstalled_identity_does_not_send_old_presence(setup, monkeypatch, tmp_path):
    _, identity, state = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    sender = HeartbeatSender(identity=identity)
    import json
    (tmp_path / "node_identity.json").write_text(json.dumps({**identity, "node_uuid": "replacement"}))
    with pytest.raises(ValueError):
        sender.send_heartbeat()
    assert state["seen"] == []


def test_coordinator_import_does_not_read_checkout_fleet(tmp_path):
    result = subprocess.run([sys.executable, "-c", "from unittest.mock import patch; "
        "import sys,types; sys.modules['sdnotify']=types.SimpleNamespace(SystemdNotifier=lambda:None); "
        "guard=patch('src.drone_config.DroneConfig', side_effect=AssertionError('premature fleet read')); "
        "guard.start(); import coordinator; assert coordinator.drone_config is None"],
        env={**os.environ, "MDS_MODE": "sitl", "MDS_LOCAL_ENV_FILE": str(tmp_path / "absent.env"),
             "MDS_LOG_DIR": str(tmp_path / "logs")}, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
