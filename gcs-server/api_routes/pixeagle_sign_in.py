"""Serve browser sign-in to fixed, paired PixEagle clients."""

from __future__ import annotations

from base64 import b64encode
from functools import lru_cache, partial
import hashlib
import re
import time
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from api_routes.pixeagle import _browser, _origin, _preferences, _scope, _store
from pixeagle_pairing import STATION_SIGN_IN
from src.security.auth import SESSION_COOKIE_NAME, VALID_ROLES, build_auth_service


_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_FORM = "application/x-www-form-urlencoded"
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{32,128}")
_AUTHORIZATION_FIELDS = {
    "client_id", "redirect_uri", "response_type", "response_mode", "scope", "code_challenge",
    "code_challenge_method", "state", "nonce",
}
_TOKEN_FIELDS = {"grant_type", "redirect_uri", "code", "code_verifier"}


def _failure(status, error):
    return JSONResponse({"error": error}, status_code=status, headers=_NO_STORE)


def _parameters(raw):
    try:
        items = parse_qsl(raw, strict_parsing=True, errors="strict", max_num_fields=16, keep_blank_values=True)
    except (ValueError, UnicodeError):
        return {}
    fields = dict(items)
    return fields if len(fields) == len(items) else {}


async def _client_form(request):
    if (request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != _FORM
            or request.query_params or request.headers.get("origin") or request.headers.get("cookie")
            or len(request.headers.get("authorization", "")) > 512):
        return {}
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 4096:
            return {}
        data.extend(chunk)
    try:
        return _parameters(data.decode("ascii"))
    except UnicodeError:
        return {}


def _uuid4(value):
    try:
        parsed = UUID(value)
    except (ValueError, TypeError, AttributeError):
        return False
    return parsed.version == 4 and str(parsed) == value


def _profile_enabled(auth):
    settings = auth.settings
    return settings.dashboard_auth_enabled and settings.secure_cookies and settings.csrf_enabled


def _registered_client(deps, auth, origin, client_id, protocol):
    if not _profile_enabled(auth) or not _uuid4(client_id):
        return None
    store = _store(auth)
    hw_id = store.sign_in_aircraft(origin, client_id)
    if hw_id is None:
        return None
    with _scope(deps, hw_id, origin) as (scope, service, _, _):
        _, _, preference = _preferences(service, scope)
        if not preference or not preference["enabled"]:
            return None
        record = store.sign_in(scope, https_port=preference.get("https_port"))
        if record is None:
            return None
    binding, registration = record
    if binding["pairing_id"] != client_id:
        return None
    client = protocol.PairedClient(client_id, origin, binding["camera_origin"], registration["revision"],
                                   registration["client_secret"])
    return client, registration["jwk"]


def _session_is_current(auth, identity):
    now = time.time()
    if (not _profile_enabled(auth) or not _uuid4(identity.account_id) or identity.role not in VALID_ROLES
            or not identity.issued_at <= now < min(identity.expires_at, identity.issued_at + auth.settings.session_ttl_seconds)):
        return False
    try:
        user = auth.store.find_user(identity.username, require_storage=True)
    except (OSError, ValueError):
        return False
    return bool(user and not user.get("disabled") and not user.get("force_password_change")
                and user.get("account_id") == identity.account_id and user.get("session_version") == identity.session_version
                and user.get("role") == identity.role and identity.sid not in user.get("revoked_sessions", {}))


def _issuer(protocol, state, auth, registration, *, signing=False):
    client, public_key = registration
    key = None
    if signing:
        key = protocol.station_key(auth.settings.users_file.with_name("pixeagle-issuer.json"))
        if key.as_dict(private=False) != public_key:
            raise ValueError("The paired issuer key has changed")
    return protocol.StationIssuer(state, client, key, partial(_session_is_current, auth))


def _browser_response(reply, origin):
    status, body, headers = reply
    if status != 200 or not isinstance(body, str) or "Location" in headers:
        return _failure(400, "invalid_request")
    from authlib.oauth2.form_post.response_mode import FORM_TEMPLATE

    script = FORM_TEMPLATE.split("<script>", 1)[1].split("</script>", 1)[0].encode()
    digest = b64encode(hashlib.sha256(script).digest()).decode()
    policy = f"default-src 'none'; script-src 'sha256-{digest}'; form-action {origin}; frame-ancestors 'none'; base-uri 'none'"
    return HTMLResponse(body, headers={**_NO_STORE, "Referrer-Policy": "strict-origin", "Content-Security-Policy": policy})


def create_pixeagle_sign_in_router(deps):
    router = APIRouter(prefix=STATION_SIGN_IN, tags=["Camera"])

    @lru_cache(maxsize=1)
    def library():
        import pixeagle_sign_in as protocol

        return protocol, protocol.SignInState()

    @router.get("/authorize", response_class=HTMLResponse)
    async def authorize(request: Request):
        fields = _parameters(request.url.query) if len(request.url.query) <= 4096 else {}
        if (set(fields) != _AUTHORIZATION_FIELDS or fields["response_type"] != "code"
                or fields["response_mode"] != "form_post" or fields["scope"] != "openid"
                or fields["code_challenge_method"] != "S256"
                or any(not _OPAQUE.fullmatch(fields[name]) for name in ("state", "nonce", "code_challenge"))):
            return _failure(400, "invalid_request")
        try:
            auth, _, origin = _browser(request)
            context = await run_in_threadpool(auth.verify_session, request.cookies.get(SESSION_COOKIE_NAME), require_storage=True)
        except (HTTPException, OSError):
            context = None
        if not context or not context.get("account_id") or context["user"]["force_password_change"]:
            return HTMLResponse('<!doctype html><title>Station sign-in</title><p><a href="/">Sign in to MDS</a></p>',
                                status_code=401, headers={**_NO_STORE, "Referrer-Policy": "no-referrer",
                                                          "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"})
        try:
            protocol, state = library()
        except ImportError:
            return _failure(503, "temporarily_unavailable")
        try:
            registration = await run_in_threadpool(_registered_client, deps, auth, origin, fields["client_id"], protocol)
            if registration is None or not registration[0].check_redirect_uri(fields["redirect_uri"]):
                return _failure(400, "invalid_request")
            issuer = await run_in_threadpool(_issuer, protocol, state, auth, registration)
            identity = protocol.BrowserIdentity(**{name: context[name] for name in (
                "username", "account_id", "sid", "session_version", "role", "issued_at", "expires_at",
            )})
            oauth = protocol.SignInRequest("GET", origin + STATION_SIGN_IN + "/authorize", fields, {})
            reply = await run_in_threadpool(issuer.authorize, oauth, identity)
            return _browser_response(reply, issuer.client.camera_origin)
        except protocol.OAuth2Error:
            return _failure(400, "invalid_request")
        except (HTTPException, OSError, ValueError):
            return _failure(503, "temporarily_unavailable")

    async def client_call(request, action):
        fields = await _client_form(request)
        if not fields:
            return _failure(400, "invalid_request")
        try:
            protocol, state = library()
            from authlib.oauth2.rfc6749.util import extract_basic_authorization
        except ImportError:
            return _failure(503, "temporarily_unavailable")
        try:
            origin = _origin(request)
            auth = build_auth_service()
            client_id, secret = extract_basic_authorization(request.headers)
            registration = await run_in_threadpool(_registered_client, deps, auth, origin, client_id, protocol)
            if registration is None or not registration[0].check_client_secret(secret):
                return JSONResponse({"error": "invalid_client"}, status_code=401,
                                    headers={**_NO_STORE, "WWW-Authenticate": 'Basic realm="PixEagle"'})
            if action == "token":
                if (set(fields) - {"client_id"} != _TOKEN_FIELDS or fields.get("client_id", client_id) != client_id
                        or fields["grant_type"] != "authorization_code"
                        or not _OPAQUE.fullmatch(fields["code"]) or not _OPAQUE.fullmatch(fields["code_verifier"])):
                    return _failure(400, "invalid_request")
                issuer = await run_in_threadpool(_issuer, protocol, state, auth, registration, signing=True)
                oauth = protocol.SignInRequest("POST", origin + STATION_SIGN_IN + "/token", fields, request.headers)
                status, body, headers = await run_in_threadpool(issuer.redeem, oauth)
                return JSONResponse(body, status_code=status, headers={**headers, **_NO_STORE})
            if (set(fields) - {"token_type_hint"} != {"token"} or not _OPAQUE.fullmatch(fields["token"])
                    or fields.get("token_type_hint", "access_token") != "access_token"):
                return _failure(400, "invalid_request")
            issuer = await run_in_threadpool(_issuer, protocol, state, auth, registration)
            if action == "introspect":
                body = await run_in_threadpool(issuer.introspect, fields["token"])
                return JSONResponse(body, headers=_NO_STORE)
            await run_in_threadpool(issuer.revoke, fields["token"])
            return Response(status_code=200, headers=_NO_STORE)
        except protocol.OAuth2Error:
            return _failure(400, "invalid_grant")
        except (HTTPException, OSError, ValueError):
            return _failure(503, "temporarily_unavailable")

    @router.post("/token")
    async def token(request: Request):
        return await client_call(request, "token")

    @router.post("/introspect")
    async def introspect(request: Request):
        return await client_call(request, "introspect")

    @router.post("/revoke")
    async def revoke(request: Request):
        return await client_call(request, "revoke")

    return router
