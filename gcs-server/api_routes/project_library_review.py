"""Read and rename saved projects without any operational assignment."""
import re
import sqlite3

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from src.project_data.contracts import RevisionConflict
from src.project_data.library_review import (
    ProjectArchiveBlocked, ProjectReviewTooLarge, rename_saved_project, review_saved_project, set_saved_project_archive,
)


class ProjectNameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=160)


class ProjectArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    archived: bool


_TAG = re.compile(r'"saved-project:[0-9a-f]{64}"')
_CACHE = {"Cache-Control": "no-store"}
_STORE_FAILURE = (OSError, RuntimeError, sqlite3.Error)


def _reviewed_tag(request: Request) -> str:
    tag = request.headers.get("if-match")
    if tag is None:
        raise HTTPException(status_code=428, detail="Review the saved project before changing it.")
    if not _TAG.fullmatch(tag):
        raise HTTPException(status_code=409, detail="Review the current saved project.")
    return tag


def add_library_review_routes(router: APIRouter, *, actor, required_service, read_body) -> None:
    @router.get("/{project_id}/review")
    def review(project_id: str, request: Request, response: Response):
        actor(request)
        try:
            result, tag = review_saved_project(required_service().catalog, project_id)
        except ProjectReviewTooLarge:
            raise HTTPException(status_code=413, detail="Saved project is too large for browser review.") from None
        except LookupError:
            raise HTTPException(status_code=404, detail="Saved project not found.") from None
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid saved project.") from None
        except _STORE_FAILURE:
            raise HTTPException(status_code=503, detail="Could not load the saved project.") from None
        response.headers.update(_CACHE | {"ETag": tag})
        return {**result, "operational_adoption": False}

    @router.patch("/{project_id}/name", openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {
            "schema": ProjectNameRequest.model_json_schema(),
        }}},
    })
    async def rename(project_id: str, request: Request, response: Response):
        user = actor(request)
        tag = _reviewed_tag(request)
        data = await read_body(request, ProjectNameRequest)
        try:
            service = await run_in_threadpool(required_service)
            project = await run_in_threadpool(
                rename_saved_project, service.catalog, project_id, data.name, expected_tag=tag, actor=user,
            )
        except RevisionConflict:
            raise HTTPException(status_code=409, detail="The saved project name changed. Review it again.") from None
        except LookupError:
            raise HTTPException(status_code=404, detail="Saved project not found.") from None
        except ValueError:
            raise HTTPException(status_code=422, detail="Enter a valid project name.") from None
        except _STORE_FAILURE:
            raise HTTPException(status_code=503, detail="Could not confirm the project name.") from None
        response.headers.update(_CACHE)
        return {"project": project, "operational_adoption": False}

    @router.patch("/{project_id}/archive", openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {
            "schema": ProjectArchiveRequest.model_json_schema(),
        }}},
    })
    async def archive(project_id: str, request: Request, response: Response):
        user = actor(request)
        tag = _reviewed_tag(request)
        data = await read_body(request, ProjectArchiveRequest)
        try:
            service = await run_in_threadpool(required_service)
            result = await run_in_threadpool(
                set_saved_project_archive, service.catalog, project_id, data.archived, expected_tag=tag, actor=user,
            )
        except (RevisionConflict, ProjectArchiveBlocked):
            raise HTTPException(status_code=409, detail="Review the saved project and its setup history.") from None
        except LookupError:
            raise HTTPException(status_code=404, detail="Saved project not found.") from None
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid archive request.") from None
        except _STORE_FAILURE:
            raise HTTPException(status_code=503, detail="Could not confirm the archive change.") from None
        response.headers.update(_CACHE)
        return {**result, "operational_adoption": False}
