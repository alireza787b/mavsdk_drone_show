"""Pair a camera to the selected project after interactive and receiver checks."""

from __future__ import annotations

from contextlib import contextmanager
from importlib import import_module
import os
import sqlite3
import ssl
import time
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, UUID4
from starlette.concurrency import run_in_threadpool

from api_routes.project_request_body import parse_project_json
from auth_runtime import _extract_bearer_token
from fleet_candidates import FleetCandidateConflictError
from pixeagle_pairing import CAMERA_SIGN_IN, CameraReviewChanged, CameraScope, CameraStationStore, https_origin
from pixeagle_transport import (
    CameraEndpoint, PixEagleUnavailable, camera_supports_sign_in, read_camera_context, verify_camera_endpoint,
)
from presence import resolve_presence_thresholds
from receiver_publication import enrolled_receiver
from src.project_data.contracts import RevisionConflict
from src.project_data.deployments import DeploymentStore
from src.project_data.resources import PIXEAGLE_PREFERENCES_DOMAIN
from src.project_data.workspace import selection
from src.security.auth import SESSION_COOKIE_NAME, build_auth_service


CAMERA_RECEIVER_ROUTE = "/api/v1/fleet/camera/receiver"
_AIRCRAFT_ROUTE = "/api/v1/fleet/camera/{hw_id}"
_NO_STORE = {"Cache-Control": "no-store"}


class CameraAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["connect", "reconnect", "disconnect", "retire"]
    expected_revision: int | None = Field(default=None, ge=1)
    review: str = Field(pattern=r"^[a-f0-9]{64}$")
    https_port: int | None = Field(default=None, ge=1, le=65535)


class CameraReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    work_id: UUID4
    result: dict


def _origin(request):
    value = f"{request.url.scheme}://{request.url.netloc}"
    try:
        https_origin(value)
    except ValueError:
        raise HTTPException(403, "Use the station's verified HTTPS address.", headers=_NO_STORE) from None
    return value


def _browser(request, *, write=False):
    auth = build_auth_service()
    context = getattr(request.state, "mds_auth_context", {}) or {}
    origin = _origin(request)
    if (not auth.settings.dashboard_auth_enabled or not auth.settings.secure_cookies
            or not auth.settings.csrf_enabled or context.get("kind") != "session"
            or not context.get("account_id") or (context.get("user") or {}).get("force_password_change")):
        raise HTTPException(403, "Sign in to the secure station dashboard to use cameras.", headers=_NO_STORE)
    if write and (context.get("role") != "admin" or request.headers.get("origin") != origin
                  or not auth.verify_csrf(context, request.headers.get("X-MDS-CSRF-Token"), required=True)):
        raise HTTPException(403, "Camera setup requires a station administrator.", headers=_NO_STORE)
    return auth, context, origin


def _machine(request, auth):
    bearer = _extract_bearer_token(request.headers.get("Authorization"))
    if not bearer:
        raise HTTPException(401, "A receiver credential is required.", headers=_NO_STORE)
    context = auth.authenticate_bearer(bearer, record_usage=False)
    if not context or "drone" not in context["scopes"]:
        raise HTTPException(403, "A receiver credential is required.", headers=_NO_STORE)
    return context["token"]["id"]


def _store(auth):
    return CameraStationStore(auth.settings.users_file.with_name("pixeagle-pairings.json"))


def known_camera_aircraft(runtime_mode):
    if runtime_mode not in {"real", "sitl"}:
        return frozenset()
    try:
        return _store(build_auth_service()).known_aircraft(runtime_mode)
    except (OSError, ValueError, RuntimeError):
        return frozenset()


def camera_preview_aircraft(deps):
    mode = getattr(deps, "project_mode", None)
    if mode not in {"real", "sitl"}:
        return frozenset()
    auth = build_auth_service()
    if not auth.settings.dashboard_auth_enabled or not auth.settings.secure_cookies:
        return frozenset()
    store = _store(auth)
    if not store.path.is_file():
        return frozenset()
    try:
        service = deps.get_project_service(create=False)
        if service is None:
            return frozenset()
        with service.catalog._transaction(write=False):
            generation, project = selection(service.catalog)
            record = service.get_resource(project, PIXEAGLE_PREFERENCES_DOMAIN) if project else None
        if record:
            enabled = {str(item["hw_id"]) for item in record["payload"]["data"] if item["enabled"]}
            return enabled & store.preview_aircraft(mode, project, generation)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        pass
    return frozenset()


@contextmanager
def _scope(deps, hw_id, origin, *, node_uuid=None, runtime_mode=None, token_id=None):
    """Snapshot the already accepted enrollment, selected project and approved addresses."""
    try:
        with enrolled_receiver(deps, hw_id, authenticated=True) as (service, _, candidate, row, _):
            if token_id is not None and (candidate.node_uuid, candidate.runtime_mode, candidate.machine_token_id) != (
                    str(node_uuid), runtime_mode, token_id):
                raise HTTPException(403, "The receiver does not match the reviewed aircraft.", headers=_NO_STORE)
            with service.catalog._transaction(write=False):
                generation, project_id = selection(service.catalog)
                plan = service.get_resource(project_id, "fleet-plan") if project_id else None
                deployment = DeploymentStore(service).current_configuration_in_transaction()
                if (plan is None or deployment is None or deployment["project_id"] != project_id
                        or not any(item["hw_id"] == hw_id for item in plan["payload"]["data"]["fleet"])):
                    raise HTTPException(409, "Link this aircraft to the current station project first.", headers=_NO_STORE)
            scope = CameraScope(deployment["deployment_id"], origin, project_id, generation, candidate.node_uuid,
                                candidate.runtime_mode, hw_id, candidate.machine_token_id)
            yield scope, service, candidate, row
    except (FleetCandidateConflictError, CameraReviewChanged, RevisionConflict, LookupError):
        raise HTTPException(409, "Review the aircraft enrollment and current project.", headers=_NO_STORE) from None
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        raise HTTPException(503, "Camera setup data could not be read.", headers=_NO_STORE) from None


def _preferences(service, scope):
    record = service.get_resource(scope.project_id, PIXEAGLE_PREFERENCES_DOMAIN)
    rows = record["payload"]["data"] if record else []
    current = next((item for item in rows if item["hw_id"] == scope.hw_id), None)
    return record["revision"] if record else None, rows, current


def _save_preference(service, scope, data, actor):
    revision, rows, current = _preferences(service, scope)
    desired = {"hw_id": scope.hw_id, "enabled": True} if data.action not in {"disconnect", "retire"} else None
    if desired and data.https_port is not None:
        desired["https_port"] = data.https_port
    if current == desired:
        return
    if revision != data.expected_revision:
        raise RevisionConflict("Camera preferences changed")
    rows = [item for item in rows if item["hw_id"] != scope.hw_id]
    if desired:
        rows.append(desired)
    service.save_resource(scope.project_id, PIXEAGLE_PREFERENCES_DOMAIN, rows, actor=actor,
                          expected_revision=revision, expected_workspace_generation=scope.workspace_generation)


def _available(deps, hw_id):
    heartbeat = deps.get_all_heartbeats().get(str(hw_id), {})
    age = time.time() - heartbeat.get("received_at_gcs_ms", 0) / 1000
    return (0 <= age <= resolve_presence_thresholds(deps.Params).live_sec
            and (heartbeat.get("network_info") or {}).get("camera_pairing_available") is True)


def camera_heartbeat(deps, heartbeat, request, network_info):
    """An authenticated hint can reveal setup, but supplies no binding or credential."""
    if not isinstance(network_info, dict) or not any(field in network_info for field in (
            "camera_pairing_available", "camera_preview_ready", "camera_pairing_known")):
        return network_info, None
    network_info = dict(network_info)
    network_info.pop("camera_preview_ready", None)
    network_info.pop("camera_pairing_known", None)
    enabled = network_info.pop("camera_pairing_available", None)
    if enabled is not True:
        return network_info, None
    try:
        origin = _origin(request)
        auth = build_auth_service()
        token = _machine(request, auth)
        report = network_info.get("enrollment_endpoints") or {}
        if not isinstance(report, dict):
            return network_info, None
        identity = report.get("node_uuid")
        with _scope(deps, int(heartbeat.hw_id), origin, node_uuid=identity, runtime_mode=heartbeat.runtime_mode,
                    token_id=token) as (scope, service, _, _):
            _, _, preference = _preferences(service, scope)
            work = _store(auth).maintain(scope, enabled=bool(preference and preference["enabled"]))
        return {**network_info, "camera_pairing_available": True}, bool(work) or None
    except (HTTPException, OSError, RuntimeError, ValueError, TypeError):
        return network_info, None


async def _receipt_body(request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Camera receipt is too large.", headers=_NO_STORE)
        body.extend(chunk)
    return parse_project_json(body, CameraReceipt, lambda _: HTTPException(
        422, "Invalid camera operation receipt.", headers=_NO_STORE,
    ))


def _target(deps, hw_id, scope, configured, camera_origin):
    endpoint = https_origin(camera_origin)
    addresses = (configured["ip"],)
    policy_source = getattr(deps, "station_endpoint_policies", None)
    if policy_source is not None:
        policy = policy_source.get(str(hw_id), configured["ip"])
        if policy is not None and policy.node_uuid == scope.node_uuid:
            addresses += (policy.backup_ip,)
    return CameraEndpoint(endpoint.hostname, endpoint.port or 443, addresses)


def active_camera(deps, auth, hw_id, origin):
    with _scope(deps, hw_id, origin) as (scope, service, _, configured):
        _, _, preference = _preferences(service, scope)
        if not preference or not preference["enabled"]:
            raise HTTPException(409, "Camera access requires review.", headers=_NO_STORE)
        grant = _store(auth).preview(scope, https_port=preference.get("https_port"))
        if grant is None:
            raise HTTPException(409, "Camera access requires review.", headers=_NO_STORE)
        return scope, grant, _target(deps, hw_id, scope, configured, grant.origin)


def _sign_in_registration(auth):
    try:
        from pixeagle_sign_in import new_registration
    except ImportError:
        return None
    try:
        return new_registration(auth.settings.users_file.with_name("pixeagle-issuer.json"))
    except (OSError, ValueError):
        return None


def _dashboard_has_sign_in(deps, auth, scope):
    with _scope(deps, scope.hw_id, scope.station_origin) as (current, service, _, _):
        if current != scope:
            return False
        _, _, preference = _preferences(service, scope)
        if (not preference or not preference["enabled"]
                or not _store(auth).sign_in(scope, https_port=preference.get("https_port"))):
            return False
    try:
        import_module("pixeagle_sign_in")
    except ImportError:
        return False
    return True


def _apply_receipt(deps, store, hw_id, origin, node_uuid, runtime_mode, token_id, data, *, preflight=None, sign_in=None):
    with _scope(deps, hw_id, origin, node_uuid=node_uuid, runtime_mode=runtime_mode, token_id=token_id) as (
            scope, service, _, configured):
        _, _, preference = _preferences(service, scope)
        work = store.work(scope)
        if not work or work["work_id"] != str(data.work_id):
            return None
        operation = work["request"]["operation"]
        if operation != "revoke" and not (preference and preference["enabled"]):
            return None
        if operation == "describe" and data.result != {"error": "camera_unavailable"}:
            target = _target(deps, hw_id, scope, configured, data.result.get("camera_origin"))
            if preflight is None:
                return ("describe", scope, target, None, None)
            if preflight != (scope, target):
                raise CameraReviewChanged("The camera endpoint changed during verification")
        proof = store.accept(scope, str(data.work_id), data.result, sign_in=sign_in)
        if proof is None:
            return None
        if not preference or not preference["enabled"]:
            return None
        binding = proof["binding"]
        target = _target(deps, hw_id, scope, configured, binding["camera_origin"])
        return "proof", scope, target, binding["instance_id"], proof["bearer"]


def _verify_receipt(deps, store, scope, work_id, endpoint):
    with _scope(deps, scope.hw_id, scope.station_origin, node_uuid=scope.node_uuid,
                runtime_mode=scope.runtime_mode, token_id=scope.machine_token_id) as (current, service, _, configured):
        if current == scope:
            _, _, preference = _preferences(service, current)
            approved = _target(deps, scope.hw_id, scope, configured, "https://" + endpoint.authority)
            if preference and preference["enabled"] and approved == endpoint:
                store.verified(current, str(work_id))


def create_pixeagle_router(deps):
    router = APIRouter(tags=["Camera"])

    @router.get(CAMERA_RECEIVER_ROUTE)
    def receiver_get(hw_id: int, node_uuid: UUID4, runtime_mode: Literal["real", "sitl"], request: Request):
        auth, origin = build_auth_service(), _origin(request)
        token = _machine(request, auth)
        with _scope(deps, hw_id, origin, node_uuid=node_uuid, runtime_mode=runtime_mode, token_id=token) as (
                scope, service, _, _):
            work = _store(auth).work(scope)
            if work and work["request"]["operation"] != "revoke":
                _, _, preference = _preferences(service, scope)
                if not preference or not preference["enabled"]:
                    work = None
        if work is None:
            return Response(status_code=204, headers=_NO_STORE)
        return JSONResponse(work, headers=_NO_STORE)

    @router.post(CAMERA_RECEIVER_ROUTE, status_code=204)
    async def receiver_post(hw_id: int, node_uuid: UUID4, runtime_mode: Literal["real", "sitl"], request: Request):
        auth, origin = build_auth_service(), _origin(request)
        token = _machine(request, auth)
        data = await _receipt_body(request)
        store = _store(auth)
        proof = await run_in_threadpool(_apply_receipt, deps, store, hw_id, origin, node_uuid, runtime_mode, token, data)
        if proof is not None:
            kind, scope, endpoint, instance, bearer = proof
            ca = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
            supports_sign_in = False
            try:
                tls = ssl.create_default_context(cafile=ca) if ca else None
                if kind == "describe":
                    supports_sign_in = await verify_camera_endpoint(endpoint, ssl_context=tls)
                else:
                    await read_camera_context(endpoint, instance_id=UUID(instance), bearer=bearer, ssl_context=tls)
            except (OSError, PixEagleUnavailable):
                pass  # The same operation remains available for a bounded retry on the next check-in.
            else:
                if kind == "describe":
                    sign_in = None
                    if supports_sign_in and endpoint.host != https_origin(origin).hostname:
                        sign_in = await run_in_threadpool(_sign_in_registration, auth)
                    await run_in_threadpool(_apply_receipt, deps, store, hw_id, origin, node_uuid,
                                            runtime_mode, token, data, preflight=(scope, endpoint), sign_in=sign_in)
                else:
                    await run_in_threadpool(_verify_receipt, deps, store, scope, data.work_id, endpoint)
        return Response(status_code=204, headers=_NO_STORE)

    @router.get(_AIRCRAFT_ROUTE)
    def camera_status(hw_id: int, request: Request, response: Response):
        auth, context, origin = _browser(request)
        response.headers.update(_NO_STORE)
        with _scope(deps, hw_id, origin) as (scope, service, _, _):
            revision, _, preference = _preferences(service, scope)
            status = _store(auth).inspect(scope)
            if context["role"] != "admin":
                for field in ("camera_origin", "comparison", "review"):
                    status.pop(field, None)
            return {**status, "available": _available(deps, hw_id),
                    "preference_revision": revision, "preference": preference}

    @router.get(_AIRCRAFT_ROUTE + "/open", response_class=RedirectResponse, status_code=303)
    async def open_camera_dashboard(hw_id: int, request: Request):
        auth, context, origin = _browser(request)
        reviewed = await run_in_threadpool(active_camera, deps, auth, hw_id, origin)
        scope, grant, endpoint = reviewed
        if endpoint.host == https_origin(origin).hostname:
            raise HTTPException(409, "PixEagle needs its own HTTPS hostname.", headers=_NO_STORE)
        ca = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
        try:
            tls = ssl.create_default_context(cafile=ca) if ca else None
            await read_camera_context(endpoint, instance_id=grant.instance_id, bearer=grant.secret, ssl_context=tls)
            sign_in = (await run_in_threadpool(_dashboard_has_sign_in, deps, auth, scope)
                       and await camera_supports_sign_in(endpoint, ssl_context=tls))
        except (OSError, PixEagleUnavailable):
            raise HTTPException(503, "The verified PixEagle dashboard is unavailable.", headers=_NO_STORE) from None
        current = await run_in_threadpool(active_camera, deps, auth, hw_id, origin)
        browser = await run_in_threadpool(auth.verify_session, request.cookies.get(SESSION_COOKIE_NAME), require_storage=True)
        if (reviewed != current or not browser or browser.get("account_id") != context["account_id"]
                or browser.get("sid") != context["sid"] or browser["user"]["force_password_change"]):
            raise HTTPException(409, "Sign in again or review camera access.", headers=_NO_STORE)
        return RedirectResponse(grant.origin + (CAMERA_SIGN_IN if sign_in else "/pixeagle/"), status_code=303,
                                headers={**_NO_STORE, "Referrer-Policy": "no-referrer"})

    @router.post(_AIRCRAFT_ROUTE)
    def camera_action(hw_id: int, data: CameraAction, request: Request, response: Response):
        auth, context, origin = _browser(request, write=True)
        response.headers.update(_NO_STORE)
        with _scope(deps, hw_id, origin) as (scope, service, _, _):
            store = _store(auth)
            _, _, current_preference = _preferences(service, scope)
            status = store.inspect(scope)
            if status["review"] != data.review:
                raise CameraReviewChanged("The camera approval changed")
            current_state = status["state"]
            if data.action == "retire":
                if current_state != "disconnect":
                    raise CameraReviewChanged("Review the pending camera disconnection first")
            elif data.action == "disconnect":
                store.disconnect(scope, review=data.review)
            elif not _available(deps, hw_id):
                raise HTTPException(409, "The camera companion is unavailable.", headers=_NO_STORE)
            elif (current_state in {"describe", "stage", "approve", "verify", "confirm", "readback", "connected", "renew",
                                    "reapprove"}
                    and (current_preference or {}).get("https_port") != data.https_port):
                raise HTTPException(409, "Disconnect the camera before changing its HTTPS port.", headers=_NO_STORE)
            _save_preference(service, scope, data, context["username"])
            if data.action == "retire":
                store.retire(scope, review=data.review, actor=context["username"])
            elif data.action == "connect" or (data.action == "reconnect" and current_state == "reapprove"):
                store.begin(scope, https_port=data.https_port, review=data.review)
            elif data.action == "reconnect":
                store.rotate(scope, review=data.review)
            revision, _, preference = _preferences(service, scope)
            return {**store.inspect(scope), "available": _available(deps, hw_id),
                    "preference_revision": revision, "preference": preference}

    return router
