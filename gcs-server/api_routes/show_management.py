"""Show-management routes extracted from the GCS FastAPI monolith."""

import asyncio
from typing import Any, Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from project_custom_show import (
    build_project_custom_show_review, empty_custom_show_info, import_project_custom_show, project_custom_show_artifact,
)
from project_show import import_project_show, project_show_actor, project_show_artifact, uses_project_shows
from project_show_upload import project_show_upload_route
from schemas import (
    CustomShowDesignInfoResponse,
    CustomShowImportResponse,
    CustomShowInfoResponse,
    CustomShowPreviewResponse,
    ShowDeploymentRequest,
    ShowImportResponse,
)
from show_management import (
    build_comprehensive_metrics_payload,
    build_metrics_snapshot_payload,
    build_safety_report_payload,
    build_show_info_payload,
    build_trajectory_validation_payload,
    import_custom_show_csv,
    import_show_archive,
    list_show_plots_payload,
    resolve_custom_show_image_path,
    resolve_show_plot_path,
)
from show_workspace import build_operation_snapshot, build_workspace_snapshot
from station_custom_show import (
    create_custom_installation_router, refresh_station_custom_preview, station_custom_show_dir, station_custom_show_info,
)
from src.project_data.contracts import MAX_REVISION
from src.project_data.custom_show_resources import MAX_CUSTOM_SHOW_BYTES
from src.project_data.show_resources import MAX_SHOW_ASSET_BYTES


ShowView = Literal["station", "design"]


def create_show_management_router(deps: Any) -> APIRouter:
    router = APIRouter()
    router.include_router(create_custom_installation_router(deps))

    async def import_show(
        request: Request,
        file: UploadFile = File(...),
        project_id: str | None = Form(None, max_length=80),
        expected_workspace_generation: int | None = Form(None, ge=1, le=MAX_REVISION),
        expected_revision: int | None = Form(None, ge=0, le=MAX_REVISION),
    ):
        """Import and process drone show files from a SkyBrush ZIP package."""
        if uses_project_shows(deps):
            actor = project_show_actor(request)
            if not project_id or expected_workspace_generation is None or expected_revision is None:
                raise HTTPException(428, "Review the current project show before importing.")
            payload = await run_in_threadpool(
                import_project_show, deps, file, project_id=project_id, expected_generation=expected_workspace_generation,
                expected_revision=expected_revision, actor=actor,
            )
            return ShowImportResponse(**payload, git_info=None)
        if any(value is not None for value in (project_id, expected_workspace_generation, expected_revision)):
            raise HTTPException(409, "This station no longer has a current project show. Review the show workspace.")
        try:
            payload = await run_in_threadpool(
                import_show_archive,
                base_dir=deps.BASE_DIR,
                filename=file.filename or "",
                content=file.file,
                allowed_file_func=deps.allowed_file,
                run_formation_process_func=deps.run_formation_process,
                clear_show_directories_func=deps.clear_show_directories,
                skybrush_dir=deps.skybrush_dir,
                processed_dir=deps.processed_dir,
                plots_directory=deps.plots_directory,
                metrics_available=bool(deps.METRICS_AVAILABLE),
                refresh_saved_show_metrics_func=lambda **kwargs: deps._refresh_saved_show_metrics(**kwargs),
                log_event=deps.log_system_event,
                log_warning=deps.log_system_warning,
            )
            return ShowImportResponse(**payload, git_info=None)
        except HTTPException:
            raise
        except Exception as exc:
            deps.log_system_error(f"Error importing show: {exc}", "show")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    router.add_api_route(
        "/api/v1/shows/skybrush/import", import_show, methods=["POST"], response_model=ShowImportResponse,
        response_model_exclude_unset=True, tags=["Show Management"],
        route_class_override=project_show_upload_route(deps, max_file_bytes=MAX_SHOW_ASSET_BYTES),
    )

    def use_design_artifact(view, project_id, show_revision):
        if view == "design" and uses_project_shows(deps):
            return True
        if project_id is not None or show_revision is not None:
            raise HTTPException(409, "Project show files are unavailable on this view. Review the show workspace.")
        return False

    async def design_artifact(request, project_id, show_revision, kind, name=None):
        project_show_actor(request)
        return await asyncio.to_thread(
            project_show_artifact, deps, project_id=project_id, show_revision=show_revision, kind=kind, name=name,
        )

    @router.get("/api/v1/shows/skybrush/archives/source", response_class=Response, responses={
        200: {"content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}}},
    }, tags=["Show Management"])
    async def download_source_show(
        request: Request, view: ShowView = "station", project_id: str | None = Query(None, max_length=80),
        show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Download the exact uploaded ZIP from a reviewed project show."""
        if use_design_artifact(view, project_id, show_revision):
            return await design_artifact(request, project_id, show_revision, "source")
        raise HTTPException(404, "No original ZIP is saved for this station show.")

    @router.get("/api/v1/shows/skybrush/archives/raw", tags=["Show Management"])
    async def download_raw_show(
        request: Request, view: ShowView = "station", project_id: str | None = Query(None, max_length=80),
        show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Download raw imported SkyBrush files as a ZIP archive."""
        if use_design_artifact(view, project_id, show_revision):
            return await design_artifact(request, project_id, show_revision, "raw")
        try:
            zip_file = deps.zip_directory(deps.skybrush_dir, f"{deps.BASE_DIR}/temp/raw_show")
            return FileResponse(zip_file, filename="raw_show.zip", media_type="application/zip")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error creating raw show zip: {exc}") from exc

    @router.get("/api/v1/shows/skybrush/archives/processed", tags=["Show Management"])
    async def download_processed_show(
        request: Request, view: ShowView = "station", project_id: str | None = Query(None, max_length=80),
        show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Download processed show trajectories as a ZIP archive."""
        if use_design_artifact(view, project_id, show_revision):
            return await design_artifact(request, project_id, show_revision, "processed")
        try:
            zip_file = deps.zip_directory(deps.processed_dir, f"{deps.BASE_DIR}/temp/processed_show")
            return FileResponse(zip_file, filename="processed_show.zip", media_type="application/zip")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error creating processed show zip: {exc}") from exc

    @router.get("/api/v1/shows/skybrush", tags=["Show Management"])
    async def get_show_info():
        """Get high-level processed-show metadata for operator review."""
        try:
            return JSONResponse(content=build_show_info_payload(deps.skybrush_dir))
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error reading show info: {exc}") from exc

    @router.get("/api/v1/shows/skybrush/workspace", tags=["Show Management"])
    async def get_show_workspace(request: Request, view: ShowView = "station"):
        """Return the read-only aggregate consumed by the Drone Show workspace."""
        project_design = view == "design" and uses_project_shows(deps)
        if project_design:
            project_show_actor(request)
        snapshot = await asyncio.to_thread(build_workspace_snapshot, deps, project_design=project_design)
        return JSONResponse(content=snapshot, headers={"Cache-Control": "no-store"})

    @router.get("/api/v1/shows/operation/status", tags=["Show Management"])
    async def get_show_operation_status(mission_type: Optional[int] = None):
        """Read-only tracker and fleet-presence projection for Drone Show."""
        if mission_type not in (None, 1, 3):
            raise HTTPException(status_code=422, detail="Show mission_type must be 1 or 3")
        return await build_operation_snapshot(deps, mission_type=mission_type)

    @router.get("/api/v1/shows/custom", response_model=CustomShowDesignInfoResponse | CustomShowInfoResponse,
                tags=["Show Management"])
    async def get_custom_show_info(request: Request, view: ShowView = "station"):
        """Get metadata for the active station CSV or the reviewed project CSV."""
        headers = {"Cache-Control": "no-store"}
        if view == "design" and uses_project_shows(deps):
            project_show_actor(request)
            payload = await run_in_threadpool(build_project_custom_show_review, deps)
            return JSONResponse(content=payload, headers=headers)
        try:
            payload = await asyncio.to_thread(station_custom_show_info, deps)
        except HTTPException as exc:
            if view != "design" or exc.status_code != 404:
                raise
            payload = empty_custom_show_info()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error reading custom show info: {exc}") from exc
        if view == "design":
            payload["source"] = "station"
        return JSONResponse(content=payload, headers=headers)

    async def import_custom_show(
        request: Request,
        file: UploadFile = File(...),
        view: ShowView = "station",
        project_id: str | None = Form(None, max_length=80),
        expected_workspace_generation: int | None = Form(None, ge=1, le=MAX_REVISION),
        expected_revision: int | None = Form(None, ge=0, le=MAX_REVISION),
    ):
        """Validate a custom per-drone replay CSV and save it to the selected workspace."""
        if uses_project_shows(deps):
            actor = project_show_actor(request)
            if view != "design" or not project_id or expected_workspace_generation is None or expected_revision is None:
                raise HTTPException(428, "Review the current project Custom Show before importing.")
            payload = await run_in_threadpool(
                import_project_custom_show, deps, file, project_id=project_id, expected_generation=expected_workspace_generation,
                expected_revision=expected_revision, actor=actor,
            )
            return CustomShowImportResponse(**payload, git_info=None)
        if any(value is not None for value in (project_id, expected_workspace_generation, expected_revision)):
            raise HTTPException(409, "This station no longer has a current project show. Review the Custom Show workspace.")
        try:
            payload = await run_in_threadpool(
                import_custom_show_csv, shapes_dir=deps.shapes_dir, filename=file.filename or "", content=file.file,
                inspect_custom_show_csv_func=deps._inspect_custom_show_csv,
                generate_custom_show_preview_func=deps._generate_custom_show_preview,
            )
            return CustomShowImportResponse(**payload, git_info=None)
        except HTTPException:
            raise
        except Exception as exc:
            deps.log_system_error(f"Error importing custom show: {exc}", "show")
            raise HTTPException(status_code=500, detail=f"Error importing custom CSV: {exc}") from exc

    router.add_api_route(
        "/api/v1/shows/custom/import", import_custom_show, methods=["POST"], response_model=CustomShowImportResponse,
        response_model_exclude_unset=True, tags=["Show Management"],
        route_class_override=project_show_upload_route(deps, max_file_bytes=MAX_CUSTOM_SHOW_BYTES, require_design_view=True),
    )

    @router.get("/api/v1/shows/skybrush/metrics", tags=["Show Management"])
    async def get_comprehensive_metrics():
        """Retrieve cached or recalculated comprehensive show metrics."""
        try:
            return JSONResponse(content=build_comprehensive_metrics_payload(
                metrics_available=bool(deps.METRICS_AVAILABLE),
                load_saved_metrics_if_current_func=deps._load_saved_metrics_if_current,
                refresh_saved_show_metrics_func=deps._refresh_saved_show_metrics,
            ))
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error calculating comprehensive metrics: {exc}") from exc

    @router.get("/api/v1/shows/skybrush/metrics/snapshot", tags=["Show Management"])
    async def get_metrics_snapshot():
        """Read the cached metrics snapshot without recalculating or writing metrics."""
        try:
            return JSONResponse(content=build_metrics_snapshot_payload(
                metrics_available=bool(deps.METRICS_AVAILABLE),
                load_saved_metrics_if_current_func=deps._load_saved_metrics_if_current,
            ))
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error reading comprehensive metrics snapshot: {exc}") from exc

    @router.get("/api/v1/shows/skybrush/safety-report", tags=["Show Management"])
    async def get_safety_report():
        """Get detailed safety-analysis output for the processed show."""
        try:
            return JSONResponse(content=build_safety_report_payload(
                metrics_available=bool(deps.METRICS_AVAILABLE),
                metrics_engine_cls=deps.DroneShowMetrics,
                processed_dir=deps.processed_dir,
            ))
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error generating safety report: {exc}") from exc

    @router.get("/api/v1/shows/skybrush/validation", tags=["Show Management"])
    async def validate_trajectory():
        """Run trajectory validation against the processed show package."""
        try:
            return JSONResponse(content=build_trajectory_validation_payload(
                metrics_available=bool(deps.METRICS_AVAILABLE),
                metrics_engine_cls=deps.DroneShowMetrics,
                processed_dir=deps.processed_dir,
            ))
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Error validating trajectory: {exc}") from exc

    @router.post("/api/v1/shows/skybrush/deployments", status_code=410, deprecated=True, tags=["Show Management"])
    async def deploy_show(payload: Optional[ShowDeploymentRequest] = None):
        raise HTTPException(410, "Repository deployment has been retired. Import stores the show on this station.")

    @router.get("/api/v1/shows/skybrush/plots/{filename}", tags=["Show Management"])
    async def get_show_plot_image(
        filename: str, request: Request, view: ShowView = "station", project_id: str | None = Query(None, max_length=80),
        show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Get a specific generated show plot image."""
        if use_design_artifact(view, project_id, show_revision):
            return await design_artifact(request, project_id, show_revision, "plot", filename)
        try:
            file_path = resolve_show_plot_path(deps.plots_directory, filename)
            if not file_path.exists() or not file_path.is_file():
                raise HTTPException(status_code=404, detail="Plot image not found")
            return FileResponse(file_path)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/api/v1/shows/skybrush/plots", tags=["Show Management"])
    async def get_show_plots_list():
        """List available generated show plot images."""
        try:
            return JSONResponse(content=list_show_plots_payload(deps.plots_directory))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to list directory: {exc}") from exc

    async def custom_design_artifact(request, project_id, show_revision, kind):
        project_show_actor(request)
        return await run_in_threadpool(
            project_custom_show_artifact, deps, project_id=project_id, show_revision=show_revision, kind=kind,
        )

    @router.get("/api/v1/shows/custom/source", response_class=Response, responses={
        200: {"content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}}},
    }, tags=["Show Management"])
    async def download_custom_show_source(
        request: Request, view: ShowView = "station", project_id: str | None = Query(None, max_length=80),
        show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Download the original CSV from a reviewed project Custom Show."""
        if use_design_artifact(view, project_id, show_revision):
            return await custom_design_artifact(request, project_id, show_revision, "source")
        raise HTTPException(404, "No original CSV is saved for this station show.")

    @router.get("/api/v1/shows/custom/preview", response_class=Response, responses={
        200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}},
    }, tags=["Show Management"])
    async def get_custom_show_image(
        request: Request, theme: Literal["light", "dark"] = "light", view: ShowView = "station",
        project_id: str | None = Query(None, max_length=80), show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Get the preview image for the active station CSV or the reviewed project CSV."""
        if use_design_artifact(view, project_id, show_revision):
            return await custom_design_artifact(request, project_id, show_revision, theme)
        try:
            directory = await run_in_threadpool(station_custom_show_dir, deps)
            image_path = resolve_custom_show_image_path(directory, theme)
            return FileResponse(image_path, media_type="image/png", headers={"Cache-Control": "no-store"})
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/v1/shows/custom/preview", response_model=CustomShowPreviewResponse, tags=["Show Management"])
    async def regenerate_custom_show_image(
        request: Request, view: ShowView = "station", project_id: str | None = Query(None, max_length=80),
        show_revision: int | None = Query(None, ge=1, le=MAX_REVISION),
    ):
        """Regenerate light/dark preview images without changing the active CSV."""
        if use_design_artifact(view, project_id, show_revision):
            project_show_actor(request)
            raise HTTPException(409, "Project previews are saved with the Custom Show. Review the project show.")
        return await run_in_threadpool(refresh_station_custom_preview, deps)

    return router
