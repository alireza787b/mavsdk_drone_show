"""Pairing is isolated from portable projects and aircraft configuration delivery."""

import time
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from api_routes.auth import create_auth_router
from api_routes.pixeagle import CAMERA_RECEIVER_ROUTE, create_pixeagle_router
from pixeagle_pairing import CameraReviewChanged, CameraScope, CameraStationStore
from pixeagle_transport import PixEagleUnavailable
from src.security.auth import AuthService
from tests.test_receiver_configuration import prepared  # noqa: F401
from tests.test_receiver_configuration_api import api, headers, publish  # noqa: F401


ORIGIN = "https://station.test"
CAMERA = "/api/v1/fleet/camera/1"


def _client(api, monkeypatch, tmp_path):
    assert publish(api).status_code == 200
    monkeypatch.setenv("MDS_AUTH_SECURE_COOKIES", "true")
    monkeypatch.setenv("MDS_AUTH_CSRF_ENABLED", "true")
    monkeypatch.setenv("MDS_AUTH_SESSION_SECRET_FILE", str(tmp_path / "session-secret"))
    monkeypatch.setenv("MDS_AUTH_CSRF_SECRET_FILE", str(tmp_path / "csrf-secret"))
    auth = AuthService()
    auth.store.upsert_user("admin", password="test-password", role="admin")
    api.deps.Params = None
    api.deps.get_all_heartbeats = lambda: {"1": {
        "received_at_gcs_ms": int(time.time() * 1000), "network_info": {"camera_pairing_available": True},
    }}
    api.client.app.include_router(create_auth_router(api.deps))
    api.client.app.include_router(create_pixeagle_router(api.deps))
    return TestClient(api.client.app, base_url=ORIGIN)


def _login(client):
    logged_in = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
    assert logged_in.status_code == 200
    return {"Origin": ORIGIN, "X-MDS-CSRF-Token": logged_in.json()["csrf_token"]}


def test_station_without_optional_viewer_packages_skips_sign_in_registration(monkeypatch, tmp_path):
    import sys
    from api_routes.pixeagle import _sign_in_registration

    monkeypatch.setitem(sys.modules, "pixeagle_sign_in", None)
    monkeypatch.setenv("MDS_AUTH_USERS_FILE", str(tmp_path / "users.json"))
    assert _sign_in_registration(AuthService()) is None
    assert not (tmp_path / "pixeagle-issuer.json").exists()


def test_only_interactive_admin_can_connect_and_only_matching_receiver_gets_work(api, monkeypatch, tmp_path):
    client = _client(api, monkeypatch, tmp_path)
    assert client.post(CAMERA, headers=headers(api.admin),
                       json={"action": "connect", "review": "0" * 64}).status_code == 403
    browser = _login(client)
    review = client.get(CAMERA).json()["review"]
    assert client.post(CAMERA, headers={**browser, "Origin": "https://other.test"},
                       json={"action": "connect", "review": review}).status_code == 403
    initiate = client.post(CAMERA, headers=browser, json={"action": "connect", "review": review})
    assert initiate.status_code == 200, initiate.text
    assert initiate.json()["state"] == "describe"
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "false")
    path = CAMERA_RECEIVER_ROUTE
    assert client.get(path, params=api.query).status_code == 401
    assert client.get(path, params=api.query, headers=headers(api.other)).status_code == 403
    assert client.get(path, params={**api.query, "node_uuid": str(uuid4())}, headers=headers(api.drone)).status_code == 403
    work = client.get(path, params=api.query, headers=headers(api.drone))
    assert work.status_code == 200, work.text
    assert work.json()["request"] == {"version": 1, "operation": "describe"}


@pytest.mark.parametrize("recovery", ["ordinary", "reapprove", "disconnect_after_loss", "disconnect_after_rotation", "retire"])
def test_camera_approval_reads_verified_context_and_revokes_locally_first(api, monkeypatch, tmp_path, recovery):
    client = _client(api, monkeypatch, tmp_path)
    browser = _login(client)
    machine = headers(api.drone)
    review = client.get(CAMERA).json()["review"]
    assert client.post(CAMERA, headers=browser,
                       json={"action": "connect", "https_port": 8443, "review": review}).status_code == 200

    def next_work():
        response = client.get(CAMERA_RECEIVER_ROUTE, params=api.query, headers=machine)
        assert response.status_code == 200, response.text
        return response.json()

    def respond(work, result):
        response = client.post(CAMERA_RECEIVER_ROUTE, params=api.query, headers=machine,
                               json={"work_id": work["work_id"], "result": result})
        assert response.status_code == 204, response.text

    instance = str(uuid4())
    description = next_work()

    async def unavailable(endpoint, **kwargs):
        raise PixEagleUnavailable("untrusted fixture")

    monkeypatch.setattr("api_routes.pixeagle.verify_camera_endpoint", unavailable)
    respond(description, {"instance_id": instance, "camera_origin": "https://camera.test:8443", "revision": 0})
    before_tls = client.get(CAMERA).json()
    assert before_tls["state"] == "describe"
    assert "camera_origin" not in before_tls
    assert next_work() == description

    async def preflight(endpoint, *, ssl_context):
        assert endpoint.addresses == ("192.0.2.11",)
        assert endpoint.authority == "camera.test:8443"

    monkeypatch.setattr("api_routes.pixeagle.verify_camera_endpoint", preflight)
    respond(description, {"instance_id": instance, "camera_origin": "https://camera.test:8443", "revision": 0})
    stage = next_work()
    proposal = stage["request"]["proposal"]
    assert proposal["binding"]["node_uuid"] == api.query["node_uuid"]
    assert "pixcam_" not in str(stage)
    agree = {"operation_id": proposal["operation_id"], "state": "pending", "revision": 0}
    respond(stage, agree)
    status = client.get(CAMERA).json()
    assert status["state"] == "approve"
    opening = CAMERA + "/open"
    assert client.get(opening, follow_redirects=False).status_code == 409
    assert status["comparison"] == proposal["operation_id"][:6].upper()
    assert "verifier" not in str(status)

    contexts = []

    async def verify(endpoint, *, instance_id, bearer, ssl_context):
        assert endpoint.addresses == ("192.0.2.11",)
        assert str(instance_id) == instance
        assert bearer.startswith("pixcam_")
        contexts.append(endpoint.authority)

    monkeypatch.setattr("api_routes.pixeagle.read_camera_context", verify)
    receipt = next_work()
    # Repeating the stage reply after transition cannot advance the receipt.
    respond(stage, agree)
    assert next_work() == receipt
    respond(receipt, {**agree, "state": "approved", "revision": 1})
    status = client.get(CAMERA).json()
    assert status["state"] == "connected"
    assert contexts == ["camera.test:8443"]
    assert "pixcam_" not in str(status)
    assert client.get(opening, headers=machine, follow_redirects=False).status_code in {401, 403}
    opened = client.get(opening + "?next=https://other.test", follow_redirects=False)
    assert opened.status_code == 303, opened.text
    assert opened.headers["location"] == "https://camera.test:8443/pixeagle/"
    assert opened.headers["cache-control"] == "no-store"
    assert not opened.headers.get("set-cookie")
    monkeypatch.setattr("api_routes.pixeagle.read_camera_context", unavailable)
    assert client.get(opening, follow_redirects=False).status_code == 503
    monkeypatch.setattr("api_routes.pixeagle.read_camera_context", verify)

    if recovery == "reapprove":
        former_review = status["review"]
        repair = {"action": "reconnect", "https_port": 8443, "expected_revision": status["preference_revision"],
                  "review": status["review"]}
        assert client.post(CAMERA, headers=browser, json=repair).json()["state"] == "stage"
        rotation = next_work()
        operation = rotation["request"]["proposal"]["operation_id"]
        respond(rotation, {"operation_id": operation, "state": "approval_required", "revision": 0})
        needs_approval = client.get(CAMERA).json()
        assert needs_approval["state"] == "reapprove"
        assert needs_approval["preference"] == status["preference"]
        assert "camera_origin" not in needs_approval
        assert "pixcam_" not in (tmp_path / "pixeagle-pairings.json").read_text()
        assert client.get(CAMERA_RECEIVER_ROUTE, params=api.query, headers=machine).status_code == 204
        assert client.post(CAMERA, headers=browser, json=repair).status_code == 409
        repair["review"] = needs_approval["review"]
        assert client.post(CAMERA, headers=browser, json=repair).json()["state"] == "describe"
        respond(next_work(), {"instance_id": instance, "camera_origin": "https://camera.test:8443", "revision": 0})
        fresh = next_work()
        fresh_proposal = fresh["request"]["proposal"]
        assert fresh_proposal["kind"] == "connect"
        assert fresh_proposal["binding"]["pairing_id"] != proposal["binding"]["pairing_id"]
        consent = {"operation_id": fresh_proposal["operation_id"], "state": "pending", "revision": 0}
        respond(fresh, consent)
        assert client.get(CAMERA).json()["state"] == "approve"
        respond(next_work(), {**consent, "state": "approved", "revision": 1})
        status = client.get(CAMERA).json()
        assert status["state"] == "connected"
        stale = client.post(CAMERA, headers=browser, json={
            "action": "disconnect", "expected_revision": status["preference_revision"], "review": former_review,
        })
        assert stale.status_code == 409

    removal_review = status["review"]
    if recovery == "disconnect_after_rotation":
        renew = client.post(CAMERA, headers=browser, json={
            "action": "reconnect", "https_port": 8443,
            "expected_revision": status["preference_revision"], "review": status["review"],
        })
        assert renew.status_code == 200 and renew.json()["state"] == "stage", renew.text
        rotation = next_work()
        operation = rotation["request"]["proposal"]["operation_id"]
        renewed = {"operation_id": operation, "state": "approved", "revision": 2}
        respond(rotation, renewed)
        confirm = next_work()
        assert confirm["request"]["operation"] == "confirm"
        respond(confirm, renewed)
        assert client.get(CAMERA).json()["revision"] == 2

    assert client.post("/api/v1/auth/logout",
                       headers={"X-MDS-CSRF-Token": browser["X-MDS-CSRF-Token"]}).status_code == 403
    stale = client.post(CAMERA, headers=browser, json={"action": "disconnect", "review": review})
    assert stale.status_code == 409
    assert client.get(CAMERA).json()["state"] == "connected"
    disconnected = client.post(CAMERA, headers=browser,
                               json={"action": "disconnect", "expected_revision": status["preference_revision"],
                                     "review": removal_review})
    assert disconnected.status_code == 200, disconnected.text
    assert disconnected.json()["state"] == "disconnect"
    assert disconnected.json()["preference"] is None
    assert client.get(opening, follow_redirects=False).status_code == 409
    assert "pixcam_" not in (tmp_path / "pixeagle-pairings.json").read_text()
    revoked = next_work()
    assert revoked["request"]["operation"] == "revoke"
    if recovery == "retire":
        retire = {"action": "retire", "review": disconnected.json()["review"],
                  "expected_revision": disconnected.json()["preference_revision"]}
        assert client.post(CAMERA, headers=machine, json=retire).status_code == 403
        assert client.post(CAMERA, headers=browser, json={**retire, "review": removal_review}).status_code == 409
        assert next_work() == revoked
        retired = client.post(CAMERA, headers=browser, json=retire)
        assert retired.status_code == 200 and retired.json()["unconfirmed_removal"]
        assert retired.json()["state"] == "off" and retired.json()["preference"] is None
        assert client.post(CAMERA, headers=browser, json=retire).status_code == 409
        assert client.get(CAMERA_RECEIVER_ROUTE, params=api.query, headers=machine).status_code == 204
        assert client.get(opening, follow_redirects=False).status_code == 409
        return
    state, revision = ("approval_absent", 1) if recovery == "disconnect_after_loss" else ("revoked", 2)
    if recovery == "disconnect_after_rotation":
        assert revoked["request"]["expected_revision"] == 2
        revision = 3
    respond(revoked, {"operation_id": str(uuid4()), "state": state, "revision": revision})
    assert next_work() == revoked
    respond(revoked, {"operation_id": revoked["request"]["operation_id"], "state": state, "revision": revision})
    assert client.get(CAMERA).json()["state"] == "off"


def test_expired_pending_stage_is_revoked_and_survives_project_switch(tmp_path):
    now = [1_800_000_000]
    store = CameraStationStore(tmp_path / "pairings.json", clock=lambda: now[0])
    scope = CameraScope(str(uuid4()), ORIGIN, "project", 1, str(uuid4()), "sitl", 1, "token")
    store.begin(scope, https_port=None, review=store.inspect(scope)["review"])
    description = store.work(scope)
    store.accept(scope, description["work_id"], {
        "instance_id": str(uuid4()), "camera_origin": "https://camera.test", "revision": 0,
    })
    stage = store.work(scope)
    now[0] = stage["request"]["proposal"]["expires_at"]
    revoke = store.maintain(scope, enabled=True)
    assert revoke["request"]["operation"] == "revoke"
    assert "pixcam_" not in store.path.read_text()
    switched = replace(scope, project_id="other-project", workspace_generation=2)
    assert store.work(switched) == revoke
    with pytest.raises(CameraReviewChanged):
        store.begin(switched, https_port=None, review=store.inspect(switched)["review"])
    assert store.work(scope) == revoke
    store.accept(switched, revoke["work_id"], {
        "operation_id": revoke["request"]["operation_id"], "state": "revoked", "revision": 2,
    })
    assert store.inspect(switched)["state"] == "off"


def test_dashboard_navigation_explains_failed_camera_access(api, monkeypatch, tmp_path):
    client = _client(api, monkeypatch, tmp_path)
    url = CAMERA + "/open"
    browser = {"Accept": "text/html,application/xhtml+xml"}

    def check(code, action):
        response = client.get(url, headers=browser)
        assert response.status_code == code
        assert response.headers["content-type"].startswith("text/html")
        assert response.headers["cache-control"] == "no-store"
        assert action in response.text
        assert "private details" not in response.text

    check(401, "Sign in to MDS")
    _login(client)
    check(409, 'href="/fleet-ops?camera=1"')

    from fastapi import HTTPException

    for code, action in [(403, "Sign in to MDS"), (503, "Try again")]:
        def denied(*args):
            raise HTTPException(code, "private details")

        monkeypatch.setattr("api_routes.pixeagle.active_camera", denied)
        check(code, action)
        response = client.get(url)
        assert response.status_code == code
        assert response.json()["detail"] == "private details"


def _request_camera(store, scope, instance):
    store.begin(scope, review=store.inspect(scope)["review"], https_port=None)
    describe = store.work(scope)
    store.accept(scope, describe["work_id"], {
        "instance_id": instance, "camera_origin": "https://camera.test", "revision": 4,
    })
    return store.work(scope)


def test_refused_station_transfer_requires_exact_unstaged_connect(tmp_path):
    store = CameraStationStore(tmp_path / "pairings.json")
    scope = CameraScope(str(uuid4()), ORIGIN, "project", 1, str(uuid4()), "sitl", 1, "token")
    instance = str(uuid4())
    stage = _request_camera(store, scope, instance)
    proposal = stage["request"]["proposal"]
    receipt = {"operation_id": proposal["operation_id"], "state": "station_in_use", "revision": 4}
    store.accept(scope, str(uuid4()), receipt)
    for wrong in ({"operation_id": str(uuid4())}, {"revision": 5}):
        with pytest.raises(CameraReviewChanged):
            store.accept(scope, stage["work_id"], {**receipt, **wrong})
    assert store.work(scope) == stage
    store.accept(scope, stage["work_id"], receipt)
    assert store.inspect(scope)["state"] == "station_in_use"
    assert store.inspect(scope)["camera_origin"] == "https://camera.test"
    assert proposal["binding"]["pairing_id"] not in store.path.read_text()
    assert store.maintain(scope, enabled=True) is None
    assert "pixcam_" not in store.path.read_text()
    retry = _request_camera(store, scope, instance)
    second = retry["request"]["proposal"]
    assert second["binding"]["pairing_id"] != proposal["binding"]["pairing_id"]
    assert second["operation_id"] != proposal["operation_id"]
    store.accept(scope, retry["work_id"], {**receipt, "operation_id": second["operation_id"], "state": "pending"})
    pending = store.work(scope)
    with pytest.raises(CameraReviewChanged):
        store.accept(scope, pending["work_id"], {**receipt, "operation_id": second["operation_id"]})
    assert store.inspect(scope)["state"] == "approve"


@pytest.mark.parametrize("replaced_node", [True, False])
def test_reviewed_retirement_isolates_original_revocation_from_new_pairing(tmp_path, replaced_node):
    import json

    store = CameraStationStore(tmp_path / "pairings.json")
    scope = CameraScope(str(uuid4()), ORIGIN, "project", 1, str(uuid4()), "sitl", 1, "token")
    old_instance = str(uuid4())
    stage = _request_camera(store, scope, old_instance)
    proposal = stage["request"]["proposal"]
    proof = store.accept(scope, stage["work_id"], {
        "operation_id": proposal["operation_id"], "state": "approved", "revision": 5,
    })
    store.verified(scope, proof["work_id"])
    assert store.preview(scope, https_port=None)
    previous = store.inspect(scope)["review"]
    with pytest.raises(CameraReviewChanged):
        store.retire(scope, review=previous, actor="admin")
    current = replace(scope, node_uuid=str(uuid4()), machine_token_id="new") if replaced_node else scope
    store.disconnect(current, review=store.inspect(current)["review"])
    revoke = store.work(scope)
    review = store.inspect(current)["review"]
    with pytest.raises(CameraReviewChanged):
        store.retire(current, review=previous, actor="admin")
    with pytest.raises(CameraReviewChanged):
        store.retire(replace(current, node_uuid=str(uuid4())), review=review, actor="admin")
    store.retire(current, review=review, actor="admin")
    assert store.inspect(current)["unconfirmed_removal"]
    assert store.work(scope) is None
    assert store.preview(scope, https_port=None) is None
    assert not store.known_aircraft("sitl")
    assert "pixcam_" not in store.path.read_text()
    archived, = json.loads(store.path.read_text())["aircraft"].values()
    assert archived["revocation"] == revoke and archived["retired_by"] == "admin"
    replacement = _request_camera(store, current, str(uuid4()))
    store.accept(current, revoke["work_id"], {
        "operation_id": revoke["request"]["operation_id"], "state": "revoked", "revision": 6,
    })
    assert store.work(current) == replacement
    with pytest.raises(CameraReviewChanged):
        store.retire(current, review=review, actor="admin")
