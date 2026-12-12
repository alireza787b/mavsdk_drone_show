"""Administrative receiver review and read-only native configuration delivery."""
from __future__ import annotations

from contextlib import contextmanager
import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from auth_runtime import require_admin_request
from fleet_candidates import FleetCandidateConflictError
from api_routes.project_request_body import read_project_body
from src.project_data.contracts import MAX_REVISION, RevisionConflict
from src.project_data.deployments import DeploymentStore
from src.project_data.node_cache import FleetPlanProjection
from src.project_data.receiver_configuration import ReceiverConfigurationStore, ReceiverTarget
from src.project_data.station_mission_assets import installed_show_selection_digest
from src.project_data.workspace import selection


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


class ConfigurationReviewView(ConfigurationReview):
    operational_adoption: Literal[False] = False


class ConfigurationDelivery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent_id: str
    projection: FleetPlanProjection
    operational_adoption: Literal[False] = False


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


def _service(deps):
    if getattr(deps, "active_station_store", lambda: None)() is None:
        raise RuntimeError("Configuration delivery requires the managed station snapshot")
    service = deps.get_project_service(create=False)
    if service is None:
        raise LookupError("No station project")
    return service


def _target(candidate, configured, workspace_generation):
    return ReceiverTarget(candidate_id=candidate.candidate_id, node_uuid=candidate.node_uuid,
        hw_id=int(candidate.hw_id), runtime_mode=candidate.runtime_mode,
        token_id=candidate.machine_token_id, endpoint=configured["ip"],
        workspace_generation=workspace_generation)


def _review(deps, hw_id, *, authenticated=False, save=None, actor=None):
    service = _service(deps)
    with deps.fleet_candidate_registry.enrolled_receiver(
        str(hw_id), runtime_mode=deps.project_mode, load_config=deps.load_config,
        require_unique_machine_principal=authenticated,
    ) as (candidate, configured):
        with service.catalog._transaction(write=False):
            generation, project_id = selection(service.catalog)
            if not project_id:
                raise LookupError("No station project")
            record = service.get_resource(project_id, "fleet-plan")
            if record is None:
                raise LookupError("No saved fleet")
            target = _target(candidate, configured, generation)
            head = DeploymentStore(service).current_configuration_in_transaction()
            baseline = {"target": target.model_dump(), "project_id": project_id,
                        "resource_revision": record["revision"],
                        "expected_generation": head["generation"] if head else None,
                        "mission_source_digest": installed_show_selection_digest(service)}
        if save is not None:
            if (save.target != target or save.project_id != project_id
                    or save.resource_revision != record["revision"]):
                raise RevisionConflict("Aircraft enrollment or project changed. Reload the current configuration.")
            result = ReceiverConfigurationStore(service).prepare(
                target=target, project_id=project_id, resource_revision=save.resource_revision,
                expected_generation=save.expected_generation, actor=actor,
                mission_source_digest=save.mission_source_digest)
            return {**result, "operational_adoption": False}
        return {**baseline, "operational_adoption": False}


def _fetch(deps, request, hw_id, node_uuid, runtime_mode):
    if runtime_mode != deps.project_mode:
        raise HTTPException(403, "This receiver belongs to a different runtime mode.")
    service = _service(deps)
    authenticated = _api_auth(request)
    with deps.fleet_candidate_registry.enrolled_receiver(
        str(hw_id), runtime_mode=runtime_mode, load_config=deps.load_config,
        require_unique_machine_principal=authenticated,
    ) as (candidate, configured):
        if candidate.node_uuid != node_uuid:
            raise HTTPException(403, "Receiver identity does not match enrollment.")
        if authenticated:
            context = getattr(request.state, "mds_auth_context", {}) or {}
            if (context.get("kind") != "bearer" or "drone" not in context.get("scopes", ())
                    or (context.get("token") or {}).get("id") != candidate.machine_token_id):
                raise HTTPException(403, "Use the API credential reviewed for this receiver.")
        # Snapshot workspace and target under the catalog owner; current() fences
        # a concurrent workspace change again before reading its retained intent.
        with service.catalog._transaction(write=False):
            generation, project_id = selection(service.catalog)
            if not project_id:
                raise LookupError("No station project")
            target = _target(candidate, configured, generation)
        result = ReceiverConfigurationStore(service).current(target)
        if result is None:
            raise LookupError("Awaiting a reviewed receiver assignment")
        return result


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
            result = _fetch(deps, request, hw_id, node_uuid, runtime_mode)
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
            result = _fetch(deps, request, hw_id, node_uuid, runtime_mode)
            if result['intent_id'] != intent_id:
                raise RevisionConflict('Receiver assignment changed. Fetch its current configuration.')
            projection = FleetPlanProjection.model_validate(result['projection'])
            descriptor = next((asset for asset in projection.mission_assets.assets.values()
                               if asset.sha256 == sha256), None) if projection.mission_assets else None
            if descriptor is None:
                raise LookupError('Object is not in this receiver assignment')
            stream = _service(deps).assets.open(sha256, expected_size=descriptor.size_bytes)
            try:
                return _ObjectResponse(stream, descriptor)
            except BaseException:
                stream.close()
                raise

    return router
