"""Station-wide current project, independent of any aircraft assignment."""
import sqlite3

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from src.project_data.contracts import RevisionConflict
from src.project_data.workspace import WorkspaceReviewRequired, choose_workspace, read_workspace


class WorkspaceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1, max_length=80)
    candidate_etag: str | None = Field(default=None, max_length=100)


def add_workspace_routes(router, *, deps, actor, service, read_body):
    def report(response, state):
        response.headers.update({"Cache-Control": "no-store", "ETag": state["etag"]})
        return {**state, "mode": deps.project_mode, "operational_adoption": False}

    @router.get("/current")
    def current_workspace(request: Request, response: Response):
        actor(request)
        store = service()
        try:
            return report(response, read_workspace(store.catalog if store else None))
        except (OSError, RuntimeError, ValueError, sqlite3.Error):
            raise HTTPException(503, "Station project could not be read.") from None

    @router.put("/current", openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": WorkspaceSelection.model_json_schema()},
    }}})
    async def set_current_workspace(request: Request, response: Response):
        user = actor(request)
        tag = request.headers.get("If-Match")
        if not tag:
            raise HTTPException(428, "Review the current station project first.")
        data = await read_body(request, WorkspaceSelection)
        store = await run_in_threadpool(service)
        if store is None:
            raise HTTPException(404, "Saved project not found.")
        try:
            state = await run_in_threadpool(choose_workspace, store, data.project_id,
                                            expected_tag=tag, candidate_etag=data.candidate_etag, actor=user)
        except WorkspaceReviewRequired:
            raise HTTPException(428, "Review the backup again before restoring it.") from None
        except RevisionConflict:
            raise HTTPException(409, "Project changed. Review the current project again.") from None
        except LookupError:
            raise HTTPException(404, "Saved project not found.") from None
        except ValueError:
            raise HTTPException(422, "Choose a valid project with a complete fleet plan.") from None
        except (OSError, RuntimeError, sqlite3.Error):
            raise HTTPException(503, "Station project could not be confirmed. Check the current project.") from None
        return report(response, state)
