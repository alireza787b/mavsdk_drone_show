"""OpenID Connect for administratively paired PixEagle viewer clients."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import secrets
import stat
import threading
import time
from uuid import uuid4

from authlib.oauth2.form_post import FormPost
from authlib.oauth2.multiple_response_types import MultipleResponseTypes
from authlib.oauth2.rfc6749 import AuthorizationCodeGrant, AuthorizationServer, AuthorizationSessionMixin, ClientMixin, OAuth2Request
from authlib.oauth2.rfc6749.errors import InvalidRequestError, OAuth2Error
from authlib.oauth2.rfc6749.requests import BasicOAuth2Payload
from authlib.oauth2.rfc7636 import CodeChallenge
from authlib.oidc.backchannel import SessionIDClaimMixin
from authlib.oidc.core import UserInfo
from authlib.oidc.core.grants import OpenIDCode
from joserfc.jwk import RSAKey

from pixeagle_pairing import CAMERA_SIGN_IN
from src.project_data.active_station import decode_json
from src.security.auth import _atomic_write_json
from src.settings.env_files import locked_env_target


_CODE_SECONDS = 30
_NONCE_SECONDS = 120
_STATE_LIMIT = 1024


def station_key(path: Path):
    path = path.parent.resolve() / path.name
    with locked_env_target(path) as target:
        directory = target.parent.stat()
        if target != path or directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
            raise PermissionError("The station signing directory is not protected")
        try:
            descriptor = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            key = RSAKey.generate_key(2048, parameters={"kid": uuid4().hex, "alg": "RS256", "use": "sig"})
            _atomic_write_json(target, key.as_dict(private=True), durable=True)
            return key
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise PermissionError("The station signing key is not private")
            data = stream.read(16_385)
        if len(data) > 16_384:
            raise ValueError("The station signing key exceeds its limit")
        key = RSAKey.import_key(decode_json(data.decode("utf-8")))
        if not key.is_private:
            raise ValueError("The station signing key is incomplete")
        return key


def new_registration(path):
    return {"version": 1, "client_secret": secrets.token_urlsafe(32), "jwk": station_key(path).as_dict(private=False)}


@dataclass(frozen=True)
class BrowserIdentity(AuthorizationSessionMixin):
    username: str
    account_id: str
    sid: str
    session_version: int
    role: str
    issued_at: int
    expires_at: int

    def get_user(self):
        return self

    def get_sid(self):
        return self.sid

    def get_interaction_time(self, request, interaction):
        return self.issued_at if interaction == "login" else None

    def is_consent_needed(self, request):
        return False


@dataclass(frozen=True)
class PairedClient(ClientMixin):
    client_id: str
    issuer: str
    camera_origin: str
    pairing_revision: int
    secret: str = field(repr=False)

    def get_client_id(self):
        return self.client_id

    def get_default_redirect_uri(self):
        return self.camera_origin + CAMERA_SIGN_IN + "/callback"

    def check_redirect_uri(self, uri):
        return uri == self.get_default_redirect_uri()

    def get_allowed_scope(self, scope):
        return scope if scope == "openid" else ""

    def check_client_secret(self, secret):
        return isinstance(secret, str) and secret.isascii() and secrets.compare_digest(secret, self.secret)

    def check_endpoint_auth_method(self, method, endpoint):
        return method == "client_secret_basic" and endpoint == "token"

    def check_response_type(self, response_type):
        return response_type == "code"

    def check_grant_type(self, grant_type):
        return grant_type == "authorization_code"


class SignInRequest(OAuth2Request):
    def __init__(self, method, uri, data, headers):
        super().__init__(method, uri, headers=headers)
        self.payload = BasicOAuth2Payload(data)

    @property
    def form(self):
        return self.payload.data if self.method == "POST" else {}

    @property
    def args(self):
        return self.payload.data if self.method == "GET" else {}


class _AuthorizationCode:
    def __init__(self, request, created_at):
        data = request.payload.data
        self.client = request.client
        self.identity = request.user
        self.code_challenge = data["code_challenge"]
        self.code_challenge_method = data["code_challenge_method"]
        self.nonce = data["nonce"]
        self.expires_at = created_at + _CODE_SECONDS

    def get_redirect_uri(self):
        return self.client.get_default_redirect_uri()

    def get_scope(self):
        return "openid"

    def get_nonce(self):
        return self.nonce

    def get_auth_time(self):
        return self.identity.issued_at

    def get_sid(self):
        return self.identity.sid

    def get_acr(self):
        return None

    def get_amr(self):
        return None


class _CodeGrant(AuthorizationCodeGrant):
    TOKEN_ENDPOINT_AUTH_METHODS = ["client_secret_basic"]
    RESPONSE_MODE = "form_post"

    def save_authorization_code(self, code, request):
        now = self.server.state.monotonic()
        self.server.state.codes[code] = _AuthorizationCode(request, now)
        self.server.state.nonces[(request.client.client_id, request.payload.data["nonce"])] = now + _NONCE_SECONDS

    def query_authorization_code(self, code, client):
        record = self.server.state.codes.get(code)
        return record if record is not None and record.client == client else None

    def delete_authorization_code(self, authorization_code):
        self.server.state.codes.pop(self.request.payload.data["code"], None)

    def authenticate_user(self, authorization_code):
        identity = authorization_code.identity
        return identity if self.server.session_is_current(identity) else None


class _S256(CodeChallenge):
    SUPPORTED_CODE_CHALLENGE_METHOD = ["S256"]

    def is_code_challenge_required(self, request):
        return True


class _OpenIDCode(SessionIDClaimMixin, OpenIDCode):
    DEFAULT_EXPIRES_IN = _CODE_SECONDS

    def exists_nonce(self, nonce, request):
        return (request.client.client_id, nonce) in self.server.state.nonces

    def get_client_claims(self, client):
        return {"iss": client.issuer, "aud": client.client_id, "pairing_revision": client.pairing_revision}

    def get_client_algorithm(self, client):
        return "RS256"

    def generate_user_info(self, user, scope, claims=None):
        return UserInfo(sub=user.account_id, role="viewer")


class _FormPostOnly(MultipleResponseTypes):
    def get_server_metadata(self):
        return {"response_modes_supported": ["form_post"]}


@dataclass(frozen=True)
class _Delegation:
    client: PairedClient
    identity: BrowserIdentity


class SignInState:
    """Keep short browser transactions and opaque session links local to this station process."""

    def __init__(self, clock=time.time, monotonic=time.monotonic):
        self.clock = clock
        self.monotonic = monotonic
        self.lock = threading.RLock()
        self.codes = {}
        self.nonces = {}
        self.links = {}

    def purge(self):
        now = self.monotonic()
        self.codes = {key: value for key, value in self.codes.items() if value.expires_at > now}
        self.nonces = {key: value for key, value in self.nonces.items() if value > now}
        now = self.clock()
        self.links = {key: value for key, value in self.links.items() if value.identity.expires_at > now}


def _token_digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


class StationIssuer(AuthorizationServer):
    def __init__(self, state, client, key, session_is_current):
        super().__init__(scopes_supported=["openid"])
        self.state = state
        self.clock = state.clock
        self.client = client
        self.key = key
        self.session_is_current = session_is_current
        self.register_extension(_FormPostOnly([FormPost()]))
        self.register_grant(_CodeGrant, [_S256(), _OpenIDCode(require_nonce=True)])
        self.register_token_generator("authorization_code", self._generate_token)

    def query_client(self, client_id):
        return self.client if self.client.client_id == client_id else None

    def resolve_jwks(self):
        return self.key

    def create_oauth2_request(self, request):
        return request

    def handle_response(self, status_code, body, headers):
        return status_code, body, dict(headers)

    def send_signal(self, *args, **kwargs):
        pass

    def _generate_token(self, **kwargs):
        user = kwargs["user"]
        return {"access_token": secrets.token_urlsafe(32), "token_type": "Bearer", "scope": "openid",
                "expires_in": max(1, int(user.expires_at - self.clock()))}

    def save_token(self, token, request):
        self.state.links[_token_digest(token["access_token"])] = _Delegation(request.client, request.user)

    def authorize(self, request, identity):
        if request.payload.data.get("response_mode") != "form_post":
            raise InvalidRequestError("Form post is required")
        with self.state.lock:
            self.state.purge()
            if len(self.state.nonces) >= _STATE_LIMIT:
                raise InvalidRequestError("Too many sign-in requests")
            if not self.session_is_current(identity):
                raise InvalidRequestError("Sign in to the station again")
            grant = self.get_consent_grant(request, session=identity)
            return self.create_authorization_response(request, grant=grant, grant_user=identity)

    def redeem(self, request):
        with self.state.lock:
            self.state.purge()
            if len(self.state.links) >= _STATE_LIMIT:
                raise OAuth2Error(error="temporarily_unavailable")
            return self.create_token_response(request)

    def introspect(self, token):
        with self.state.lock:
            self.state.purge()
            digest = _token_digest(token)
            link = self.state.links.get(digest)
            if link is None or link.client != self.client:
                return {"active": False}
            if not self.session_is_current(link.identity):
                self.state.links.pop(digest, None)
                return {"active": False}
            return {"active": True, "sub": link.identity.account_id, "sid": link.identity.sid,
                    "aud": self.client.client_id, "iss": self.client.issuer, "exp": link.identity.expires_at,
                    "pairing_revision": self.client.pairing_revision}

    def revoke(self, token):
        with self.state.lock:
            digest = _token_digest(token)
            link = self.state.links.get(digest)
            if link is not None and link.client == self.client:
                self.state.links.pop(digest, None)
