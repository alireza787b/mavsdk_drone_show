"""Real middleware, enrolled identity and projection fetch; no flight runtime."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api_routes.receiver_configuration import create_receiver_configuration_router
from auth_runtime import MDSAuthMiddleware
from fleet_candidates import FleetCandidateRegistry
from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest
from src.security.auth import AuthService, AuthSettings
from src.project_data.active_station import ActiveStationStore, build_staged_database
from tests.test_receiver_configuration import prepared


ADMIN_PATH = "/api/v1/system/projects/current/configuration/receiver/1"
FETCH_PATH = "/api/v1/fleet/configuration"


def headers(token):
    return {"Authorization": "Bearer " + token["token"]}


@pytest.fixture
def api(prepared, tmp_path, monkeypatch):
    service, project, original = prepared
    monkeypatch.setenv("MDS_AUTH_ENABLED", "true")
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "true")
    monkeypatch.setenv("MDS_AUTH_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.setenv("MDS_API_TOKENS_FILE", str(tmp_path / "tokens.json"))
    auth = AuthService(AuthSettings.from_env())
    admin = auth.store.create_token("operator", scopes=["admin"])
    drone = auth.store.create_token("aircraft-one", scopes=["drone"])
    other = auth.store.create_token("aircraft-two", scopes=["drone"])
    viewer = auth.store.create_token("viewer", scopes=["viewer"])
    database = tmp_path / "station.sqlite3"
    database.touch()
    build_staged_database(database, "sitl", [], [])
    station = ActiveStationStore(database, "sitl")
    load = lambda: station.read("fleet")
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"), station_store=station)
    candidate = registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid=original.node_uuid, hw_id="1", runtime_mode="sitl", primary_control_ip=original.endpoint),
        machine_token_id=drone["id"], load_config=load)
    registry.accept_candidate(candidate.candidate_id, FleetCandidateAcceptRequest(
        pos_id=7, ip=original.endpoint, mavlink_port=14550), load_config=load,
        save_config=lambda values: station.write("fleet", values),
        validate_and_process_config=lambda values, *args, **kwargs: {"updated_config": values})
    deps = SimpleNamespace(get_project_service=lambda **kwargs: service, project_mode="sitl",
                           fleet_candidate_registry=registry, load_config=load, active_station_store=lambda: station)
    app = FastAPI()
    app.add_middleware(MDSAuthMiddleware)
    app.include_router(create_receiver_configuration_router(deps))
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, admin=admin, drone=drone, other=other, viewer=viewer,
                              target=original, registry=registry, service=service, station=station, deps=deps,
                              query={"hw_id": 1, "node_uuid": original.node_uuid, "runtime_mode": "sitl"})


def review(api):
    response = api.client.get(ADMIN_PATH, headers=headers(api.admin))
    assert response.status_code == 200, response.text
    return response.json()


def publish(api):
    baseline = review(api)
    return api.client.put(ADMIN_PATH, headers=headers(api.admin), json={
        key: baseline[key] for key in ("target", "project_id", "resource_revision", "expected_generation", "mission_source_digest",
                                     "effective_configuration_digest")})


def test_review_publish_and_fetch_use_real_identity_and_machine_credentials(api):
    assert review(api)["target"]["token_id"] == api.drone["id"]
    saved = publish(api)
    assert saved.status_code == 200, saved.text
    assert saved.json()["operational_adoption"] is False
    fetched = api.client.get(FETCH_PATH, params=api.query, headers=headers(api.drone))
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["projection"]["payload"]["fleet"][0]["pos_id"] == 7
    assert fetched.json()["intent_id"] == saved.json()["intent_id"]
    assert fetched.headers["cache-control"] == "no-store"
    repeated = api.client.get(FETCH_PATH, params=api.query,
        headers={**headers(api.drone), "If-None-Match": fetched.headers["etag"]})
    assert repeated.status_code == 304 and not repeated.content


def test_another_valid_drone_token_cannot_fetch_or_use_etag(api):
    assert publish(api).status_code == 200
    permitted = api.client.get(FETCH_PATH, params=api.query, headers=headers(api.drone))
    denied = api.client.get(FETCH_PATH, params=api.query,
        headers={**headers(api.other), "If-None-Match": permitted.headers["etag"]})
    assert denied.status_code == 403
    assert "projection" not in denied.json()


@pytest.mark.parametrize("field,value", [("node_uuid", "different-node"), ("runtime_mode", "real"), ("hw_id", 2)])
def test_changed_identity_does_not_get_projection(api, field, value):
    assert publish(api).status_code == 200
    response = api.client.get(FETCH_PATH, params={**api.query, field: value}, headers=headers(api.drone))
    assert response.status_code in {403, 409}
    assert "projection" not in response.json()


def test_admin_and_viewer_tokens_are_not_native_receiver_credentials(api):
    assert publish(api).status_code == 200
    for token in (api.admin, api.viewer):
        assert api.client.get(FETCH_PATH, params=api.query, headers=headers(token)).status_code == 403
    assert api.client.get(ADMIN_PATH, headers=headers(api.drone)).status_code == 403


def test_stale_review_cannot_create_an_assignment(api):
    data = review(api)
    data["target"]["node_uuid"] = "different-node"
    response = api.client.put(ADMIN_PATH, headers=headers(api.admin), json={
        key: data[key] for key in ("target", "project_id", "resource_revision", "expected_generation")})
    assert response.status_code == 409
    assert api.service.catalog._db.execute("SELECT COUNT(*) FROM configuration_assignments").fetchone()[0] == 0


def test_anonymous_machine_fetch_retains_existing_trusted_lan_posture(api, monkeypatch):
    assert publish(api).status_code == 200
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "false")
    response = api.client.get(FETCH_PATH, params=api.query)
    assert response.status_code == 200
    assert api.client.get(ADMIN_PATH).status_code == 401


def test_revoked_token_cannot_fetch_previously_reviewed_intent(api):
    assert publish(api).status_code == 200
    auth = AuthService(AuthSettings.from_env())
    auth.store.revoke_token(api.drone["id"])
    assert api.client.get(FETCH_PATH, params=api.query, headers=headers(api.drone)).status_code == 401


def test_resync_targets_are_exact_idempotent_and_offline_without_flight_calls(api):
    endpoint = FETCH_PATH + '/resync'
    first = api.client.post(endpoint, headers=headers(api.admin), json={'hw_ids': ['1', '01', '2']})
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['operational_adoption'] is False
    assert [row['hw_id'] for row in result['results']] == ['1', '2']
    assert result['results'][0]['stage'] == 'waiting'
    assert result['results'][1]['state'] == 'review'
    count = api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0]
    again = api.client.post(endpoint, headers=headers(api.admin), json={'hw_ids': ['1']})
    assert again.status_code == 200
    assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == count


def test_resync_enforces_admin_and_revoked_receiver_principal(api):
    for token in (api.viewer, api.drone):
        assert api.client.post(FETCH_PATH + '/resync', headers=headers(token), json={'hw_ids': ['1']}).status_code == 403
    auth = AuthService(AuthSettings.from_env())
    auth.store.revoke_token(api.drone['id'])
    response = api.client.post(FETCH_PATH + '/resync', headers=headers(api.admin), json={'hw_ids': ['1']})
    assert response.status_code == 200
    assert response.json()['results'][0]['state'] == 'review'
    assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 0


@pytest.mark.parametrize('ids', [[], [''], ['-1'], ['١'], ['1;reboot'], ['1' * 90], [True]])
def test_resync_rejects_malformed_targets_before_any_publication(api, ids):
    response = api.client.post(FETCH_PATH + '/resync', headers=headers(api.admin), json={'hw_ids': ids})
    assert response.status_code == 422
    assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 0


def test_resync_storage_errors_are_safe_and_preserve_scope_pin(api, monkeypatch):
    import api_routes.receiver_configuration as routes
    def broken(*_args, **kwargs):
        assert kwargs['expected_scope'][1] == 1
        raise OSError('secret-path/password=value')
    monkeypatch.setattr(routes, 'current_publication', broken)
    response = api.client.post(FETCH_PATH + '/resync', headers=headers(api.admin), json={'hw_ids': ['1']})
    assert response.status_code == 200
    assert response.json()['results'][0]['state'] == 'unknown'
    assert 'secret-path' not in response.text and 'password' not in response.text


def test_legacy_file_station_does_not_claim_atomic_delivery(api):
    api.deps.active_station_store = lambda: None
    assert api.client.get(ADMIN_PATH, headers=headers(api.admin)).status_code == 503
    assert api.client.get(FETCH_PATH, params=api.query, headers=headers(api.drone)).status_code == 503


def test_installed_mission_review_fetch_and_conditional_receipts_are_bound(api, tmp_path):
    from tests.test_receiver_mission_assignment import install
    baseline = review(api)
    install(api.service, baseline['project_id'], api.target, tmp_path, 'installed')
    ready = review(api)
    assert ready['mission_source_digest'] is not None
    first = publish(api)
    assert first.status_code == 200, first.text
    manifest = first.json()['projection']['mission_assets']
    assert manifest['assets']['standard_show']['selector'] == 7
    fetched = api.client.get(FETCH_PATH, params=api.query, headers=headers(api.drone))
    assert fetched.status_code == 200
    assert fetched.json() == first.json()
    install(api.service, baseline['project_id'], api.target, tmp_path, 'changed')
    stale = api.client.put(ADMIN_PATH, headers=headers(api.admin),
        json={key: ready[key] for key in ready if key != 'operational_adoption'})
    assert stale.status_code == 409
    unchanged = api.client.get(FETCH_PATH, params=api.query,
        headers={**headers(api.drone), 'If-None-Match': fetched.headers['etag']})
    assert unchanged.status_code == 200
    assert unchanged.json()["projection"]["revision"] == 2
    second = publish(api)
    assert second.status_code == 200, second.text
    updated = api.client.get(FETCH_PATH, params=api.query,
        headers={**headers(api.drone), 'If-None-Match': fetched.headers['etag']})
    assert updated.status_code == 200
    assert updated.json()['intent_id'] != first.json()['intent_id']
    assert updated.json()['projection']['revision'] == 2


def test_object_transfer_requires_current_intent_identity_and_scoped_digest(api, tmp_path):
    from tests.test_receiver_mission_assignment import install
    baseline = review(api)
    install(api.service, baseline['project_id'], api.target, tmp_path, 'installed')
    first = publish(api).json()
    asset = first['projection']['mission_assets']['assets']['standard_show']
    query = {**api.query, 'intent_id': first['intent_id'], 'sha256': asset['sha256']}
    path = FETCH_PATH + '/object'
    fetched = api.client.get(path, params=query, headers=headers(api.drone))
    assert fetched.status_code == 200, fetched.text
    assert len(fetched.content) == asset['size_bytes']
    import hashlib
    assert hashlib.sha256(fetched.content).hexdigest() == asset['sha256']
    assert fetched.headers['cache-control'] == 'no-store'
    assert int(fetched.headers['content-length']) == asset['size_bytes']
    assert api.client.get(path, params=query, headers=headers(api.other)).status_code == 403
    assert api.client.get(path, params={**query, 'sha256': 'b' * 64}, headers=headers(api.drone)).status_code == 404
    install(api.service, baseline['project_id'], api.target, tmp_path, 'changed')
    assert publish(api).status_code == 200
    assert api.client.get(path, params=query, headers=headers(api.drone)).status_code == 409
