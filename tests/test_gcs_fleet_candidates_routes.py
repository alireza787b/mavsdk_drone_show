from types import SimpleNamespace
from time import time
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

import heartbeat
from api_routes.core import create_core_router
from api_routes.fleet_candidates import create_fleet_candidates_router
from fleet_candidates import FleetCandidateRegistry
from schemas import FleetCandidateRecord, FleetCandidateState


def _candidate_record(**overrides):
    payload = {
        "candidate_id": "hw-101",
        "runtime_mode": "real",
        "node_uuid": None,
        "hw_id": "101",
        "hostname": "drone101",
        "reported_pos_id": None,
        "detected_pos_id": "12",
        "first_seen": 1_700_000_000_000,
        "last_seen": 1_700_000_000_100,
        "last_heartbeat": 1_700_000_000_100,
        "last_announce": None,
        "heartbeat_age_sec": 1,
        "heartbeat_status": "online",
        "ip_addresses": ["10.0.0.101"],
        "primary_control_ip": "10.0.0.101",
        "network_mode": None,
        "netbird_ip": None,
        "repo_url": None,
        "branch": None,
        "commit": None,
        "bootstrap_version": None,
        "bootstrap_status": None,
        "role_hint": None,
        "mavlink_routing_mode": None,
        "mavlink_input_type": None,
        "mavlink_input_device": None,
        "autopilot_link_state": None,
        "registration_state": FleetCandidateState.PENDING_OPERATOR_REVIEW,
        "conflict_reasons": [],
        "resolution": None,
        "replacement_target_hw_id": None,
        "replacement_target_pos_id": None,
        "notes": None,
    }
    payload.update(overrides)
    return FleetCandidateRecord.model_validate(payload)


def _make_deps():
    return SimpleNamespace(
        active_station_store=lambda: None,
        Params=SimpleNamespace(GIT_AUTO_PUSH=False),
        BASE_DIR="/tmp/mds",
        git_operations=lambda *args, **kwargs: {"status": "skipped"},
        reconcile_background_services=AsyncMock(),
        list_fleet_candidates=lambda include_inactive=False, runtime_mode=None: [_candidate_record(runtime_mode=runtime_mode or "real")] if not include_inactive else [_candidate_record(runtime_mode=runtime_mode or "real")],
        get_fleet_candidate=lambda candidate_id: _candidate_record(candidate_id=candidate_id),
        announce_fleet_candidate=lambda payload: _candidate_record(node_uuid=payload.node_uuid or "node-101"),
        accept_fleet_candidate=lambda candidate_id, payload: (
            _candidate_record(candidate_id=candidate_id, registration_state=FleetCandidateState.ACCEPTED, resolution="accepted_as_new", replacement_target_pos_id=str(payload.pos_id)),
            [],
        ),
        replace_fleet_candidate=lambda candidate_id, payload: (
            _candidate_record(candidate_id=candidate_id, registration_state=FleetCandidateState.ACCEPTED, resolution="replaced_existing", replacement_target_hw_id=str(payload.target_hw_id), replacement_target_pos_id="12"),
            [],
        ),
        recover_fleet_candidate=lambda candidate_id, payload: (
            _candidate_record(candidate_id=candidate_id, registration_state=FleetCandidateState.ACCEPTED, resolution="recovered_existing", replacement_target_hw_id="12", replacement_target_pos_id="12"),
            [],
        ),
        set_fleet_candidate_state=lambda candidate_id, state, reason=None: _candidate_record(candidate_id=candidate_id, registration_state=state, notes=reason),
        log_system_error=lambda *args, **kwargs: None,
    )


def test_fleet_candidates_router_registers_expected_routes():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))

    routes = {route.path for route in app.routes}

    assert "/api/v1/fleet/candidates" in routes
    assert "/api/v1/fleet/candidates/{candidate_id}" in routes
    assert "/api/v1/fleet/candidates/announce" in routes
    assert "/api/v1/fleet/candidates/{candidate_id}/accept" in routes
    assert "/api/v1/fleet/candidates/{candidate_id}/replace" in routes
    assert "/api/v1/fleet/candidates/{candidate_id}/recover" in routes
    assert "/api/v1/fleet/candidates/{candidate_id}/reject" in routes
    assert "/api/v1/fleet/candidates/{candidate_id}/ignore" in routes


def test_fleet_candidates_router_lists_candidates():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))

    with TestClient(app) as client:
        response = client.get("/api/v1/fleet/candidates?runtime_mode=real")

    assert response.status_code == 200
    body = response.json()
    assert body["total_candidates"] == 1
    assert body["candidates"][0]["candidate_id"] == "hw-101"
    assert body["runtime_mode_filter"] == "real"
    assert body["state_counts"]["pending_operator_review"] == 1
    assert body["runtime_mode_counts"]["real"] == 1


def test_fleet_candidates_router_accepts_candidate():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fleet/candidates/hw-101/accept",
            json={
                "pos_id": 12,
                "mavlink_port": 14550,
                "serial_port": "",
                "baudrate": 0,
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate"]["registration_state"] == "accepted"
    assert body["candidate"]["resolution"] == "accepted_as_new"
    assert body["candidate"]["replacement_target_pos_id"] == "12"
    assert body["post_sync"]["mode"] == "verify_aircraft"
    assert body["post_sync"]["target_pos_id"] == "12"
    deps.reconcile_background_services.assert_awaited_once()


def test_accepted_heartbeat_addresses_flow_through_enrollment_api(tmp_path, monkeypatch):
    monkeypatch.setattr(heartbeat, "resolve_runtime_mode", lambda: SimpleNamespace(mode="real"))
    for name in ("last_heartbeats", "network_info_from_heartbeats"):
        monkeypatch.setattr(heartbeat, name, {})
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    deps = _make_deps()
    fleet = []
    deps.handle_heartbeat_post = heartbeat.handle_heartbeat_post
    deps.observe_fleet_candidate_heartbeat = lambda data: registry.observe_heartbeat(data, load_config=lambda: fleet)
    deps.announce_fleet_candidate = lambda data: registry.announce_candidate(data, load_config=lambda: fleet)
    deps.list_fleet_candidates = lambda **kwargs: registry.list_candidates(load_config=lambda: fleet, **kwargs)
    deps.accept_fleet_candidate = lambda key, data: registry.accept_candidate(
        key, data, load_config=lambda: fleet, save_config=lambda rows: fleet.extend(rows),
        validate_and_process_config=lambda rows: {"updated_config": rows, "summary": {}},
    )

    app = FastAPI()
    app.include_router(create_core_router(deps))
    app.include_router(create_fleet_candidates_router(deps))
    node = dict(node_uuid="node-101", hw_id="101", runtime_mode="real")
    sent_at = int(time() * 1000)
    body = {
        "hw_id": "101", "pos_id": 0, "ip": "192.168.1.101", "timestamp": sent_at, "runtime_mode": "real",
        "network_info": {"enrollment_endpoints": {**node, "observed_at_ms": sent_at, "addresses": [
            {"interface": "eth0", "network": "lan", "ip": "192.168.1.101"},
            {"interface": "wt0", "network": "vpn", "ip": "100.97.0.101"},
        ]}},
    }
    with TestClient(app) as client:
        response = client.post("/api/v1/fleet/heartbeats", json={**body, "runtime_mode": "sitl"})
        assert response.json()["accepted"] is False
        assert not client.get("/api/v1/fleet/candidates?runtime_mode=real").json()["candidates"]

        bad = {**body, "network_info": {"enrollment_endpoints": "new software could not parse this"}}
        assert client.post("/api/v1/fleet/heartbeats", json=bad).json()["accepted"] is True
        malformed = client.get("/api/v1/fleet/candidates?runtime_mode=real").json()["candidates"][0]
        assert malformed["endpoint_report"] is None
        assert malformed["primary_control_ip"] is None

        assert client.post("/api/v1/fleet/heartbeats", json=body).json()["accepted"] is True
        unannounced = client.get("/api/v1/fleet/candidates?runtime_mode=real").json()["candidates"][0]
        assert unannounced["endpoint_report"] is None
        assert unannounced["node_uuid"] is None
        assert unannounced["primary_control_ip"] is None
        announced = client.post("/api/v1/fleet/candidates/announce", json=node)
        assert announced.status_code == 200
        assert announced.json()["candidate_id"] == unannounced["candidate_id"]
        assert client.post("/api/v1/fleet/heartbeats", json=body).json()["accepted"] is True
        rows = client.get("/api/v1/fleet/candidates?runtime_mode=real").json()["candidates"]
        assert len(rows) == 1
        assert [entry["ip"] for entry in rows[0]["endpoint_report"]["addresses"]] == ["192.168.1.101", "100.97.0.101"]
        saved = client.post(f"/api/v1/fleet/candidates/{rows[0]['candidate_id']}/accept", json={
            "pos_id": 12, "mavlink_port": 14550, "ip": "100.97.0.101",
            "endpoint_review": {**node, "interface": "wt0"},
        })
    assert saved.status_code == 200
    assert fleet[0]["ip"] == "100.97.0.101"


def test_fleet_candidates_router_replaces_candidate():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fleet/candidates/hw-101/replace",
            json={"target_hw_id": 12},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate"]["resolution"] == "replaced_existing"
    assert body["candidate"]["replacement_target_hw_id"] == "12"
    assert body["post_sync"]["mode"] == "verify_aircraft"
    deps.reconcile_background_services.assert_awaited_once()


def test_fleet_candidates_router_recovers_candidate():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fleet/candidates/node-12b/recover",
            json={"mavlink_port": 14620},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate"]["resolution"] == "recovered_existing"
    assert body["candidate"]["replacement_target_hw_id"] == "12"
    assert body["post_sync"]["mode"] == "verify_aircraft"
    deps.reconcile_background_services.assert_awaited_once()


def test_fleet_candidates_router_saves_even_with_old_git_flag():
    deps = _make_deps()
    deps.Params = SimpleNamespace(GIT_AUTO_PUSH=True)
    deps.git_operations = Mock()
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/fleet/candidates/hw-101/accept?commit=true",
            json={
                "pos_id": 12,
                "mavlink_port": 14550,
                "serial_port": "",
                "baudrate": 0,
            },
        )

    assert response.status_code == 200
    deps.git_operations.assert_not_called()
    body = response.json()
    assert body["status"] == "success"
    assert body["git_result"] is None
    assert body["post_sync"]["mode"] == "verify_aircraft"


def test_check_decision_uses_an_uncached_typed_missing_response():
    from uuid import uuid4
    from fleet_candidates import FleetCandidateNotFoundError
    deps = _make_deps()
    lookup = Mock(return_value=None)
    deps.fleet_candidate_registry = SimpleNamespace(get_decision_receipt=lookup)
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))
    key = uuid4()
    url = f"/api/v1/fleet/candidates/node-101/decisions/{key}"
    with TestClient(app) as client:
        missing = client.get(url)
        assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
        assert missing.json()["detail"] == {"code": "enrollment_decision_not_found"}
        lookup.return_value = {"request_id": key, "candidate_id": "node-101", "action": "recover"}
        saved = client.get(url)
        assert saved.status_code == 200 and saved.headers["cache-control"] == "no-store"
        assert saved.json()["request_id"] == str(key) and saved.json()["action"] == "recover"
        lookup.side_effect = FleetCandidateNotFoundError("candidate unavailable")
        unknown = client.get(url)
        assert unknown.status_code == 404 and isinstance(unknown.json()["detail"], str)


def test_replayed_decision_does_not_reapply_project_or_runtime_changes(monkeypatch):
    from uuid import uuid4
    from api_routes import fleet_candidates as routes
    deps = _make_deps()
    candidate = _candidate_record(registration_state=FleetCandidateState.ACCEPTED)
    deps.submit_fleet_decision = Mock(side_effect=[(candidate, [], False), (candidate, [], True)])
    project = Mock()
    monkeypatch.setattr(routes, "project_actor", lambda request: "operator")
    monkeypatch.setattr(routes, "save_enrolled_definition", project)
    app = FastAPI()
    app.include_router(create_fleet_candidates_router(deps))
    with TestClient(app) as client:
        key = str(uuid4())
        for _ in range(2):
            response = client.post("/api/v1/fleet/candidates/hw-101/recover",
                                   json={"request_id": key}, headers={"X-Project-Review": "reviewed"})
            assert response.status_code == 200
    project.assert_called_once()
    deps.reconcile_background_services.assert_awaited_once()
