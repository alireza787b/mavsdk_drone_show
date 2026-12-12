"""Swarm Trajectory routes extracted from the GCS FastAPI monolith."""

import asyncio
import sqlite3
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Body, File, HTTPException, Path as PathParam, Query, Request, UploadFile
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from receiver_publication_worker import ReceiverPublicationWorker, notify_configuration_saved
from api_errors import DEFAULT_ERROR_RESPONSES, build_error_payload
from api_routes.project_request_body import read_project_body
from api_routes.project_trajectory_source import add_trajectory_source_routes
from auth_runtime import require_admin_request
from schemas import (
    TrajectoryFormationRequest,
    TrajectoryFormationResponse,
    SwarmTrajectoryWorkspaceResponse,
    SwarmTrajectoryClearAllResponse,
    SwarmTrajectoryClearDroneResponse,
    SwarmTrajectoryClearLeaderResponse,
    SwarmTrajectoryClearProcessedResponse,
    SwarmTrajectoryCommitRequest,
    SwarmTrajectoryElevationBatchRequest,
    SwarmTrajectoryElevationBatchResponse,
    SwarmTrajectoryLeaderListResponse,
    SwarmTrajectoryPolicyResponse,
    SwarmTrajectoryPreviewResponse,
    SwarmTrajectoryProcessingJobResponse,
    SwarmTrajectoryProcessRequest,
    SwarmTrajectoryProcessResponse,
    SwarmTrajectoryRecommendationResponse,
    SwarmTrajectoryRemoveLeaderResponse,
    SwarmTrajectoryStatusResponse,
    SwarmTrajectoryUploadResponse,
    SwarmTrajectoryValidationResponse,
)
from src.project_data.assets import AssetError, AssetTooLargeError
from src.project_data.contracts import MAX_REVISION, RevisionConflict, resource_identifier
from src.project_data.swarm_trajectory_resources import (
    RouteNameConflict,
    list_current_swarm_trajectories,
    read_current_swarm_trajectory_workspace,
    save_reviewed_trajectory,
)


ProjectRouteId = Annotated[str, Field(max_length=36), AfterValidator(resource_identifier)]


class ProjectSwarmTrajectoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1, max_length=80)
    resource_id: ProjectRouteId = "default"
    workspace_generation: int = Field(ge=1, le=MAX_REVISION)
    expected_revision: int = Field(ge=0, le=MAX_REVISION)
    trajectory: dict


def _project_actor(request: Request) -> str:
    auth = require_admin_request(request, detail="Admin role required to access saved project routes.")
    for key in ("username", "token_id"):
        value = auth.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise HTTPException(403, "Admin role required to access saved project routes.")


def _swarm_error_response(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=build_error_payload(
            request,
            status_code=exc.status_code,
            detail=exc.message,
        ),
    )


def _swarm_problem_response(request: Request, *, status_code: int, detail: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=build_error_payload(
            request,
            status_code=status_code,
            detail=detail,
        ),
    )


def _log_swarm_internal_error(deps: Any, message: str, exc: Exception) -> None:
    deps.log_system_error(f"{message}: {exc}", "swarm")


def _build_swarm_trajectory_policy_payload(params: Any) -> dict[str, Any]:
    return {
        "success": True,
        "policy": {
            "altitude": {
                "default_msl": float(getattr(params, "TRAJECTORY_PLANNER_DEFAULT_MSL", 100.0)),
                "default_target_agl": float(getattr(params, "TRAJECTORY_PLANNER_DEFAULT_TARGET_AGL", 100.0)),
                "min_msl": float(getattr(params, "TRAJECTORY_PLANNER_MIN_MSL", 1.0)),
                "max_msl": float(getattr(params, "TRAJECTORY_PLANNER_MAX_MSL", 10000.0)),
            },
            "speed": {
                "default_preferred": float(getattr(params, "TRAJECTORY_PLANNER_DEFAULT_PREFERRED_SPEED", 8.0)),
                "min_preferred": float(getattr(params, "TRAJECTORY_PLANNER_MIN_PREFERRED_SPEED", 0.5)),
                "optimal_max": float(getattr(params, "TRAJECTORY_PLANNER_OPTIMAL_MAX_SPEED", 12.0)),
                "absolute_max": float(getattr(params, "swarm_trajectory_max_speed", 20.0)),
            },
            "timing": {
                "default_route_entry_delay_s": float(getattr(params, "TRAJECTORY_PLANNER_ROUTE_ENTRY_DELAY_S", 10.0)),
                "default_fallback_leg_duration_s": float(
                    getattr(params, "TRAJECTORY_PLANNER_FALLBACK_LEG_DURATION_S", 10.0)
                ),
                "derived_time_step_s": float(getattr(params, "TRAJECTORY_PLANNER_DERIVED_TIME_STEP_S", 0.1)),
            },
            "terrain": {
                "min_safe_clearance_m": float(getattr(params, "TRAJECTORY_PLANNER_MIN_SAFE_CLEARANCE_M", 50.0)),
                "default_safe_clearance_m": float(
                    getattr(params, "TRAJECTORY_PLANNER_DEFAULT_SAFE_CLEARANCE_M", 100.0)
                ),
            },
        },
    }


def create_swarm_trajectory_router(deps: Any) -> APIRouter:
    router = APIRouter(responses=DEFAULT_ERROR_RESPONSES)

    def station_options():
        if getattr(deps, 'active_station_store', lambda: None)() is None:
            return {}
        service = deps.get_project_service(create=False)
        if service is None:
            raise HTTPException(503, 'Managed trajectory station storage is unavailable')
        return {'station_service': service}

    async def require_idle_trajectory():
        try:
            active = await deps.get_command_tracker().get_active_commands()
        except Exception as exc:
            raise HTTPException(503, 'Mission state unavailable; package edits were not applied') from exc
        if any(int(command.get('mission_type', -1)) == 4 for command in active):
            raise HTTPException(409, 'Trajectory mission is active. Hold or return before changing its package.')

    def project_payload(project_id, generation, resource_id, record):
        return {
            "source": "project",
            "project_id": project_id,
            "workspace_generation": generation,
            "resource_id": resource_id,
            "trajectory_revision": record["revision"] if record else None,
            "trajectory": record["payload"]["data"] if record else None,
            "operational_adoption": False,
        }

    @router.get("/api/v1/swarm-trajectories/project/routes", tags=["Swarm Trajectories"])
    async def list_project_trajectories(request: Request, response: Response):
        """List the current project's saved route names, revisions and waypoint counts."""
        _project_actor(request)
        response.headers["Cache-Control"] = "no-store"
        try:
            service = await asyncio.to_thread(deps.get_project_service, create=False)
            return await asyncio.to_thread(list_current_swarm_trajectories, service)
        except (OSError, RuntimeError, sqlite3.Error, ValueError, LookupError):
            raise HTTPException(503, "Project routes could not be read.") from None

    @router.get("/api/v1/swarm-trajectories/project", tags=["Swarm Trajectories"])
    async def get_project_trajectory(request: Request, response: Response, resource_id: ProjectRouteId = "default"):
        """Read the current project's authored route without reading station files."""
        _project_actor(request)
        response.headers["Cache-Control"] = "no-store"
        try:
            service = await asyncio.to_thread(deps.get_project_service, create=False)
            project_id, generation, record = await asyncio.to_thread(
                read_current_swarm_trajectory_workspace, service, resource_id=resource_id,
            )
            return project_payload(project_id, generation, resource_id, record)
        except (OSError, RuntimeError, sqlite3.Error, ValueError, LookupError):
            raise HTTPException(503, "Project route could not be read.") from None

    async def save_reviewed_project_route(actor, payload, source_upload=None):
        try:
            service = await asyncio.to_thread(deps.get_project_service, create=False)
            if service is None:
                raise HTTPException(404, "Create or restore a project before saving a route.")
            current_id, generation, record = await asyncio.to_thread(
                read_current_swarm_trajectory_workspace, service, resource_id=payload.resource_id,
            )
        except (OSError, RuntimeError, sqlite3.Error, ValueError, LookupError):
            raise HTTPException(503, "Project route could not be read.") from None
        current_revision = record["revision"] if record else 0
        if (current_id != payload.project_id or generation != payload.workspace_generation
                or current_revision != payload.expected_revision):
            raise HTTPException(409, "The project or route changed. Review it again before saving.")
        try:
            previous = record["payload"]["data"] if record else None
            saved = await run_in_threadpool(
                save_reviewed_trajectory, service, payload.project_id, payload.trajectory, previous,
                resource_id=payload.resource_id, revision=payload.expected_revision,
                generation=payload.workspace_generation, actor=actor, source_upload=source_upload,
            )
        except AssetTooLargeError:
            raise HTTPException(413, "The original file exceeds the project source size limit.") from None
        except AssetError:
            raise HTTPException(503, "Project route files could not be verified.") from None
        except RouteNameConflict as exc:
            raise HTTPException(409, str(exc)) from None
        except RevisionConflict:
            raise HTTPException(409, "The project or route changed. Review it again before saving.") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except (OSError, RuntimeError, sqlite3.Error, LookupError):
            raise HTTPException(503, "Project route could not be saved.") from None
        return project_payload(payload.project_id, payload.workspace_generation, payload.resource_id, saved)

    @router.put("/api/v1/swarm-trajectories/project", tags=["Swarm Trajectories"], openapi_extra={
        "requestBody": {"required": True, "content": {
            "application/json": {"schema": ProjectSwarmTrajectoryRequest.model_json_schema()},
        }},
    })
    async def save_project_trajectory(request: Request):
        """Save one authored route revision in the current project."""
        actor = _project_actor(request)
        payload = await read_project_body(
            request, ProjectSwarmTrajectoryRequest,
            lambda exc: HTTPException(422, "Invalid project trajectory request."),
        )
        return await save_reviewed_project_route(actor, payload)

    add_trajectory_source_routes(router, deps, _project_actor, ProjectSwarmTrajectoryRequest, save_reviewed_project_route)

    @router.get('/api/v1/swarm-trajectories/workspace', response_model=SwarmTrajectoryWorkspaceResponse,
                tags=['Swarm Trajectories'])
    async def get_workspace(request: Request):
        try:
            return await asyncio.to_thread(deps.swarm_trajectory_service.get_workspace_payload, **station_options())
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)

    @router.get('/api/v1/swarm-trajectories/operation', tags=['Swarm Trajectories'])
    async def get_operation():
        from mission_operation import build_mission_operation_snapshot
        from src.enums import Mission
        return await build_mission_operation_snapshot(
            deps, mission_types={Mission.SWARM_TRAJECTORY.value}, operation_kind='trajectory')

    @router.get('/api/v1/swarm-trajectories/formation', response_model=TrajectoryFormationResponse,
                tags=['Swarm Trajectories'])
    async def get_formation():
        return deps.swarm_trajectory_service.get_formation_payload()

    @router.put('/api/v1/swarm-trajectories/formation', response_model=TrajectoryFormationResponse,
                tags=['Swarm Trajectories'])
    async def save_formation(request: Request, payload: TrajectoryFormationRequest):
        await require_idle_trajectory()
        try:
            return await asyncio.to_thread(deps.swarm_trajectory_service.save_formation_payload,
                [member.model_dump() for member in payload.assignments], payload.revision, **station_options())
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        finally:
            notify_configuration_saved(deps)

    @router.get(
        "/api/v1/swarm-trajectories/leaders",
        response_model=SwarmTrajectoryLeaderListResponse,
        tags=["Swarm Trajectories"],
    )
    async def get_swarm_leaders(request: Request):
        """Get top leaders from the mission-owned formation snapshot."""
        try:
            return SwarmTrajectoryLeaderListResponse.model_validate(
                deps.swarm_trajectory_service.get_swarm_leaders_payload()
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to get swarm leaders", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.post(
        "/api/v1/swarm-trajectories/upload/{leader_id}",
        response_model=SwarmTrajectoryUploadResponse,
        tags=["Swarm Trajectories"],
    )
    async def upload_leader_trajectory(
        request: Request,
        leader_id: int = PathParam(..., description="Leader drone ID"),
        file: UploadFile = File(...),
    ):
        """Upload CSV trajectory for a specific top-level leader."""
        await require_idle_trajectory()
        try:
            payload = await asyncio.to_thread(deps.swarm_trajectory_service.save_uploaded_trajectory,
                leader_id=leader_id,
                filename=file.filename or "",
                content=await file.read(), **station_options(),
            )
            return SwarmTrajectoryUploadResponse.model_validate(payload)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to upload swarm trajectory for leader {leader_id}", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.post(
        "/api/v1/swarm-trajectories/process",
        response_model=SwarmTrajectoryProcessResponse,
        tags=["Swarm Trajectories"],
    )
    async def process_trajectories(
        request: Request,
        payload: SwarmTrajectoryProcessRequest | None = Body(default=None),
    ):
        """Smart processing with automatic change detection."""
        await require_idle_trajectory()
        try:
            process_request = payload or SwarmTrajectoryProcessRequest()

            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None,
                partial(
                    deps.swarm_trajectory_service.process_trajectories_payload,
                    force_clear=process_request.force_clear,
                    auto_reload=process_request.auto_reload, **station_options(),
                ),
            )
            return SwarmTrajectoryProcessResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to process swarm trajectories", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.post(
        "/api/v1/swarm-trajectories/process/jobs",
        response_model=SwarmTrajectoryProcessingJobResponse,
        status_code=202,
        tags=["Swarm Trajectories"],
    )
    async def create_processing_job(
        request: Request,
        payload: SwarmTrajectoryProcessRequest | None = Body(default=None),
    ):
        """Create an asynchronous Swarm Trajectory processing job."""
        await require_idle_trajectory()
        try:
            process_request = payload or SwarmTrajectoryProcessRequest()
            worker = getattr(deps, "configuration_publication", None)
            completion = {"on_complete": worker.notify} if isinstance(worker, ReceiverPublicationWorker) else {}
            result = deps.swarm_trajectory_service.create_processing_job_payload(
                force_clear=process_request.force_clear,
                auto_reload=process_request.auto_reload, **station_options(), **completion,
            )
            return SwarmTrajectoryProcessingJobResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to create swarm trajectory processing job", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get(
        "/api/v1/swarm-trajectories/process/jobs/{job_id}",
        response_model=SwarmTrajectoryProcessingJobResponse,
        tags=["Swarm Trajectories"],
    )
    async def get_processing_job(
        request: Request,
        job_id: str = PathParam(..., description="Processing job ID"),
    ):
        """Get asynchronous Swarm Trajectory processing job state."""
        try:
            return SwarmTrajectoryProcessingJobResponse.model_validate(
                deps.swarm_trajectory_service.get_processing_job_payload(job_id)
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to get swarm trajectory processing job {job_id}", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.post(
        "/api/v1/swarm-trajectories/process/jobs/{job_id}/cancel",
        response_model=SwarmTrajectoryProcessingJobResponse,
        tags=["Swarm Trajectories"],
    )
    async def cancel_processing_job(
        request: Request,
        job_id: str = PathParam(..., description="Processing job ID"),
    ):
        """Request cancellation for an asynchronous Swarm Trajectory processing job."""
        try:
            return SwarmTrajectoryProcessingJobResponse.model_validate(
                deps.swarm_trajectory_service.cancel_processing_job_payload(job_id)
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to cancel swarm trajectory processing job {job_id}", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get(
        "/api/v1/swarm-trajectories/recommendation",
        response_model=SwarmTrajectoryRecommendationResponse,
        tags=["Swarm Trajectories"],
    )
    async def get_trajectory_recommendation(request: Request):
        """Get smart processing recommendation based on current state."""
        try:
            loop = asyncio.get_running_loop()
            payload = await loop.run_in_executor(
                None,
                deps.swarm_trajectory_service.get_processing_recommendation_payload,
            )
            deps.log_system_event(
                f"Processing recommendation: {payload['recommendation']['action']}",
                "INFO",
                "swarm",
            )
            return SwarmTrajectoryRecommendationResponse.model_validate(payload)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to get recommendation", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get(
        "/api/v1/swarm-trajectories/status",
        response_model=SwarmTrajectoryStatusResponse,
        tags=["Swarm Trajectories"],
    )
    async def get_processing_status(request: Request):
        """Get current processing status and file counts."""
        try:
            return SwarmTrajectoryStatusResponse.model_validate(
                deps.swarm_trajectory_service.get_processing_status_payload()
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to get swarm trajectory status", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get(
        "/api/v1/swarm-trajectories/validate",
        response_model=SwarmTrajectoryValidationResponse,
        tags=["Swarm Trajectories"],
    )
    async def validate_processed_package(request: Request):
        """Validate current processed Swarm Trajectory package readiness."""
        try:
            return SwarmTrajectoryValidationResponse.model_validate(
                deps.swarm_trajectory_service.get_validation_payload()
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to validate swarm trajectory package", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get(
        "/api/v1/swarm-trajectories/preview",
        response_model=SwarmTrajectoryPreviewResponse,
        tags=["Swarm Trajectories"],
    )
    async def preview_processed_package(
        request: Request,
        max_points_per_drone: int = Query(500, ge=10, le=2000),
    ):
        """Return downsampled processed paths for map and cluster preview."""
        try:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None,
                partial(deps.swarm_trajectory_service.get_preview_payload, max_points_per_drone),
            )
            return SwarmTrajectoryPreviewResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to build swarm trajectory preview", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.post(
        "/api/v1/swarm-trajectories/elevation/batch",
        response_model=SwarmTrajectoryElevationBatchResponse,
        tags=["Swarm Trajectories"],
    )
    async def get_swarm_trajectory_elevations(
        request: Request,
        payload: SwarmTrajectoryElevationBatchRequest,
    ):
        """Resolve terrain context for Swarm Trajectory waypoint authoring."""
        try:
            loop = asyncio.get_running_loop()
            point_payloads = [point.model_dump() for point in payload.points]
            result = await loop.run_in_executor(
                None,
                partial(
                    deps.swarm_trajectory_service.get_elevation_batch_payload,
                    point_payloads,
                    getattr(deps, "get_elevation", None),
                ),
            )
            return SwarmTrajectoryElevationBatchResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to resolve swarm trajectory elevations", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get(
        "/api/v1/swarm-trajectories/policy",
        response_model=SwarmTrajectoryPolicyResponse,
        tags=["Swarm Trajectories"],
    )
    async def get_swarm_trajectory_policy(_request: Request):
        """Return the operator-facing trajectory planning envelope sourced from Params."""
        return SwarmTrajectoryPolicyResponse.model_validate(_build_swarm_trajectory_policy_payload(deps.Params))

    @router.post(
        "/api/v1/swarm-trajectories/clear-processed",
        response_model=SwarmTrajectoryClearProcessedResponse,
        tags=["Swarm Trajectories"],
    )
    async def clear_processed_trajectories(request: Request):
        """Explicitly clear all processed data and plots."""
        await require_idle_trajectory()
        try:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(None, partial(deps.swarm_trajectory_service.clear_processed_payload, **station_options()))
            return SwarmTrajectoryClearProcessedResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to clear processed swarm trajectories", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.post(
        "/api/v1/swarm-trajectories/clear",
        response_model=SwarmTrajectoryClearAllResponse,
        tags=["Swarm Trajectories"],
    )
    async def clear_all_trajectories(request: Request):
        """Clear all raw, processed, and generated swarm trajectory artifacts."""
        await require_idle_trajectory()
        try:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(None, partial(deps.swarm_trajectory_service.clear_all_payload, **station_options()))
            return SwarmTrajectoryClearAllResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, "Failed to clear all swarm trajectories", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.post(
        "/api/v1/swarm-trajectories/clear-leader/{leader_id}",
        response_model=SwarmTrajectoryClearLeaderResponse,
        tags=["Swarm Trajectories"],
    )
    async def clear_leader_trajectory(
        request: Request,
        leader_id: int = PathParam(..., description="Leader drone ID"),
    ):
        """Clear a leader upload together with all cluster outputs."""
        await require_idle_trajectory()
        try:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None,
                partial(deps.swarm_trajectory_service.clear_leader_trajectory_payload, leader_id, **station_options()),
            )
            return SwarmTrajectoryClearLeaderResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to clear leader trajectory for drone {leader_id}", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.delete(
        "/api/v1/swarm-trajectories/remove/{leader_id}",
        response_model=SwarmTrajectoryRemoveLeaderResponse,
        tags=["Swarm Trajectories"],
    )
    async def remove_leader_trajectory(
        request: Request,
        leader_id: int = PathParam(..., description="Leader drone ID"),
    ):
        """Remove a leader upload together with all cluster outputs."""
        await require_idle_trajectory()
        try:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None,
                partial(deps.swarm_trajectory_service.remove_leader_trajectory_payload, leader_id, **station_options()),
            )
            return SwarmTrajectoryRemoveLeaderResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to remove leader trajectory for drone {leader_id}", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.get("/api/v1/swarm-trajectories/download/{drone_id}", tags=["Swarm Trajectories"])
    async def download_drone_trajectory(
        request: Request,
        drone_id: int = PathParam(..., description="Drone ID"),
    ):
        """Download a processed drone trajectory CSV."""
        try:
            file_path, filename = deps.swarm_trajectory_service.get_processed_trajectory_download(drone_id)
            return FileResponse(file_path, filename=filename, media_type="text/csv")
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to download trajectory for drone {drone_id}", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get("/api/v1/swarm-trajectories/download-kml/{drone_id}", tags=["Swarm Trajectories"])
    async def download_drone_kml(
        request: Request,
        drone_id: int = PathParam(..., description="Drone ID"),
    ):
        """Generate and download a KML file for a single drone trajectory."""
        try:
            loop = asyncio.get_running_loop()
            content, filename = await loop.run_in_executor(
                None,
                partial(deps.swarm_trajectory_service.get_drone_kml_download, drone_id),
            )
            return Response(
                content=content,
                media_type="application/vnd.google-earth.kml+xml",
                headers={"Content-Disposition": f"attachment; filename={filename}"},
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to generate KML for drone {drone_id}", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.get("/api/v1/swarm-trajectories/download-cluster-kml/{leader_id}", tags=["Swarm Trajectories"])
    async def download_cluster_kml(
        request: Request,
        leader_id: int = PathParam(..., description="Leader drone ID"),
    ):
        """Generate and download a KML file for a full cluster."""
        try:
            loop = asyncio.get_running_loop()
            content, filename = await loop.run_in_executor(
                None,
                partial(deps.swarm_trajectory_service.get_cluster_kml_download, leader_id),
            )
            return Response(
                content=content,
                media_type="application/vnd.google-earth.kml+xml",
                headers={"Content-Disposition": f"attachment; filename={filename}"},
            )
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to generate cluster KML for leader {leader_id}", exc)
            return _swarm_problem_response(request, status_code=500)

    @router.post(
        "/api/v1/swarm-trajectories/clear-drone/{drone_id}",
        response_model=SwarmTrajectoryClearDroneResponse,
        tags=["Swarm Trajectories"],
    )
    async def clear_individual_drone(
        request: Request,
        drone_id: int = PathParam(..., description="Drone ID"),
    ):
        """Clear a single follower trajectory and invalidate stale plots."""
        await require_idle_trajectory()
        try:
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None,
                partial(deps.swarm_trajectory_service.clear_individual_drone_payload, drone_id, **station_options()),
            )
            return SwarmTrajectoryClearDroneResponse.model_validate(result)
        except deps.swarm_trajectory_service.SwarmTrajectoryError as exc:
            return _swarm_error_response(request, exc)
        except Exception as exc:
            _log_swarm_internal_error(deps, f"Failed to clear trajectory for drone {drone_id}", exc)
            return _swarm_problem_response(request, status_code=500)
        finally:
            notify_configuration_saved(deps)

    @router.post(
        "/api/v1/swarm-trajectories/commit",
        status_code=410,
        deprecated=True,
        tags=["Swarm Trajectories"],
    )
    async def commit_trajectory_changes(
        request: Request,
        payload: SwarmTrajectoryCommitRequest | None = Body(default=None),
    ):
        return _swarm_problem_response(
            request, status_code=410,
            detail="Repository publishing has been retired. Generated trajectories are stored on this station.",
        )

    return router
