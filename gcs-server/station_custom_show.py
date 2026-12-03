"""The Custom Show installed on this ground station, scoped to its data mode."""

import sqlite3
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from project_show import project_show_actor, uses_project_shows
from show_management import build_custom_show_info_payload, custom_show_publish_lock, refresh_custom_show_preview
from src.project_data.contracts import MAX_REVISION, RevisionConflict
from src.project_data.custom_show_installation import apply_installation, installed_custom_show_dir, review_installation


class StationShowPackage(BaseModel):
    filename: str
    duration_sec: float = Field(ge=0, description="Elapsed seconds from first to last sample")
    sha256: str


class StationShowReview(BaseModel):
    project_id: str | None
    workspace_generation: int
    show_revision: int | None
    station_revision: str
    project: StationShowPackage | None
    station: StationShowPackage | None
    previous: StationShowPackage | None
    can_rollback: bool
    matches: bool


class StationShowChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["install", "rollback"]
    project_id: str | None = Field(max_length=80)
    workspace_generation: int = Field(ge=0, le=MAX_REVISION)
    show_revision: int | None = Field(ge=1, le=MAX_REVISION)
    station_revision: str = Field(min_length=1, max_length=256)


def _service(deps):
    service = deps.get_project_service()
    if service is None:
        raise HTTPException(503, "Station project storage is unavailable.")
    return service


def station_custom_show_dir(deps, legacy_dir=None) -> Path:
    legacy = Path(deps.shapes_dir if legacy_dir is None else legacy_dir)
    if not uses_project_shows(deps):
        return legacy
    try:
        return installed_custom_show_dir(_service(deps), legacy)
    except (LookupError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(503, "Could not verify the installed station copy.") from exc


def station_custom_show_info(deps, legacy_dir=None):
    legacy = Path(deps.shapes_dir if legacy_dir is None else legacy_dir)
    installed = station_custom_show_dir(deps, legacy)
    info = build_custom_show_info_payload(installed)
    if installed != legacy:
        info["preview_regeneration_available"] = False
    return info


def refresh_station_custom_preview(deps):
    with custom_show_publish_lock:
        installed = station_custom_show_dir(deps)
        if installed != Path(deps.shapes_dir):
            raise HTTPException(409, "This station copy uses the previews saved with its CSV.")
        return refresh_custom_show_preview(installed)


def _review_or_apply(deps, change=None, actor=None):
    if not uses_project_shows(deps):
        raise HTTPException(409, "Station installation requires managed project storage.")
    try:
        service = _service(deps)
        # Before the first install a legacy preview refresh can replace both pictures.
        with custom_show_publish_lock:
            if change is None:
                return review_installation(service, Path(deps.shapes_dir))
            return apply_installation(service, Path(deps.shapes_dir), actor=actor, **change.model_dump())
    except RevisionConflict as exc:
        raise HTTPException(409, "The project or station copy changed. Review it again.") from exc
    except (LookupError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(503, "Could not verify the station copy. Reopen the review.") from exc


def create_custom_installation_router(deps):
    router = APIRouter(prefix="/api/v1/shows/custom", tags=["Show Management"])

    @router.get("/installation", response_model=StationShowReview)
    async def review_custom_show_installation(request: Request, response: Response):
        """Compare the current design with the installed and previous GCS copies."""
        project_show_actor(request)
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(_review_or_apply, deps)

    @router.post("/installation", response_model=StationShowReview)
    async def change_custom_show_installation(change: StationShowChange, request: Request, response: Response):
        """Install the reviewed design on this GCS or restore its previous station copy."""
        actor = project_show_actor(request)
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(_review_or_apply, deps, change, actor)

    return router
