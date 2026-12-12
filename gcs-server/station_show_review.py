"""Reviewed station installation API shared by the two show workspaces."""
import sqlite3
from pathlib import Path
from typing import Literal

from receiver_publication_worker import notify_configuration_saved
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from project_show import project_show_actor, uses_project_shows
from show_management import custom_show_publish_lock, skybrush_publish_lock
from src.project_data import custom_show_installation, show_installation
from src.project_data.contracts import MAX_REVISION, RevisionConflict


class StationShowPackage(BaseModel):
    filename: str
    duration_sec: float = Field(ge=0, description="Elapsed seconds from first to last sample")
    sha256: str


class StationSkybrushPackage(BaseModel):
    content_revision: str
    filename: str | None
    drone_count: int = Field(ge=0)
    duration_ms: float | None = Field(ge=0)
    sha256: str | None
    has_metrics: bool


class _Review(BaseModel):
    project_id: str | None
    workspace_generation: int
    show_revision: int | None
    station_revision: str
    can_rollback: bool
    matches: bool


class StationShowReview(_Review):
    project: StationShowPackage | None
    station: StationShowPackage | None
    previous: StationShowPackage | None


class StationSkybrushReview(_Review):
    project: StationSkybrushPackage | None
    station: StationSkybrushPackage | None
    previous: StationSkybrushPackage | None


class StationShowChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["install", "rollback"]
    project_id: str | None = Field(max_length=80)
    workspace_generation: int = Field(ge=0, le=MAX_REVISION)
    show_revision: int | None = Field(ge=1, le=MAX_REVISION)
    station_revision: str = Field(min_length=1, max_length=256)


def station_project_service(deps):
    service = deps.get_project_service()
    if service is None:
        raise HTTPException(503, "Station project storage is unavailable.")
    return service


def create_station_installation_router(deps, kind):
    custom = kind == "custom"
    store = custom_show_installation if custom else show_installation
    model = StationShowReview if custom else StationSkybrushReview
    lock = custom_show_publish_lock if custom else skybrush_publish_lock
    router = APIRouter(prefix=f"/api/v1/shows/{kind}", tags=["Show Management"])

    def review_or_apply(change=None, actor=None):
        if not uses_project_shows(deps):
            raise HTTPException(409, "Station installation requires managed project storage.")
        try:
            service = station_project_service(deps)
            legacy = Path(deps.shapes_dir) if custom else Path(deps.skybrush_dir).parent
            # A pre-install preview or metrics refresh may still publish legacy files.
            with lock:
                if change is None:
                    return store.review_installation(service, legacy)
                return store.apply_installation(service, legacy, actor=actor, **change.model_dump())
        except show_installation.IncompleteStationShow as exc:
            raise HTTPException(409, str(exc)) from exc
        except RevisionConflict as exc:
            raise HTTPException(409, "The project or station copy changed. Review it again.") from exc
        except (LookupError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
            raise HTTPException(503, "Could not verify the station copy. Reopen the review.") from exc

    @router.get("/installation", response_model=model, name=f"review_{kind}_show_installation")
    async def review(request: Request, response: Response):
        """Compare the current design with the installed and previous GCS copies."""
        project_show_actor(request)
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(review_or_apply)

    @router.post("/installation", response_model=model, name=f"change_{kind}_show_installation")
    async def change_station(change: StationShowChange, request: Request, response: Response):
        """Install the reviewed design on this GCS or restore its previous station copy."""
        actor = project_show_actor(request)
        response.headers["Cache-Control"] = "no-store"
        result = await run_in_threadpool(review_or_apply, change, actor)
        notify_configuration_saved(deps)
        return result

    return router
