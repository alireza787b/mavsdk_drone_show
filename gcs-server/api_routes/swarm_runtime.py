"""Normal and advanced UI use the same saved-cluster and runtime contract."""
import time
from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from api_errors import build_error_payload
from schemas import ErrorResponse
from src.smart_swarm_contract import SwarmStartRequest, SwarmRuntimeReport, SwarmRecoveryRequest
from src.gcs_api_routes import GCS_COMMAND_REPORT_CAPABILITY_HEADER
from command_tracker import CommandCallbackAuthenticationError
from smart_swarm_service import build_preview, start_cluster, resolve_start_scope
from swarm_height_advisory import apply_formation_evidence
from swarm_recovery_service import apply_session_recovery
from sequential_return_service import SequentialReturnRequest
from swarm_return_service import ReturnConflict, SwarmReturnPreview, SwarmReturnRequest
from swarm_start_readiness import read_start_admissions, read_reference_admissions
from swarm_node_evidence import reconcile_retained_rejoin


class ReturnRecovery(BaseModel):
    code: str
    message: str
    hw_ids: list[str]
    actions: list[str]


class ReturnReviewError(ErrorResponse):
    recovery: ReturnRecovery


async def _review_result(request, operation):
    try:
        return await operation
    except ReturnConflict as exc:
        problem = exc.problem
        actions = ["start"] if problem.code == "swarm_inactive" else ["retry"]
        recovery = ReturnRecovery(code=problem.code, message=problem.message,
                                  hw_ids=problem.hw_ids, actions=[*actions, "rtl", "land", "holdAll"])
        payload = build_error_payload(request, status_code=409, detail=exc.detail)
        return JSONResponse({**payload, "recovery": recovery.model_dump()}, status_code=409)


def create_swarm_runtime_router(deps):
    router = APIRouter(tags=["Smart Swarm"])

    @router.get("/api/v1/swarm/runtime/preview")
    async def preview(cluster_id: str | None = None, check_start: bool = False,
                      target_hw_ids: list[str] | None = Query(default=None)):
        try:
            result = build_preview(deps)
            result['observed_at_ms'] = int(time.time() * 1000)
            if hasattr(deps, 'get_command_tracker'):
                result['runtime_nodes'] = await deps.get_command_tracker().swarm_node_evidence(
                    [m['hw_id'] for c in result['clusters'] for m in c['members']], result['revision'])
                with deps.telemetry_lock:
                    native = {hw: dict(row) for hw, row in deps.telemetry_data_all_drones.items()}
                reconcile_retained_rejoin(result['runtime_nodes'], native, result['revision'])
                for cluster in result['clusters']:
                    apply_formation_evidence(cluster['altitude_warning'], result['runtime_nodes'])
            if check_start:
                cluster = next((c for c in result['clusters'] if c['cluster_id'] == cluster_id), None)
                if cluster is None:
                    raise HTTPException(409, 'Select a saved formation')
                ids = {m['hw_id'] for m in cluster['members']}
                references = []
                if target_hw_ids is not None:
                    selected, references, _ = resolve_start_scope(cluster, SwarmStartRequest(
                        cluster_id=cluster_id, revision=result['revision'], target_hw_ids=target_hw_ids,
                        idempotency_key='read-only-preview'))
                    ids = set(selected)
                    result['reference_hw_ids'] = references
                    result['reference_admissions'] = await read_reference_admissions(deps, references) if references else {}
                drones = [d for d in deps.load_config() if str(d['hw_id']) in ids]
                result['start_admissions'] = await read_start_admissions(deps, drones, scoped=bool(references))
            return result
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/api/v1/swarm/runtime/start", status_code=202)
    async def start(request: SwarmStartRequest):
        return await start_cluster(deps, request)

    conflicts = {409: {"model": ReturnReviewError}}

    @router.post("/api/v1/swarm/runtime/swarm-return/preview", responses=conflicts)
    async def preview_swarm_return(request: SwarmReturnPreview, http: Request):
        return await _review_result(http, deps.swarm_return_service.preview(
            request.target_drone_ids, layout=request.layout, landing_timing=request.landing_timing,
        ))

    @router.post("/api/v1/swarm/runtime/swarm-return", status_code=202, responses=conflicts)
    async def start_swarm_return(request: SwarmReturnRequest, http: Request):
        return await _review_result(http, deps.swarm_return_service.start(request))

    @router.get("/api/v1/swarm/runtime/swarm-return")
    async def latest_swarm_return(idempotency_key: str | None = Query(default=None, min_length=1, max_length=200)):
        service = deps.swarm_return_service
        return await service.observe(service.lookup(idempotency_key) if idempotency_key else service.latest())

    @router.get("/api/v1/swarm/runtime/swarm-return/{return_id}")
    async def swarm_return_status(return_id: str):
        service = deps.swarm_return_service
        return await service.observe(service.get(return_id))

    @router.post("/api/v1/swarm/runtime/swarm-return/{return_id}/land-now", status_code=202)
    async def land_now(return_id: str):
        return await deps.swarm_return_service.land_now(return_id)

    @router.post("/api/v1/swarm/runtime/swarm-return/{return_id}/cancel")
    async def cancel_swarm_return(return_id: str):
        return await deps.swarm_return_service.cancel(return_id)

    @router.get("/api/v1/swarm/runtime/sequential-return")
    async def latest_return(idempotency_key: str | None = Query(default=None, min_length=1, max_length=200)):
        service = deps.sequential_return_service
        job = service.lookup(idempotency_key) if idempotency_key is not None else service.latest()
        return await service.observe(job)

    @router.post("/api/v1/swarm/runtime/sequential-return", status_code=202)
    async def sequential_return(request: SequentialReturnRequest):
        return await deps.sequential_return_service.start(request)

    @router.get("/api/v1/swarm/runtime/sequential-return/{return_id}")
    async def return_status(return_id: str):
        service = deps.sequential_return_service
        return await service.observe(service.get(return_id))

    @router.post("/api/v1/swarm/runtime/sequential-return/{return_id}/cancel")
    async def cancel_return(return_id: str):
        return await deps.sequential_return_service.cancel(return_id)

    @router.post("/api/v1/command-reports/swarm-runtime")
    async def report(payload: SwarmRuntimeReport, capability: str | None = Header(
        None, alias=GCS_COMMAND_REPORT_CAPABILITY_HEADER,
    )):
        try:
            tracker = deps.get_command_tracker()
            references = await tracker.pending_swarm_references(payload, capability)
            until = 0
            if references:
                decisions = await read_reference_admissions(deps, references)
                remaining = min((decisions.get(hw, {}).get('valid_for_ms', 0)
                    if decisions.get(hw, {}).get('status') == 'ready' else 0) for hw in references)
                until = time.monotonic() + max(0, remaining) / 1000
            result = await tracker.record_swarm_runtime(payload, capability, reference_valid_until=until)
            service = getattr(deps, 'swarm_return_service', None)
            if service and result.get("engage") and not result.get("abort"):
                result.update(service.recovery_hint(payload))
            return result
        except CommandCallbackAuthenticationError as exc:
            raise HTTPException(403, str(exc)) from exc

    @router.post("/api/v1/command-reports/swarm-recovery")
    async def recover(payload: SwarmRecoveryRequest, capability: str | None = Header(
        None, alias=GCS_COMMAND_REPORT_CAPABILITY_HEADER,
    )):
        return await apply_session_recovery(deps, payload, capability)

    return router
