import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_routes.fleet_candidates import create_fleet_candidates_router
from auth_runtime import MDSAuthMiddleware
from fleet_candidates import FleetCandidateConflictError, FleetCandidateRegistry
from schemas import FleetCandidateAcceptRequest, FleetCandidateRecoverRequest, FleetCandidateState
from src.gcs_api_routes import GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE
from src.security.auth import AuthService, AuthSettings


ANNOUNCEMENT = {"node_uuid": "companion-a", "hw_id": "101", "runtime_mode": "real",
                "hostname": "aircraft-101", "primary_control_ip": "192.0.2.101"}


def bearer(record):
    return {"Authorization": f"Bearer {record['token']}"}


@pytest.fixture
def enrolled_api(tmp_path, monkeypatch):
    import app_fastapi

    monkeypatch.setenv("MDS_AUTH_ENABLED", "true")
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "false")
    monkeypatch.setenv("MDS_AUTH_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.setenv("MDS_API_TOKENS_FILE", str(tmp_path / "tokens.json"))
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    monkeypatch.setattr(app_fastapi, "fleet_candidate_registry", registry)
    monkeypatch.setattr(app_fastapi, "load_config", lambda: [])
    auth = AuthService(AuthSettings.from_env())
    drone = auth.store.create_token("aircraft-101", scopes=["drone"])
    other_drone = auth.store.create_token("aircraft-102", scopes=["drone"])
    operator = auth.store.create_token("operator", scopes=["operator"])

    app = FastAPI()
    app.add_middleware(MDSAuthMiddleware)
    app.include_router(create_fleet_candidates_router(app_fastapi))
    with TestClient(app) as client:
        yield client, registry, drone, other_drone, operator


def test_announce_payload_cannot_supply_machine_principal(enrolled_api):
    client, registry, drone, _, _ = enrolled_api
    response = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, headers=bearer(drone),
                           json={**ANNOUNCEMENT, "machine_token_id": "tok_spoofed"})
    assert response.status_code == 422
    assert registry.list_candidates(load_config=lambda: []) == []


def test_authenticated_drone_id_is_persisted_without_credentials(enrolled_api):
    client, registry, drone, _, _ = enrolled_api
    response = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, json=ANNOUNCEMENT, headers=bearer(drone))
    assert response.status_code == 200
    assert response.json()["machine_token_id"] == drone["id"]
    reopened = FleetCandidateRegistry(str(registry.state_path), str(registry.events_path))
    observed = reopened.get_candidate(response.json()["candidate_id"], load_config=lambda: [])
    assert observed.machine_token_id == drone["id"]
    for path in (registry.state_path, registry.events_path):
        stored = path.read_text()
        assert drone["id"] in stored
        assert drone["token"] not in stored
        assert "token_hash" not in stored


def test_another_drone_principal_cannot_mutate_existing_observation(enrolled_api):
    client, registry, drone, other, _ = enrolled_api
    assert client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, json=ANNOUNCEMENT,
                       headers=bearer(drone)).status_code == 200
    before = [path.read_bytes() for path in (registry.state_path, registry.events_path)]
    response = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, headers=bearer(other),
                           json={**ANNOUNCEMENT, "hostname": "changed", "primary_control_ip": "192.0.2.102"})
    assert response.status_code == 409
    assert [path.read_bytes() for path in (registry.state_path, registry.events_path)] == before


def test_missing_or_non_drone_credentials_preserve_known_principal(enrolled_api):
    client, _, drone, _, operator = enrolled_api
    def announce(headers=None, **changes):
        response = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE,
                               json={**ANNOUNCEMENT, **changes}, headers=headers)
        assert response.status_code == 200
        return response.json()

    assert announce().get("machine_token_id") is None
    assert announce(bearer(operator)).get("machine_token_id") is None
    assert announce(bearer(drone), node_uuid=None).get("machine_token_id") is None
    assert announce(bearer(drone))["machine_token_id"] == drone["id"]
    assert announce()["machine_token_id"] == drone["id"]
    assert announce(bearer(operator))["machine_token_id"] == drone["id"]


def test_duplicate_uuid_hardware_claims_keep_independent_observations(enrolled_api):
    client, registry, drone, other, _ = enrolled_api
    first = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, json=ANNOUNCEMENT, headers=bearer(drone))
    second = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, headers=bearer(other),
                         json={**ANNOUNCEMENT, "hw_id": "102", "primary_control_ip": "192.0.2.102"})
    assert first.status_code == second.status_code == 200
    assert first.json()["candidate_id"] != second.json()["candidate_id"]
    candidates = registry.list_candidates(load_config=lambda: [])
    assert {candidate.hw_id: candidate.machine_token_id for candidate in candidates} == {
        "101": drone["id"], "102": other["id"],
    }
    assert all("duplicate_candidate_node_uuid" in candidate.conflict_reasons for candidate in candidates)


@pytest.mark.parametrize(
    "other_mode,other_state,other_uuid,allows_delivery",
    [
        ("real", FleetCandidateState.SUPERSEDED, "former-companion", False),
        ("real", FleetCandidateState.IGNORED, "other-companion", False),
        ("real", FleetCandidateState.REJECTED, "other-companion", False),
        ("sitl", None, "other-companion", False),
        ("sitl", FleetCandidateState.IGNORED, "other-companion", False),
        ("sitl", None, ANNOUNCEMENT["node_uuid"], True),
    ],
)
def test_dedicated_principal_checks_credential_history(
    enrolled_api, other_mode, other_state, other_uuid, allows_delivery
):
    client, registry, drone, _, _ = enrolled_api
    fleet = []

    def load_fleet():
        return fleet

    def save_fleet(rows):
        fleet[:] = rows

    def announce(**changes):
        response = client.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, headers=bearer(drone),
                               json={**ANNOUNCEMENT, **changes})
        assert response.status_code == 200
        return response.json()["candidate_id"]

    callbacks = dict(load_config=load_fleet, save_config=save_fleet,
                     validate_and_process_config=lambda rows: {"updated_config": rows})
    accept = FleetCandidateAcceptRequest(pos_id=1, mavlink_port=14550)
    if other_state == FleetCandidateState.SUPERSEDED:
        other_id = announce(node_uuid=other_uuid, primary_control_ip="192.0.2.102")
        registry.accept_candidate(other_id, accept, **callbacks)
        current_id = announce()
        registry.recover_candidate(current_id, FleetCandidateRecoverRequest(), **callbacks)
    else:
        current_id = announce()
        registry.accept_candidate(current_id, accept, **callbacks)
        other_id = announce(node_uuid=other_uuid, hw_id="102", runtime_mode=other_mode,
                            primary_control_ip="192.0.2.102")
        if other_state is not None:
            registry.update_candidate_state(other_id, new_state=other_state, load_config=load_fleet)

    registry = FleetCandidateRegistry(str(registry.state_path), str(registry.events_path))
    other = registry.get_candidate(other_id, load_config=load_fleet)
    assert other.machine_token_id == drone["id"]
    if other_state is not None:
        assert other.registration_state == other_state

    with registry.enrolled_receiver("101", runtime_mode="real", load_config=load_fleet) as (receiver, _):
        assert receiver.candidate_id == current_id
    delivery = registry.enrolled_receiver(
        "101", runtime_mode="real", load_config=load_fleet, require_unique_machine_principal=True
    )
    if allows_delivery:
        with delivery as (receiver, _):
            assert receiver.candidate_id == current_id
    else:
        with pytest.raises(FleetCandidateConflictError, match="its own drone API token"), delivery:
            pass
