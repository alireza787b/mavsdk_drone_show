"""Station-local selection of a portable node preset for one enrolled receiver."""
import sqlite3
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from fleet_candidates import FleetCandidateConflictError
from src.project_data.contracts import MAX_REVISION
from src.project_data.settings_preset import SETTINGS_PRESET_DOMAIN, preset_resource_id
from src.project_data.workspace import selection
from src.settings.node_env_api import DroneEnvReviewRequest, ExpectedNodeIdentity


class Receiver(ExpectedNodeIdentity):
    hw_id: str = Field(pattern=r"^[1-9][0-9]*$", max_length=32)
    candidate_id: str = Field(min_length=1, max_length=512)


class StagedPreset(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    stage_id: str = Field(min_length=1, max_length=80)
    project_id: str = Field(min_length=1, max_length=80)
    workspace_generation: int = Field(ge=1, le=MAX_REVISION)
    revision: int = Field(ge=1, le=MAX_REVISION)
    receiver: Receiver


class StageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    receiver: Receiver
    project_id: str = Field(min_length=1, max_length=80)
    expected_generation: int = Field(ge=1, le=MAX_REVISION)
    expected_revision: int = Field(ge=1, le=MAX_REVISION)
    expected_stage_id: str | None = Field(max_length=80)


class StageView(BaseModel):
    receiver: Receiver
    project_id: str | None
    workspace_generation: int
    revision: int
    staged: StagedPreset | None


class FleetNodeReviewRequest(DroneEnvReviewRequest):
    staged_preset: StagedPreset | None = None


def _save_stage(db, save, actor, receiver, identity, head, staged, entries):
    expected = (save.project_id, save.expected_generation, save.expected_revision)
    if (save.receiver != receiver or expected != head or not entries
            or save.expected_stage_id != (staged.stage_id if staged else None)):
        raise HTTPException(409, "Aircraft enrollment, project or staged preset changed. Reload and review.")
    if staged and (staged.project_id, staged.workspace_generation, staged.revision) == head:
        return staged
    project_id, generation, revision = head
    stage_id = str(uuid4())
    db.execute("""INSERT INTO receiver_settings_presets
        (runtime_mode,hw_id,candidate_id,node_uuid,stage_id,project_id,workspace_generation,revision,actor)
        VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(runtime_mode,hw_id,candidate_id,node_uuid) DO UPDATE SET
        stage_id=excluded.stage_id,project_id=excluded.project_id,workspace_generation=excluded.workspace_generation,
        revision=excluded.revision,actor=excluded.actor""", (*identity, stage_id, *head, actor))
    return StagedPreset(stage_id=stage_id, project_id=project_id, workspace_generation=generation,
                        revision=revision, receiver=receiver)


def _snapshot(deps, hw_id, *, save=None, actor=None, remove_tag=None, reviewed=None, updates=None):
    """Check station intent at dispatch. Native PATCH fences identity and file baseline at publication."""
    try:
        service = deps.get_project_service(create=False)
        if service is None:
            raise HTTPException(409, "Open a project before reviewing its aircraft preset.")
        catalog = service.catalog
        enrollment = deps.fleet_candidate_registry.enrolled_receiver(
            hw_id, runtime_mode=deps.project_mode, load_config=deps.load_config)
        with enrollment as (candidate, configured), catalog._transaction(write=save is not None or remove_tag is not None):
            receiver = Receiver(hw_id=hw_id, candidate_id=candidate.candidate_id,
                                node_uuid=candidate.node_uuid, runtime_mode=candidate.runtime_mode)
            generation, project_id = selection(catalog)
            record = service.get_resource(project_id, SETTINGS_PRESET_DOMAIN,
                                          resource_id=preset_resource_id("node")) if project_id else None
            revision = record["revision"] if record else 0
            entries = record["payload"]["data"]["entries"] if record else {}
            head = (project_id, generation, revision)
            identity = (receiver.runtime_mode, hw_id, receiver.candidate_id, receiver.node_uuid)
            row = catalog._db.execute("""SELECT stage_id,project_id,workspace_generation,revision
                FROM receiver_settings_presets WHERE runtime_mode=? AND hw_id=? AND candidate_id=? AND node_uuid=?""",
                identity).fetchone()
            staged = StagedPreset(receiver=receiver, **dict(row)) if row else None
            if save is not None:
                staged = _save_stage(catalog._db, save, actor, receiver, identity, head, staged, entries)
            if remove_tag is not None:
                if staged is None or remove_tag != f'"{staged.stage_id}"':
                    raise HTTPException(409, "The staged aircraft preset changed. Reload and review.")
                catalog._db.execute("DELETE FROM receiver_settings_presets WHERE stage_id=?", (staged.stage_id,))
                staged = None
            if reviewed is not None:
                reviewed_head = (reviewed.project_id, reviewed.workspace_generation, reviewed.revision)
                if (staged != reviewed or reviewed_head != head or not updates
                        or any(name not in entries or entries[name] != value for name, value in updates.items())):
                    raise HTTPException(409, "The staged aircraft preset changed. Reload and review the current proposal.")
            return StageView(receiver=receiver, project_id=project_id, workspace_generation=generation,
                             revision=revision, staged=staged), configured
    except FleetCandidateConflictError as exc:
        raise HTTPException(409, str(exc)) from None
    except (OSError, sqlite3.Error, LookupError, ValueError, RuntimeError):
        raise HTTPException(503, "Aircraft enrollment or project storage is unavailable.") from None


def checked_receiver_config(deps, hw_id, reviewed, updates):
    return _snapshot(deps, hw_id, reviewed=reviewed, updates=updates)[1]


def add_receiver_settings_routes(router, deps, actor, read_body):
    path = "/current/settings-preset/receiver/{hw_id}"
    schema = StageRequest.model_json_schema()
    schema["properties"]["receiver"] = schema.pop("$defs")["Receiver"]

    @router.get(path, response_model=StageView)
    def receiver_settings(hw_id: str, request: Request, response: Response):
        actor(request)
        response.headers["Cache-Control"] = "no-store"
        return _snapshot(deps, hw_id)[0]

    @router.put(path, response_model=StageView, openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": schema}}}})
    async def stage_settings(hw_id: str, request: Request, response: Response):
        user = actor(request)
        save = await read_body(request, StageRequest)
        response.headers["Cache-Control"] = "no-store"
        view, _ = await run_in_threadpool(_snapshot, deps, hw_id, save=save, actor=user)
        return view

    @router.delete(path, response_model=StageView, openapi_extra={"parameters": [{
        "name": "If-Match", "in": "header", "required": True, "schema": {"type": "string"},
        "description": "Quoted stage ID returned by the receiver preset review.",
    }]})
    def remove_staged_settings(hw_id: str, request: Request, response: Response):
        actor(request)
        tag = request.headers.get("If-Match")
        if not tag:
            raise HTTPException(428, "Reload the staged preset before removing it.")
        response.headers["Cache-Control"] = "no-store"
        return _snapshot(deps, hw_id, remove_tag=tag)[0]
