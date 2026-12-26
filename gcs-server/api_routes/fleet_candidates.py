"""Fleet candidate enrollment and replacement routes."""

from __future__ import annotations

from receiver_publication_worker import notify_configuration_saved

import sqlite3
import time
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response, Path as PathParam, Query
from starlette.concurrency import run_in_threadpool
from src.settings.runtime import resolve_runtime_mode

from api_routes.enrollment_project import (
    add_enrollment_project_routes, project_actor, reviewed_project_scope, save_enrolled_definition,
)
from api_routes.enrollment_connections import add_enrollment_connection_routes
from fleet_candidates import (
    FleetCandidateConflictError,
    FleetCandidateNotFoundError,
    FleetCandidateValidationError,
)
from schemas import (
    FleetCandidateAcceptRequest,
    FleetCandidateDecisionReceipt,
    FleetCandidateActionRequest,
    FleetCandidateAnnounceRequest,
    FleetCandidateListResponse,
    FleetCandidatePostSyncPlan,
    FleetCandidateRecoverRequest,
    FleetCandidateMutationResponse,
    FleetCandidateRecord,
    FleetCandidateReplaceRequest,
    FleetCandidateState,
)
from src.gcs_api_routes import (
    GCS_FLEET_CANDIDATE_ACCEPT_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATE_DECISION_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE,
    GCS_FLEET_CANDIDATE_IGNORE_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATE_RECOVER_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATE_REJECT_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATE_REPLACE_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATE_ROUTE_TEMPLATE,
    GCS_FLEET_CANDIDATES_ROUTE,
)


def _observed_actor(request):
    context = getattr(request.state, "mds_auth_context", {}) or {}
    return context.get("username") or context.get("token_id") or (context.get("token") or {}).get("id")


def _translate_candidate_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FleetCandidateNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, FleetCandidateConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, FleetCandidateValidationError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


def _build_list_response(candidates: list[FleetCandidateRecord], *, runtime_mode_filter: str, decision_replay_supported: bool = False) -> FleetCandidateListResponse:
    state_counts: dict[str, int] = {}
    runtime_mode_counts: dict[str, int] = {}
    for candidate in candidates:
        state = candidate.registration_state.value
        state_counts[state] = state_counts.get(state, 0) + 1
        mode = candidate.runtime_mode or "unknown"
        runtime_mode_counts[mode] = runtime_mode_counts.get(mode, 0) + 1
    return FleetCandidateListResponse(
        candidates=candidates,
        total_candidates=len(candidates),
        state_counts=state_counts,
        runtime_mode_filter=runtime_mode_filter,
        runtime_mode_counts=runtime_mode_counts,
        timestamp=int(time.time() * 1000),
        decision_replay_supported=decision_replay_supported,
    )


def _resolve_candidate_runtime_filter(runtime_mode: str | None) -> tuple[str | None, str]:
    normalized = (runtime_mode or "current").strip().lower()
    if normalized == "current":
        current_mode = resolve_runtime_mode().mode
        return current_mode, current_mode
    if normalized in {"real", "sitl"}:
        return normalized, normalized
    if normalized == "all":
        return None, "all"
    raise HTTPException(status_code=422, detail="runtime_mode must be current, real, sitl, or all")


def _build_mutation_response(
    *, message: str, candidate: FleetCandidateRecord, warnings: list[str],
) -> FleetCandidateMutationResponse:
    return FleetCandidateMutationResponse(
        status="warning" if warnings else "success",
        message=message,
        candidate=candidate,
        warnings=warnings,
        post_sync=FleetCandidatePostSyncPlan(
            required=True,
            mode="verify_aircraft",
            target_hw_id=candidate.hw_id,
            target_pos_id=candidate.replacement_target_pos_id,
            summary="Fleet record saved on this station.",
            action_hint="Check the aircraft identity and reported setup when it connects.",
        ),
    )


def create_fleet_candidates_router(deps: Any) -> APIRouter:
    router = APIRouter()
    add_enrollment_project_routes(router, deps)
    add_enrollment_connection_routes(router, deps)

    async def finish_reviewed_link(candidate, review, actor, warnings):
        if review is None:
            return
        try:
            await run_in_threadpool(save_enrolled_definition, deps, candidate, review, actor)
        except (HTTPException, ValueError, RuntimeError, OSError, sqlite3.Error):
            warnings.append("Enrollment saved. Review the project definition in Enrollment to finish linking.")


    async def _reconcile_runtime_fleet(warnings: list[str]) -> None:
        notify_configuration_saved(deps)
        reconciler = getattr(deps, "reconcile_background_services", None)
        if not callable(reconciler):
            return
        try:
            await reconciler()
        except Exception as exc:
            deps.log_system_error(f"Runtime fleet reconciliation failed: {exc}", "fleet_enrollment")
            warnings.append(f"Runtime fleet reconciliation warning: {exc}")

    async def save_decision(candidate_id, payload, legacy_operation, review, actor):
        if payload.request_id is None:
            candidate, warnings = await run_in_threadpool(legacy_operation, candidate_id, payload, **({"actor": actor} if actor else {}))
        else:
            scope = reviewed_project_scope(deps, review)
            options = {**({"reviewed_project_scope": scope} if scope is not None else {}), **({"actor": actor} if actor else {})}
            candidate, warnings, replayed = await run_in_threadpool(deps.submit_fleet_decision, candidate_id, payload, **options)
            if replayed:
                notify_configuration_saved(deps)
                return candidate, warnings
        await finish_reviewed_link(candidate, review, actor, warnings)
        await _reconcile_runtime_fleet(warnings)
        return candidate, warnings

    @router.get(GCS_FLEET_CANDIDATES_ROUTE, response_model=FleetCandidateListResponse, tags=["Fleet Enrollment"])
    async def list_fleet_candidates(
        include_inactive: bool = Query(False, description="Include resolved candidates"),
        runtime_mode: str | None = Query(
            "current",
            description="Runtime domain to list: current, real, sitl, or all",
        ),
    ):
        try:
            runtime_filter, runtime_label = _resolve_candidate_runtime_filter(runtime_mode)
            candidates = deps.list_fleet_candidates(
                include_inactive=include_inactive,
                runtime_mode=runtime_filter,
            )
            station_store = deps.active_station_store()
            return _build_list_response(
                candidates, runtime_mode_filter=runtime_label,
                decision_replay_supported=station_store is not None,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _translate_candidate_error(exc) from exc

    @router.get(GCS_FLEET_CANDIDATES_ROUTE + "/history", tags=["Fleet Enrollment"])
    def enrollment_history(request: Request, response: Response,
                           limit: int = Query(50, ge=1, le=100), runtime_mode: str = "current"):
        from auth_runtime import require_admin_request
        require_admin_request(request, detail="Admin access is required to read enrollment history.")
        mode, _ = _resolve_candidate_runtime_filter(runtime_mode)
        response.headers["Cache-Control"] = "no-store"
        try:
            return deps.fleet_candidate_registry.enrollment_history(runtime_mode=mode, limit=limit)
        except (OSError, ValueError):
            raise HTTPException(503, "Enrollment history could not be read.") from None

    @router.get(GCS_FLEET_CANDIDATE_ROUTE_TEMPLATE, response_model=FleetCandidateRecord, tags=["Fleet Enrollment"])
    async def get_fleet_candidate(
        candidate_id: str = PathParam(..., description="Candidate identifier"),
    ):
        try:
            return deps.get_fleet_candidate(candidate_id)
        except Exception as exc:
            raise _translate_candidate_error(exc) from exc

    @router.get(GCS_FLEET_CANDIDATE_DECISION_ROUTE_TEMPLATE, response_model=FleetCandidateDecisionReceipt,
                tags=["Fleet Enrollment"])
    def read_decision(candidate_id: str, request_id: UUID, response: Response):
        headers = {"Cache-Control": "no-store"}
        try:
            result = deps.fleet_candidate_registry.get_decision_receipt(candidate_id, request_id)
        except Exception as exc:
            error = _translate_candidate_error(exc)
            error.headers = headers
            raise error from exc
        if result is None:
            raise HTTPException(404, detail={"code": "enrollment_decision_not_found"}, headers=headers)
        response.headers.update(headers)
        return result

    @router.post(GCS_FLEET_CANDIDATE_ANNOUNCE_ROUTE, response_model=FleetCandidateRecord, tags=["Fleet Enrollment"])
    async def announce_fleet_candidate(request: Request, payload: FleetCandidateAnnounceRequest):
        context = getattr(request.state, "mds_auth_context", {}) or {}
        try:
            if context.get("kind") == "bearer" and "drone" in context.get("scopes", ()):
                token_id = (context.get("token") or {}).get("id")
                if isinstance(token_id, str) and token_id:
                    return deps.announce_fleet_candidate(payload, machine_token_id=token_id)
            return deps.announce_fleet_candidate(payload)
        except Exception as exc:
            deps.log_system_error(f"Fleet candidate announce failed: {exc}", "fleet_enrollment")
            raise _translate_candidate_error(exc) from exc

    @router.post(GCS_FLEET_CANDIDATE_ACCEPT_ROUTE_TEMPLATE, response_model=FleetCandidateMutationResponse, tags=["Fleet Enrollment"])
    async def accept_fleet_candidate(
        request: Request,
        payload: FleetCandidateAcceptRequest,
        candidate_id: str = PathParam(..., description="Candidate identifier"),
    ):
        review = request.headers.get("x-project-review")
        actor = project_actor(request) if review is not None else _observed_actor(request)
        try:
            candidate, warnings = await save_decision(candidate_id, payload, deps.accept_fleet_candidate, review, actor)
            return _build_mutation_response(
                message=f"Candidate {candidate.candidate_id} accepted as a new fleet member",
                candidate=candidate,
                warnings=warnings,
            )
        except Exception as exc:
            deps.log_system_error(f"Fleet candidate accept failed: {exc}", "fleet_enrollment")
            raise _translate_candidate_error(exc) from exc

    @router.post(GCS_FLEET_CANDIDATE_REPLACE_ROUTE_TEMPLATE, response_model=FleetCandidateMutationResponse, tags=["Fleet Enrollment"])
    async def replace_fleet_candidate(
        request: Request,
        payload: FleetCandidateReplaceRequest,
        candidate_id: str = PathParam(..., description="Candidate identifier"),
    ):
        review = request.headers.get("x-project-review")
        actor = project_actor(request) if review is not None else _observed_actor(request)
        try:
            scope = reviewed_project_scope(deps, review)
            options = {**({"reviewed_project_scope": scope} if scope is not None else {}), **({"actor": actor} if actor else {})}
            candidate, warnings = await run_in_threadpool(deps.replace_fleet_candidate, candidate_id, payload, **options)
            await finish_reviewed_link(candidate, review, actor, warnings)
            await _reconcile_runtime_fleet(warnings)
            return _build_mutation_response(
                message=f"Candidate {candidate.candidate_id} replaced fleet member hw_id {payload.target_hw_id}",
                candidate=candidate,
                warnings=warnings,
            )
        except Exception as exc:
            deps.log_system_error(f"Fleet candidate replacement failed: {exc}", "fleet_enrollment")
            raise _translate_candidate_error(exc) from exc

    @router.post(GCS_FLEET_CANDIDATE_RECOVER_ROUTE_TEMPLATE, response_model=FleetCandidateMutationResponse, tags=["Fleet Enrollment"])
    async def recover_fleet_candidate(
        request: Request,
        payload: FleetCandidateRecoverRequest,
        candidate_id: str = PathParam(..., description="Candidate identifier"),
    ):
        review = request.headers.get("x-project-review")
        actor = project_actor(request) if review is not None else _observed_actor(request)
        try:
            candidate, warnings = await save_decision(candidate_id, payload, deps.recover_fleet_candidate, review, actor)
            return _build_mutation_response(
                message=f"Candidate {candidate.candidate_id} recovered existing fleet member hw_id {candidate.hw_id}",
                candidate=candidate,
                warnings=warnings,
            )
        except Exception as exc:
            deps.log_system_error(f"Fleet candidate recovery failed: {exc}", "fleet_enrollment")
            raise _translate_candidate_error(exc) from exc

    @router.post(GCS_FLEET_CANDIDATE_REJECT_ROUTE_TEMPLATE, response_model=FleetCandidateMutationResponse, tags=["Fleet Enrollment"])
    async def reject_fleet_candidate(
        request: Request,
        payload: FleetCandidateActionRequest | None = None,
        candidate_id: str = PathParam(..., description="Candidate identifier"),
    ):
        try:
            candidate = deps.set_fleet_candidate_state(
                candidate_id,
                FleetCandidateState.REJECTED,
                reason=(payload.reason if payload else None),
                **({"actor": _observed_actor(request)} if _observed_actor(request) else {}),
            )
            return FleetCandidateMutationResponse(
                status="success",
                message=f"Candidate {candidate.candidate_id} rejected",
                candidate=candidate,
                warnings=[],
                git_result=None,
            )
        except Exception as exc:
            raise _translate_candidate_error(exc) from exc

    @router.post(GCS_FLEET_CANDIDATE_IGNORE_ROUTE_TEMPLATE, response_model=FleetCandidateMutationResponse, tags=["Fleet Enrollment"])
    async def ignore_fleet_candidate(
        request: Request,
        payload: FleetCandidateActionRequest | None = None,
        candidate_id: str = PathParam(..., description="Candidate identifier"),
    ):
        try:
            candidate = deps.set_fleet_candidate_state(
                candidate_id,
                FleetCandidateState.IGNORED,
                reason=(payload.reason if payload else None),
                **({"actor": _observed_actor(request)} if _observed_actor(request) else {}),
            )
            return FleetCandidateMutationResponse(
                status="success",
                message=f"Candidate {candidate.candidate_id} ignored",
                candidate=candidate,
                warnings=[],
                git_result=None,
            )
        except Exception as exc:
            raise _translate_candidate_error(exc) from exc

    return router
