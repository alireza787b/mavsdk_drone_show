"""Read-only station comparison for the isolated migration rehearsal."""
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import SchemaVersionError, identifier
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService

from .preview import preview_station


_NO_STORE = {"Cache-Control": "no-store"}


def _compare_saved(source_root: Path, paths: ProjectPaths, project_id: str) -> dict:
    try:
        catalog = ProjectCatalog(paths.catalog, read_only=True)
    except FileNotFoundError as exc:
        raise LookupError("No saved projects") from exc
    with closing(catalog):
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        return preview_station(source_root, paths.mode, service, project_id)


def make_migration_router(source_root: Path, paths: ProjectPaths, authorize: Callable) -> APIRouter:
    router = APIRouter(prefix="/api/rehearsal/migration")

    @router.get("/preview")
    def preview(request: Request, response: Response, project_id: str | None = None):
        try:
            authorize(request, detail="Admin role required to preview station files.")
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), **_NO_STORE}
            raise
        response.headers.update(_NO_STORE)
        if project_id is None:
            return preview_station(source_root, paths.mode)
        try:
            identifier(project_id)
        except ValueError as exc:
            raise HTTPException(422, "Invalid project identifier.", headers=_NO_STORE) from exc
        try:
            return _compare_saved(source_root, paths, project_id)
        except LookupError as exc:
            raise HTTPException(404, "Saved project not found.", headers=_NO_STORE) from exc
        except (OSError, ValueError, SchemaVersionError, sqlite3.Error) as exc:
            raise HTTPException(503, "Saved project could not be read.", headers=_NO_STORE) from exc

    return router
