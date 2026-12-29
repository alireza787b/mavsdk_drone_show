"""FastAPI runtime integration for optional MDS auth."""

from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from pixeagle_pairing import SIGN_IN_CLIENT_ENDPOINTS, STATION_SIGN_IN
from src.security.auth import AUTH_DOCS_URL, SESSION_COOKIE_NAME, build_auth_service
from src.gcs_api_routes import GCS_SOFTWARE_APPROVAL_ROUTE

from agent_runtime.mcp_metadata import MCP_ENDPOINT_PATH, mcp_bearer_challenge
from simurgh_internal_auth import INTERNAL_TOOL_CALL_HEADER, INTERNAL_TOOL_CALL_VALUE, INTERNAL_TOOL_CLIENT_HOST


logger = logging.getLogger(__name__)
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_PATHS = {
    "/ping",
    "/health",
    "/api/v1/system/health",
    "/api/v1/auth/status",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
}
DOC_PATHS = {"/docs", "/redoc", "/openapi.json"}
MACHINE_ENDPOINTS = {
    ("GET", GCS_SOFTWARE_APPROVAL_ROUTE),
    ("GET", "/api/v1/fleet/configuration"),
    ("GET", "/api/v1/fleet/configuration/object"),
    ("GET", "/api/v1/fleet/camera/receiver"),
    ("POST", "/api/v1/fleet/camera/receiver"),
    ("GET", "/api/v1/config/swarm"),
    ("GET", "/api/v1/swarm/observation"),
    ("POST", "/api/v1/command-reports/swarm-runtime"),
    ("POST", "/api/v1/command-reports/swarm-recovery"),
    ("GET", "/api/v1/origin/bootstrap"),
    ("POST", "/api/v1/fleet/heartbeats"),
    ("POST", "/api/v1/fleet/node-boot-status"),
    ("POST", "/api/v1/command-reports/execution-start"),
    ("POST", "/api/v1/command-reports/execution-result"),
    ("POST", "/api/v1/command-reports/takeoff-stage"),
    ("POST", "/api/v1/fleet/candidates/announce"),
}
ADMIN_PREFIXES = (
    "/api/v1/auth/users",
    "/api/v1/auth/tokens",
    "/api/v1/system/gcs-config",
    "/api/v1/system/env",
    "/api/v1/system/runtime-update",
    "/api/v1/system/sitl",
    "/api/v1/simurgh/runtime-settings",
    "/api/v1/simurgh/provider-credentials",
)
AGENT_EXACT_ROUTES = {
    ("POST", MCP_ENDPOINT_PATH),
    ("GET", "/api/v1/simurgh/status"),
    ("GET", "/api/v1/simurgh/policy"),
    ("GET", "/api/v1/simurgh/tools"),
    ("GET", "/api/v1/simurgh/tool-candidates"),
    ("GET", "/api/v1/simurgh/context"),
    ("POST", "/api/v1/simurgh/sessions"),
    ("GET", "/api/v1/simurgh/sessions"),
    ("GET", "/api/v1/simurgh/audit"),
    ("POST", "/api/v1/simurgh/assistant/turns"),
    ("POST", "/api/v1/simurgh/assistant/turns/stream"),
    ("GET", "/api/v1/simurgh/assistant/turns"),
}
AGENT_GET_PREFIXES = (
    "/api/v1/simurgh/tools/",
    "/api/v1/simurgh/context/",
)
SELF_SERVICE_MUTATION_PATHS = {
    "/api/v1/auth/me/password",
}


def _auth_error(
    status_code: int,
    error: str,
    message: str,
    recovery_hint: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    payload: dict[str, Any] = {
        "error": error,
        "message": message,
        "docs_url": AUTH_DOCS_URL,
    }
    if recovery_hint:
        payload["recovery_hint"] = recovery_hint
    return JSONResponse(status_code=status_code, content=payload, headers=headers)


def _extract_bearer_token(value: str | None) -> str | None:
    if not value:
        return None
    prefix = "Bearer "
    if not value.startswith(prefix):
        return None
    token = value[len(prefix):].strip()
    return token or None


def _is_public_path(path: str) -> bool:
    if path in PUBLIC_PATHS:
        return True
    if path == "/.well-known/oauth-protected-resource" or path.startswith("/.well-known/oauth-protected-resource/"):
        return True
    if path.startswith("/api/v1/auth/") and path in {"/api/v1/auth/login", "/api/v1/auth/status"}:
        return True
    return False


def _is_admin_path(path: str) -> bool:
    return any(path == prefix or path.startswith(f"{prefix}/") for prefix in ADMIN_PREFIXES)


def _is_machine_endpoint(method: str, path: str) -> bool:
    normalized_method = method.upper()
    if (normalized_method, path) in MACHINE_ENDPOINTS:
        return True
    return (
        normalized_method == "POST"
        and path.startswith("/api/sar/mission/")
        and path.endswith("/progress")
    )


def _agent_role_allows_request(method: str, path: str) -> bool:
    """Allow only reviewed Simurgh read/chat routes for agent bearer tokens.

    This is intentionally an allowlist instead of a `/simurgh/*` prefix rule:
    new administrative or action routes must not inherit agent scope merely
    because they are added under the Simurgh namespace.
    """

    normalized_method = method.upper()
    if (normalized_method, path) in AGENT_EXACT_ROUTES:
        return True
    return normalized_method == "GET" and any(path.startswith(prefix) for prefix in AGENT_GET_PREFIXES)


def _is_internal_tool_call(request: Request) -> bool:
    return bool(
        request.client
        and request.client.host == INTERNAL_TOOL_CLIENT_HOST
        and request.headers.get(INTERNAL_TOOL_CALL_HEADER) == INTERNAL_TOOL_CALL_VALUE
    )


def _role_allows_request(role: str, method: str, path: str) -> tuple[bool, str | None]:
    normalized_role = (role or "viewer").lower()
    if normalized_role == "admin":
        return True, None
    if _is_admin_path(path):
        return False, "Admin role required for security/runtime administration."
    if normalized_role == "agent":
        if _agent_role_allows_request(method, path):
            return True, None
        return False, "Agent bearer tokens are restricted to reviewed Simurgh read/chat and MCP endpoints."
    if path in SELF_SERVICE_MUTATION_PATHS:
        return True, None
    if normalized_role == "viewer" and method.upper() not in SAFE_METHODS:
        return False, "Viewer role is read-only."
    return True, None


def require_admin_request(
    request: Request, *, detail: str = "Admin role required for destructive log operations."
) -> dict[str, Any]:
    """Enforce an admin role at a destructive route boundary."""

    context = getattr(request.state, "mds_auth_context", None)
    if not isinstance(context, dict):
        context = {}
    if str(context.get("role") or "viewer").strip().lower() != "admin":
        raise HTTPException(
            status_code=403,
            detail=detail,
        )
    return dict(context)


def _camera_navigation_error(hw_id: str, status: int) -> HTMLResponse:
    # A new browser tab cannot use the original player's inline error handling.
    if status in {401, 403}:
        message = 'Sign in to the secure station, then open PixEagle again.'
        link, label = '/', 'Sign in to MDS'
    elif status == 409:
        message = 'Check camera access in Fleet Ops. An administrator can reconnect PixEagle.'
        link, label = f'/fleet-ops?camera={hw_id}', 'Open Fleet Ops'
    else:
        message = 'Check that PixEagle is running and reachable from the station.'
        link, label = f'/api/v1/fleet/camera/{hw_id}/open', 'Try again'
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>Open PixEagle</title><main>'
        f'<h1>Cannot open PixEagle for H{hw_id}</h1><p>{message}</p><p><a href="{link}">{label}</a></p>'
        '<p>You can close this tab to return to MDS.</p></main></html>',
        status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                     "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"},
    )


class MDSAuthMiddleware(BaseHTTPMiddleware):
    """Protect dashboard/API routes when optional auth is enabled."""

    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        response = await self._authorize(request, call_next)
        if (response.status_code in {401, 403, 409, 503} and request.method == "GET"
                and "text/html" in request.headers.get("accept", "")):
            camera = re.fullmatch(r"/api/v1/fleet/camera/([1-9][0-9]*)/open", request.url.path)
            if camera:
                return _camera_navigation_error(camera[1], response.status_code)
        return response

    async def _authorize(self, request: Request, call_next):
        service = build_auth_service()
        settings = service.settings
        path = request.url.path
        method = request.method.upper()

        request.state.mds_auth_context = {"kind": "disabled", "role": "admin", "username": "auth-disabled"}
        request.state.mds_auth_settings = settings

        if method == "POST" and path in SIGN_IN_CLIENT_ENDPOINTS:
            return await call_next(request)

        if _is_internal_tool_call(request):
            request.state.mds_auth_context = {
                "kind": "internal",
                "role": "admin",
                "username": "simurgh-tool-executor",
            }
            return await call_next(request)

        if not settings.any_auth_enabled:
            return await call_next(request)

        bearer_token = _extract_bearer_token(request.headers.get("Authorization"))
        auth_context = service.authenticate_bearer(
            bearer_token,
            source_ip=request.client.host if request.client else None,
        )

        if auth_context is None:
            auth_context = service.verify_session(request.cookies.get(SESSION_COOKIE_NAME))

        if auth_context is not None:
            request.state.mds_auth_context = auth_context

        if _is_public_path(path) or (method == "GET" and path == STATION_SIGN_IN + "/authorize"):
            return await call_next(request)

        if _is_machine_endpoint(method, path) and not settings.api_auth_enabled:
            return await call_next(request)

        if path in DOC_PATHS and not settings.dashboard_auth_enabled and not settings.api_auth_enabled:
            return await call_next(request)

        if auth_context is None:
            recovery = None
            if service.setup_required():
                recovery = "Auth is enabled but no admin user exists. SSH to the GCS and run sudo tools/mds_auth_admin.py add-user admin."
            headers = None
            if path == MCP_ENDPOINT_PATH:
                headers = {
                    "WWW-Authenticate": mcp_bearer_challenge(
                        str(request.base_url).rstrip("/"),
                        error="invalid_token",
                        error_description="MCP requires a bearer token with agent scope.",
                    )
                }
            return _auth_error(
                401,
                "authentication_required",
                "Login session or bearer token required.",
                recovery_hint=recovery,
                headers=headers,
            )

        allowed, reason = _role_allows_request(str(auth_context.get("role", "viewer")), method, path)
        if not allowed:
            return _auth_error(403, "permission_denied", reason or "Role is not allowed for this action.")

        if method not in SAFE_METHODS and auth_context.get("kind") == "session":
            csrf_header = request.headers.get("X-MDS-CSRF-Token")
            if not service.verify_csrf(auth_context, csrf_header):
                return _auth_error(403, "csrf_required", "A valid X-MDS-CSRF-Token header is required.")

        return await call_next(request)


_WEBSOCKET_READ_ROUTES = {
    "/ws/telemetry": "/api/v1/fleet/telemetry",
    "/ws/heartbeats": "/api/v1/fleet/heartbeats",
    "/ws/git-status": "/api/v1/git/status",
    "/ws/swarm-config": "/api/v1/config/swarm",
}


def browser_auth_origin_allowed(connection: Request | WebSocket) -> bool:
    """Validate browser origins against the target host and explicit CORS policy.

    Native clients omit Origin. Browser origins must be the same host (including
    the documented dashboard/API ports), or explicitly allowed by the existing
    deployment CORS override. No additional security-mode switch is introduced.
    """
    origin = connection.headers.get("origin")
    if origin is None:
        return True
    try:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return False
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            return False
        target = connection.url
        expected_scheme = "https" if target.scheme in {"wss", "https"} else "http"
        loopbacks = {"localhost", "127.0.0.1", "::1"}
        same_host = parsed.hostname == target.hostname or (
            parsed.hostname in loopbacks and target.hostname in loopbacks
        )
        origin_port = parsed.port or (443 if parsed.scheme == "https" else 80)
        target_port = target.port or (443 if expected_scheme == "https" else 80)
        if same_host and parsed.scheme == expected_scheme and origin_port in {target_port, 3030, 5030}:
            return True
        configured = os.environ.get("MDS_CORS_ALLOW_ORIGIN_REGEX")
        return bool(configured and re.fullmatch(configured, origin))
    except (AttributeError, ValueError, re.error):
        return False


async def _deny_websocket(websocket: WebSocket, reason: str) -> None:
    if websocket.query_params.get("protocol_version") == "1":
        await websocket.close(code=1008, reason=reason)
    else:
        await websocket.close(code=1008)


async def authorize_websocket(
    websocket: WebSocket, *, machine_endpoint: bool = False, record_usage: bool = True,
) -> dict[str, Any] | None:
    """Authorize a WebSocket connection when optional auth is enabled."""
    service = build_auth_service()
    settings = service.settings
    if not settings.any_auth_enabled:
        return {"kind": "disabled", "role": "admin", "username": "auth-disabled"}
    if machine_endpoint and not settings.api_auth_enabled:
        # Match the existing read-only machine HTTP resource: dashboard login
        # alone must not silently disable node configuration delivery. Full
        # API auth still requires a valid bearer/session below.
        return {"kind": "machine", "role": "viewer", "username": "node-config-watch"}

    if not browser_auth_origin_allowed(websocket):
        await _deny_websocket(websocket, "origin_not_allowed")
        return None

    bearer_token = _extract_bearer_token(websocket.headers.get("Authorization"))
    if bearer_token is None:
        # Legacy clients retain their compatibility path. New protocol clients
        # use the normal session cookie or Authorization header, never URL secrets.
        if websocket.query_params.get("protocol_version") != "1":
            bearer_token = websocket.query_params.get("access_token")

    auth_context = service.authenticate_bearer(
        bearer_token,
        source_ip=websocket.client.host if websocket.client else None,
        record_usage=record_usage,
    )
    if auth_context is None:
        auth_context = service.verify_session(websocket.cookies.get(SESSION_COOKIE_NAME))

    if auth_context is None:
        await _deny_websocket(websocket, "authentication_required")
        return None

    path = getattr(getattr(websocket, "url", None), "path", "")
    route = _WEBSOCKET_READ_ROUTES.get(path, path)
    allowed, _ = _role_allows_request(str(auth_context.get("role", "viewer")), "GET", route)
    if not allowed:
        await _deny_websocket(websocket, "permission_denied")
        return None

    return auth_context


async def revalidate_websocket(websocket: WebSocket, context: Any) -> bool:
    """Re-read expiry/revocation/current roles without writing token usage data."""
    machine_endpoint = isinstance(context, dict) and context.get("kind") == "machine"
    try:
        current = await authorize_websocket(websocket, machine_endpoint=machine_endpoint, record_usage=False)
        if current is None:
            return False
        if isinstance(context, dict) and context.get("kind") in {"bearer", "session"}:
            kind = context["kind"]
            previous_id = (context.get("token") or {}).get("id") if kind == "bearer" else context.get("sid")
            current_id = (current.get("token") or {}).get("id") if kind == "bearer" else current.get("sid")
            if current.get("kind") != kind or current.get("username") != context.get("username") or current_id != previous_id:
                # A revoked bearer must not silently switch this established
                # connection to an accompanying browser cookie (or vice versa).
                await _deny_websocket(websocket, "authentication_required")
                return False
        return True
    except (OSError, ValueError):
        logger.warning("WebSocket authentication state could not be revalidated", exc_info=True)
        await websocket.close(code=1011, reason="authentication_unavailable")
        return False
