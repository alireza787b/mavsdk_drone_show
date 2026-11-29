"""Bounded, read-only review of station setup before importing it as a project."""
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import SchemaVersionError, digest, identifier
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService

from src.project_data.station_snapshot import preview_station, review_station


_NO_STORE = {"Cache-Control": "no-store"}


def _include_fields(request: Request) -> bool:
    # Keep authentication ahead of input handling, including malformed options.
    values = request.query_params.getlist("include_custom_fields")
    if not values or values == ["false"]:
        return False
    if values == ["true"]:
        return True
    raise HTTPException(422, "Invalid additional field selection.", headers=_NO_STORE)


def _compare_saved(source_root: Path, paths: ProjectPaths, project_id: str, include_custom_fields: bool) -> dict:
    try:
        catalog = ProjectCatalog(paths.catalog, read_only=True)
    except FileNotFoundError as exc:
        raise LookupError("No saved projects") from exc
    with closing(catalog):
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        return preview_station(source_root, paths.mode, service, project_id, include_custom_fields=include_custom_fields)


def station_snapshot_router(source_root: Callable, mode: str, get_paths: Callable, authorize: Callable, *, prefix: str) -> APIRouter:
    router = APIRouter(prefix=prefix)

    def authorize_read(request: Request):
        try:
            authorize(request, detail="Admin role required to preview station files.")
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), **_NO_STORE}
            raise

    @router.get("/preview")
    def preview(request: Request, response: Response, project_id: str | None = None):
        authorize_read(request)
        include_custom_fields = _include_fields(request)
        response.headers.update(_NO_STORE)
        if project_id is None:
            return preview_station(source_root(), mode, include_custom_fields=include_custom_fields)
        try:
            identifier(project_id)
        except ValueError as exc:
            raise HTTPException(422, "Invalid project identifier.", headers=_NO_STORE) from exc
        try:
            return _compare_saved(source_root(), get_paths(), project_id, include_custom_fields)
        except LookupError as exc:
            raise HTTPException(404, "Saved project not found.", headers=_NO_STORE) from exc
        except (OSError, ValueError, SchemaVersionError, sqlite3.Error) as exc:
            raise HTTPException(503, "Saved project could not be read.", headers=_NO_STORE) from exc

    @router.get("/bundle", response_class=Response)
    def bundle(request: Request, snapshot_digest: str = ""):
        authorize_read(request)
        include_custom_fields = _include_fields(request)
        try:
            digest(snapshot_digest)
        except ValueError:
            raise HTTPException(422, "Choose a reviewed station snapshot.", headers=_NO_STORE) from None
        review = review_station(source_root(), mode, include_custom_fields=include_custom_fields)
        if review.digest != snapshot_digest or review.archive is None:
            raise HTTPException(409, "Station files changed or need review. Open a fresh preview.", headers=_NO_STORE)
        return Response(review.archive, media_type="application/zip",
                        headers={**_NO_STORE, "Content-Disposition": 'attachment; filename="station-project.zip"'})

    return router
