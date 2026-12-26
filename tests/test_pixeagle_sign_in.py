"""Exercise the station's one-use authorization code and viewer session link."""

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from html.parser import HTMLParser
import secrets
import time
from uuid import uuid4

from authlib.oauth2.rfc6749.errors import InvalidRequestError
from authlib.oidc.core import CodeIDToken
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey
import pytest

from api_routes.pixeagle import CAMERA_RECEIVER_ROUTE
from api_routes.pixeagle_sign_in import create_pixeagle_sign_in_router
from pixeagle_pairing import CAMERA_SIGN_IN, STATION_SIGN_IN
from pixeagle_sign_in import (
    BrowserIdentity, PairedClient, SignInRequest, SignInState, StationIssuer, station_key,
)
from tests.test_pixeagle_pairing import CAMERA, ORIGIN, _client, _login, api, headers, prepared  # noqa: F401


class _Form(HTMLParser):
    def __init__(self):
        super().__init__()
        self.action = None
        self.fields = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "form":
            assert values["method"] == "post"
            self.action = values["action"]
        if tag == "input":
            self.fields[values["name"]] = values["value"]


@pytest.fixture
def flow(tmp_path):
    now = int(time.time())
    key_path = tmp_path / "station-signing.json"
    key = station_key(key_path)
    assert station_key(key_path).as_dict(private=False) == key.as_dict(private=False)
    assert key_path.stat().st_mode & 0o777 == 0o600
    client = PairedClient(str(uuid4()), "https://station.test", "https://camera.test", 2, secrets.token_urlsafe(32))
    identity = BrowserIdentity("demo-viewer", str(uuid4()), uuid4().hex, 1, "viewer", now - 5, now + 600)
    signed_out = set()
    issuer = StationIssuer(SignInState(), client, key, lambda session: session.sid not in signed_out)
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    authorize_fields = {
        "client_id": client.client_id, "response_type": "code", "response_mode": "form_post", "scope": "openid",
        "redirect_uri": client.get_default_redirect_uri(), "state": secrets.token_urlsafe(32),
        "nonce": secrets.token_urlsafe(32), "code_challenge": challenge, "code_challenge_method": "S256",
    }
    token_fields = {"grant_type": "authorization_code", "redirect_uri": client.get_default_redirect_uri(),
                    "code_verifier": verifier}
    basic = base64.b64encode(f"{client.client_id}:{client.secret}".encode()).decode()

    def authorize(**changes):
        query = {key: value for key, value in {**authorize_fields, **changes}.items() if value is not None}
        request = SignInRequest("GET", client.issuer + "/authorize", query, {})
        return issuer.authorize(request, identity)

    def redeem(code, **changes):
        request = SignInRequest("POST", client.issuer + "/token", {**token_fields, "code": code, **changes},
                                {"Authorization": f"Basic {basic}"})
        return issuer.redeem(request)

    return issuer, authorize, redeem, identity, authorize_fields, signed_out, key


def _read_code(reply, client, state):
    status, body, headers = reply
    assert status == 200 and headers["Cache-Control"] == "no-store" and "Location" not in headers
    form = _Form()
    form.feed(body)
    assert form.action == client.get_default_redirect_uri() and form.fields["state"] == state
    return form.fields["code"]


def test_authorization_response_and_token_are_bound_to_one_station_session(flow):
    issuer, authorize, redeem, identity, fields, signed_out, key = flow
    code = _read_code(authorize(), issuer.client, fields["state"])
    assert redeem(code, code_verifier=secrets.token_urlsafe(32))[0] == 400
    assert redeem(code, redirect_uri=issuer.client.get_default_redirect_uri() + "/extra")[0] == 400
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(redeem, (code, code)))
    assert sorted(reply[0] for reply in replies) == [200, 400]
    _, tokens, _ = next(reply for reply in replies if reply[0] == 200)
    decoded = jwt.decode(tokens["id_token"], RSAKey.import_key(key.as_dict(private=False)), algorithms=["RS256"])
    claims = CodeIDToken(decoded.claims, decoded.header,
                         options={"iss": {"essential": True, "value": issuer.client.issuer}},
                         params={"client_id": issuer.client.client_id, "nonce": fields["nonce"],
                                 "access_token": tokens["access_token"]})
    claims.validate()
    assert claims["role"] == "viewer" and claims["pairing_revision"] == 2
    assert claims["sub"] == identity.account_id and claims["sid"] == identity.sid
    assert issuer.introspect(tokens["access_token"])["sid"] == identity.sid
    signed_out.add(identity.sid)
    assert issuer.introspect(tokens["access_token"]) == {"active": False}


@pytest.mark.parametrize("changes", [{"response_mode": None}, {"response_mode": "query"},
                                    {"code_challenge_method": "plain"}, {"nonce": None},
                                    {"redirect_uri": "https://other.test/callback"}])
def test_unsafe_authorization_parameters_cannot_issue_code(flow, changes):
    issuer, authorize, *_ = flow
    with pytest.raises(InvalidRequestError):
        authorize(**changes)
    assert not issuer.state.codes


@pytest.mark.parametrize("sign_in_approved", [True, False])
def test_paired_sign_in_over_the_station_routes_is_viewer_only_and_checks_logout(api, monkeypatch, tmp_path, sign_in_approved):
    browser = _client(api, monkeypatch, tmp_path)
    browser.app.include_router(create_pixeagle_sign_in_router(api.deps))
    session = _login(browser)
    companion = TestClient(browser.app, base_url=ORIGIN)
    machine = headers(api.drone)

    async def preflight(*args, **kwargs):
        return True

    async def verified_camera(*args, **kwargs):
        return None

    monkeypatch.setattr("api_routes.pixeagle.verify_camera_endpoint", preflight)
    monkeypatch.setattr("api_routes.pixeagle.camera_supports_sign_in", preflight)
    monkeypatch.setattr("api_routes.pixeagle.read_camera_context", verified_camera)

    def work():
        response = companion.get(CAMERA_RECEIVER_ROUTE, params=api.query, headers=machine)
        assert response.status_code == 200, response.text
        return response.json()

    def reply(task, outcome):
        response = companion.post(CAMERA_RECEIVER_ROUTE, params=api.query, headers=machine,
                                  json={"work_id": task["work_id"], "result": outcome})
        assert response.status_code == 204, response.text

    status = browser.get(CAMERA).json()
    assert browser.post(CAMERA, headers=session, json={"action": "connect", "review": status["review"]}).status_code == 200
    origin = "https://camera.test"
    reply(work(), {"instance_id": str(uuid4()), "camera_origin": origin, "revision": 0})
    stage = work()
    proposal = stage["request"]["proposal"]
    registration = proposal["sign_in"]
    assert registration["version"] == 1 and "d" not in registration["jwk"]
    client_id = proposal["binding"]["pairing_id"]
    outcome = {"operation_id": proposal["operation_id"], "state": "pending", "revision": 0}
    reply(stage, outcome)
    approved = {**outcome, "state": "approved", "revision": 1}
    if sign_in_approved:
        approved["sign_in_approved"] = True
    reply(work(), approved)
    launched = browser.get(CAMERA + "/open", follow_redirects=False)
    if not sign_in_approved:
        assert launched.headers["location"] == origin + "/pixeagle/"
        assert browser.get(CAMERA).json()["state"] == "connected"
        return
    assert launched.headers["location"] == origin + CAMERA_SIGN_IN

    async def older_camera(*args, **kwargs):
        return False

    monkeypatch.setattr("api_routes.pixeagle.camera_supports_sign_in", older_camera)
    launched = browser.get(CAMERA + "/open", follow_redirects=False)
    assert launched.headers["location"] == origin + "/pixeagle/"

    callback = origin + CAMERA_SIGN_IN + "/callback"
    basic = (client_id, registration["client_secret"])

    def finish_sign_in(operator):
        verifier = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        fields = {"client_id": client_id, "response_type": "code", "response_mode": "form_post", "scope": "openid",
                  "redirect_uri": callback, "state": secrets.token_urlsafe(32), "nonce": nonce,
                  "code_challenge": challenge, "code_challenge_method": "S256"}
        assert companion.get(STATION_SIGN_IN + "/authorize", params=fields).status_code == 401
        authorized = operator.get(STATION_SIGN_IN + "/authorize", params=fields, follow_redirects=False)
        assert authorized.status_code == 200, authorized.text
        assert "Location" not in authorized.headers and authorized.headers["Referrer-Policy"] == "strict-origin"
        form = _Form()
        form.feed(authorized.text)
        assert form.action == callback and form.fields["state"] == fields["state"]
        code = {"grant_type": "authorization_code", "code": form.fields["code"], "code_verifier": verifier,
                "redirect_uri": callback}
        assert companion.post(STATION_SIGN_IN + "/token", data=code, auth=(client_id, "wrong")).status_code == 401
        assert operator.post(STATION_SIGN_IN + "/token", data=code, auth=basic).status_code == 400
        token = companion.post(STATION_SIGN_IN + "/token", data=code, auth=basic)
        assert token.status_code == 200, token.text
        assert companion.post(STATION_SIGN_IN + "/token", data=code, auth=basic).status_code == 400
        data = token.json()
        claims = jwt.decode(data["id_token"], RSAKey.import_key(registration["jwk"]), algorithms=["RS256"]).claims
        assert claims["role"] == "viewer" and claims["iss"] == ORIGIN and claims["aud"] == client_id
        assert claims["nonce"] == nonce and claims["pairing_revision"] == 1
        return data["access_token"], claims

    another_browser = TestClient(browser.app, base_url=ORIGIN)
    _login(another_browser)
    first, first_claims = finish_sign_in(browser)
    second, second_claims = finish_sign_in(another_browser)
    assert first_claims["sub"] == second_claims["sub"] and first_claims["sid"] != second_claims["sid"]

    def introspect(token):
        return companion.post(STATION_SIGN_IN + "/introspect", data={"token": token}, auth=basic).json()

    assert introspect(first)["active"] and introspect(second)["active"]
    assert browser.post("/api/v1/auth/logout", headers=session).status_code == 200
    assert introspect(first) == {"active": False} and introspect(second)["active"]
    assert companion.post(STATION_SIGN_IN + "/revoke", data={"token": second}, auth=basic).status_code == 200
    assert introspect(second) == {"active": False}
