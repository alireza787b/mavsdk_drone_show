"""Authenticated upload and revision-specific download of original planner files."""

import sqlite3
import threading
import unicodedata
from typing import Annotated

from fastapi import HTTPException, Query, Request, Response
from pydantic import AfterValidator
from starlette.datastructures import UploadFile

from api_routes.project_request_body import parse_project_json
from project_show import show_file_response
from project_show_upload import bounded_project_form
from src.project_data.contracts import (MAX_PAYLOAD_BYTES, MAX_REVISION, RevisionConflict, identifier, label,
                                        resource_identifier)
from src.project_data.swarm_trajectory_resources import MAX_PLANNER_SOURCE_BYTES, open_reviewed_trajectory_source


_SOURCE_PATH = "/api/v1/swarm-trajectories/project/source"
_SOURCE_MEDIA = {".csv": "text/csv", ".json": "application/json"}
_MULTIPART_OVERHEAD_BYTES = 64 * 1024
_SOURCE_UPLOAD = threading.Lock()
_ProjectId = Annotated[str, Query(max_length=80), AfterValidator(identifier)]
_ResourceId = Annotated[str, Query(max_length=36), AfterValidator(resource_identifier)]
_Revision = Annotated[int, Query(ge=1, le=MAX_REVISION)]


def _source_filename(upload):
    try:
        name = label(upload.filename)
        if name != upload.filename or not name.lower().endswith(tuple(_SOURCE_MEDIA)) or any(
            char in "/\\" or unicodedata.category(char).startswith("C") for char in name
        ):
            raise ValueError
        return name
    except ValueError:
        raise HTTPException(422, "Choose an original CSV or JSON with a plain filename.") from None


def add_trajectory_source_routes(router, deps, actor, model, save_reviewed):
    @router.post(_SOURCE_PATH, tags=["Swarm Trajectories"], openapi_extra={
        "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
            "type": "object", "required": ["review", "file"], "properties": {
                "review": {"type": "string", "description": "JSON-encoded project route save request"},
                "file": {"type": "string", "format": "binary"},
            },
        }}}},
    })
    async def save_trajectory_original(request: Request):
        """Save the reviewed authored route and its original CSV or JSON in one revision."""
        user = actor(request)
        async with bounded_project_form(
            request, max_file_bytes=MAX_PLANNER_SOURCE_BYTES, field_bytes=MAX_PAYLOAD_BYTES,
            overhead_bytes=_MULTIPART_OVERHEAD_BYTES, max_fields=1, lock=_SOURCE_UPLOAD,
        ) as form:
            upload = form.get("file")
            review = form.get("review")
            if len(form.multi_items()) != 2 or not isinstance(upload, UploadFile) or not isinstance(review, str):
                raise HTTPException(422, "Supply the route review and one original file.")
            if upload.size == 0:
                raise HTTPException(422, "The original file is empty.")
            if upload.size is not None and upload.size > MAX_PLANNER_SOURCE_BYTES:
                raise HTTPException(413, "The original file exceeds the project source size limit.")
            filename = _source_filename(upload)
            payload = parse_project_json(review, model, lambda exc: HTTPException(422, "Invalid project trajectory request."))
            return await save_reviewed(user, payload, (filename, upload.file))

    @router.get(_SOURCE_PATH, response_class=Response, tags=["Swarm Trajectories"], responses={
        200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
    })
    def download_trajectory_original(request: Request, project_id: _ProjectId, workspace_generation: _Revision,
                                     resource_id: _ResourceId, revision: _Revision):
        """Download the original attached to the reviewed revision in the current project."""
        actor(request)
        try:
            service = deps.get_project_service(create=False)
            source, stream = open_reviewed_trajectory_source(service, project_id, workspace_generation, resource_id, revision)
        except RevisionConflict:
            raise HTTPException(409, "The project changed. Review it again before downloading.") from None
        except LookupError:
            raise HTTPException(404, "This route revision has no original file.") from None
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            raise HTTPException(503, "The original file could not be verified.") from None
        suffix = "." + source["name"].rsplit(".", 1)[-1].lower()
        response = show_file_response(stream, _SOURCE_MEDIA.get(suffix, "application/octet-stream"), source["name"])
        response.headers.update({
            "Content-Length": str(source["size_bytes"]), "ETag": f'"{source["sha256"]}"',
            "X-Content-Type-Options": "nosniff",
        })
        return response
