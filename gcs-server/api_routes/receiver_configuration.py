"""Administrative receiver review and authenticated native configuration delivery."""
from __future__ import annotations

from contextlib import contextmanager
import sqlite3
from typing import Literal
from functools import partial

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from auth_runtime import require_admin_request
from fleet_candidates import FleetCandidateConflictError
from receiver_publication import (
    current_publication, enrolled_receiver, prepare_publication, read_publication,
)
from api_routes.project_request_body import read_project_body
from src.project_data.contracts import MAX_REVISION, RevisionConflict
from src.project_data.node_cache import FleetPlanProjection
from src.project_data.receiver_configuration import ReceiverTarget
from src.project_data.workspace import selection
from presence import build_presence_snapshot, resolve_presence_thresholds
from receiver_publication_worker import authorize_receiver


NATIVE_CONFIGURATION_ROUTE = "/api/v1/fleet/configuration"
REVIEW_ROUTE = "/api/v1/system/projects/current/configuration/receiver/{hw_id}"


class _ObjectResponse(StreamingResponse):
    """Keep the verified handle pinned and close it even on a disconnected client."""
    def __init__(self, stream, descriptor):
        self._stream = stream
        def chunks():
            remaining = descriptor.size_bytes
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise OSError('Mission object changed while streaming')
                remaining -= len(chunk)
                yield chunk
            if stream.read(1):
                raise OSError('Mission object grew while streaming')
        super().__init__(chunks(), media_type='application/octet-stream', headers={
            'Cache-Control': 'no-store', 'Content-Length': str(descriptor.size_bytes),
            'ETag': f'"sha256:{descriptor.sha256}"'})

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._stream.close()


class ConfigurationReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target: ReceiverTarget
    project_id: str = Field(min_length=1, max_length=80)
    resource_revision: int = Field(gt=0, le=MAX_REVISION)
    expected_generation: int | None = Field(ge=1, le=MAX_REVISION)
    mission_source_digest: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    effective_configuration_digest: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class ConfigurationReviewView(ConfigurationReview):
    operational_adoption: Literal[False] = False


class ConfigurationDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent_id: str
    projection: FleetPlanProjection
    operational_adoption: Literal[False] = False


class ConfigurationResyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    hw_ids: list[str] = Field(min_length=1, max_length=1000)


def _api_auth(request):
    return bool(getattr(getattr(request.state, "mds_auth_settings", None), "api_auth_enabled", False))


@contextmanager
def _storage_errors():
    try:
        yield
    except HTTPException as exc:
        exc.headers = {**(exc.headers or {}), "Cache-Control": "no-store"}
        raise
    except (RevisionConflict, FleetCandidateConflictError) as exc:
        raise HTTPException(409, str(exc), headers={"Cache-Control": "no-store"}) from None
    except LookupError:
        raise HTTPException(404, "No reviewed configuration is available for this receiver.",
                            headers={"Cache-Control": "no-store"}) from None
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        raise HTTPException(503, "Aircraft configuration storage is unavailable.",
                            headers={"Cache-Control": "no-store"}) from None


def _review(deps, hw_id, *, authenticated=False, save=None, actor=None):
    def receiver():
        return enrolled_receiver(deps, hw_id, authenticated=authenticated)

    with receiver() as inputs:
        service = inputs[0]
        with service.catalog._transaction(write=False):
            basis = read_publication(*inputs)
    if save is None:
        return ConfigurationReviewView(
            target=basis.target, project_id=basis.project_id, resource_revision=basis.resource_revision,
            expected_generation=basis.expected_generation, mission_source_digest=basis.mission_source_digest,
            effective_configuration_digest=basis.effective_digest)
    # Existing clients may omit the new pin only when the effective data equals their saved plan.
    expected_pin = save.effective_configuration_digest
    if expected_pin is None and basis.effective_equals_project:
        expected_pin = basis.effective_digest
    if (
        save.target, save.project_id, save.resource_revision, save.mission_source_digest, expected_pin
    ) != (
        basis.target, basis.project_id, basis.resource_revision, basis.mission_source_digest, basis.effective_digest
    ):
        raise RevisionConflict("Aircraft enrollment or station configuration changed. Reload the current review.")
    result = prepare_publication(receiver, service, basis, actor=actor, expected_generation=save.expected_generation)
    return {**result, "operational_adoption": False}


def _fetch(deps, request, hw_id, node_uuid, runtime_mode, *, publish_missing):
    if runtime_mode != deps.project_mode:
        raise HTTPException(403, "This receiver belongs to a different runtime mode.")
    authenticated = _api_auth(request)

    def authorize(candidate):
        if candidate.node_uuid != node_uuid:
            raise HTTPException(403, "Receiver identity does not match enrollment.")
        if authenticated:
            context = getattr(request.state, "mds_auth_context", {}) or {}
            if (context.get("kind") != "bearer" or "drone" not in context.get("scopes", ())
                    or (context.get("token") or {}).get("id") != candidate.machine_token_id):
                raise HTTPException(403, "Use the API credential reviewed for this receiver.")

    return current_publication(deps, hw_id, authenticated=authenticated, authorize=authorize,
                               publish_missing=publish_missing)


def _resync(deps, hw_ids, *, authenticated):
    service = deps.get_project_service(create=False)
    if service is None:
        raise HTTPException(409, "Select and review the current station project first.")
    with service.catalog._transaction(write=False):
        generation, project_id = selection(service.catalog)
    if not project_id:
        raise HTTPException(409, "Select and review the current station project first.")
    heartbeats = getattr(deps, "get_all_heartbeats", lambda: {})()
    thresholds = resolve_presence_thresholds(getattr(deps, "Params", None))
    results = []
    for hw_id in hw_ids:
        try:
            current_publication(deps, hw_id, authenticated=authenticated,
                authorize=partial(authorize_receiver, authenticated=authenticated),
                expected_scope=(project_id, generation))
        except (RevisionConflict, FleetCandidateConflictError, LookupError):
            results.append({"hw_id": hw_id, "state": "review", "stage": "review",
                            "detail": "Review the current project and enrolled receiver before resync."})
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            results.append({"hw_id": hw_id, "state": "unknown", "stage": "unknown",
                            "detail": "Station assignment could not be checked. Refresh status."})
        else:
            presence = build_presence_snapshot(hw_id=hw_id, heartbeat=heartbeats.get(hw_id, {}),
                configured=True, thresholds=thresholds)
            recent = presence.get("heartbeat_recent") is True
            results.append({"hw_id": hw_id, "state": "pending", "stage": "checking" if recent else "waiting",
                            "detail": "Waiting for aircraft confirmation." if recent else "Waiting for aircraft."})
    worker = getattr(deps, "configuration_publication", None)
    if worker is not None:
        worker.notify()
    return {"results": results, "operational_adoption": False}


def create_receiver_configuration_router(deps):
    router = APIRouter(tags=["Companion configuration"])
    schema = ConfigurationReview.model_json_schema()
    schema["properties"]["target"] = schema.pop("$defs")["ReceiverTarget"]

    @router.get(REVIEW_ROUTE, response_model=ConfigurationReviewView)
    def review_configuration(hw_id: int, request: Request, response: Response):
        require_admin_request(request, detail="Admin role required for configuration delivery review.")
        response.headers["Cache-Control"] = "no-store"
        with _storage_errors():
            return _review(deps, hw_id, authenticated=_api_auth(request))

    @router.post("/api/v1/fleet/configuration/resync")
    async def resync_configuration(request: Request, response: Response):
        require_admin_request(request, detail="Admin role required for configuration resync.")
        payload = await read_project_body(request, ConfigurationResyncRequest,
            lambda _exc: HTTPException(422, "Provide one or more aircraft hardware IDs."))
        if any(not value.isascii() or not value.isdecimal() or len(value) > 10 or int(value) <= 0
               for value in payload.hw_ids):
            raise HTTPException(422, "Aircraft hardware IDs must be positive integers.")
        ids = list(dict.fromkeys(str(int(value)) for value in payload.hw_ids))
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(_resync, deps, ids, authenticated=_api_auth(request))

    @router.put(REVIEW_ROUTE, response_model=ConfigurationDelivery, openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": schema}}}})
    async def prepare_configuration(hw_id: int, request: Request, response: Response):
        context = require_admin_request(request, detail="Admin role required for configuration delivery review.")
        payload = await read_project_body(request, ConfigurationReview,
            lambda _exc: HTTPException(422, "Invalid receiver configuration review."))
        response.headers["Cache-Control"] = "no-store"
        with _storage_errors():
            return await run_in_threadpool(_review, deps, hw_id, authenticated=_api_auth(request),
                save=payload, actor=context.get("username") or "admin")

    @router.get(NATIVE_CONFIGURATION_ROUTE, response_model=ConfigurationDelivery)
    def fetch_configuration(request: Request, response: Response,
            hw_id: int = Query(gt=0), node_uuid: str = Query(min_length=1, max_length=80),
            runtime_mode: Literal["real", "sitl"] = Query()):
        response.headers["Cache-Control"] = "no-store"
        with _storage_errors():
            result = _fetch(deps, request, hw_id, node_uuid, runtime_mode, publish_missing=True)
        tag = f'"configuration:{result["intent_id"]}"'
        response.headers["ETag"] = tag
        if request.headers.get("If-None-Match") == tag:
            return Response(status_code=304, headers={"ETag": tag, "Cache-Control": "no-store"})
        return result

    @router.get(NATIVE_CONFIGURATION_ROUTE + '/object', response_class=StreamingResponse)
    def fetch_object(request: Request, hw_id: int = Query(gt=0),
            node_uuid: str = Query(min_length=1, max_length=80),
            runtime_mode: Literal['real', 'sitl'] = Query(),
            intent_id: str = Query(pattern=r'^[0-9a-f-]{36}$'),
            sha256: str = Query(pattern=r'^[0-9a-f]{64}$')):
        with _storage_errors():
            result = _fetch(deps, request, hw_id, node_uuid, runtime_mode, publish_missing=False)
            if result['intent_id'] != intent_id:
                raise RevisionConflict('Receiver assignment changed. Fetch its current configuration.')
            projection = FleetPlanProjection.model_validate(result['projection'])
            descriptor = next((asset for asset in projection.mission_assets.assets.values()
                               if asset.sha256 == sha256), None) if projection.mission_assets else None
            if descriptor is None:
                raise LookupError('Object is not in this receiver assignment')
            stream = deps.get_project_service(create=False).assets.open(sha256, expected_size=descriptor.size_bytes)
            try:
                return _ObjectResponse(stream, descriptor)
            except BaseException:
                stream.close()
                raise

    return router
