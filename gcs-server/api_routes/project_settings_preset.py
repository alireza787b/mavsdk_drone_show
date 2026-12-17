"""Portable settings presets in the current project's revision graph."""

import sqlite3
from typing import Literal

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from src.project_data.bundle_manifest import BundleError
from src.project_data.contracts import MAX_REVISION, RevisionConflict
from src.project_data.settings_preset import (
    SETTINGS_PRESET_DOMAIN, PortableSettingsProfile, empty_settings_preset, preset_resource_id, preset_settings,
)
from src.project_data.workspace import selection


class PortableSettingInfo(BaseModel):
    name: str
    title: str
    domain: str
    group_label: str | None = None
    ui_visibility: Literal["operator", "advanced", "diagnostic", "hidden"] = "operator"
    default: str
    value_type: str
    allowed_values: list[str]
    minimum: float | None = None
    exclusive_minimum: float | None = None
    maximum: float | None = None
    params_attribute: str | None = None
    inherited_value: str | None = None


class ProjectSettingsPresetResponse(BaseModel):
    project_id: str | None
    project_name: str | None
    workspace_generation: int
    revision: int
    profile: PortableSettingsProfile
    settings: list[PortableSettingInfo]
    running_entries: dict[str, str] = Field(default_factory=dict)


class ProjectSettingsPresetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1, max_length=80)
    expected_generation: int = Field(ge=0, le=MAX_REVISION)
    expected_revision: int = Field(ge=0, le=MAX_REVISION)
    profile: PortableSettingsProfile


# The shared project reader authorizes before reading a bounded JSON body.
_UPDATE_SCHEMA = ProjectSettingsPresetUpdate.model_json_schema()
_UPDATE_SCHEMA["properties"]["profile"] = _UPDATE_SCHEMA.pop("$defs")["PortableSettingsProfile"]


def _current(service, scope, running_entries, inherited_entries):
    settings = preset_settings(scope)
    if scope == "gcs":
        settings = [{**entry, "inherited_value": inherited_entries.get(entry["name"], entry["default"])}
                    for entry in settings]
    view = {"project_id": None, "project_name": None, "workspace_generation": 0, "revision": 0,
            "profile": empty_settings_preset(scope), "settings": settings,
            "running_entries": {field["name"]: running_entries[field["name"]] for field in settings
                                if scope == "gcs" and field["name"] in running_entries}}
    if service is None:
        return view
    catalog = service.catalog
    with catalog._transaction(write=False):
        generation, project_id = selection(catalog)
        if project_id is not None:
            current = service.get_resource(project_id, SETTINGS_PRESET_DOMAIN, resource_id=preset_resource_id(scope))
            name = catalog._db.execute("SELECT name FROM projects WHERE project_id=?", (project_id,)).fetchone()[0]
            view.update(project_id=project_id, project_name=name, workspace_generation=generation)
            if current:
                view.update(revision=current["revision"], profile=current["payload"]["data"])
    return view


def _save(service, data, actor, scope, running_entries, inherited_entries):
    view = _current(service, scope, running_entries, inherited_entries)
    if (view["project_id"] != data.project_id or view["workspace_generation"] != data.expected_generation
            or view["revision"] != data.expected_revision):
        raise RevisionConflict("Project settings changed since review")
    profile = data.profile.model_dump()
    if view["profile"] == profile:
        return view
    # save_resource checks both the selected workspace and the reviewed head in its write transaction.
    saved = service.save_resource(
        data.project_id, SETTINGS_PRESET_DOMAIN, profile, actor=actor, resource_id=preset_resource_id(scope),
        expected_revision=data.expected_revision or None, expected_workspace_generation=data.expected_generation,
    )
    return {**view, "revision": saved["revision"], "profile": saved["payload"]["data"]}


def add_settings_preset_routes(router, *, actor, service, read_body, gcs_settings, gcs_inherited):
    @router.get("/current/settings-preset", response_model=ProjectSettingsPresetResponse)
    def current_settings_preset(request: Request, response: Response, scope: Literal["node", "gcs"] = "node"):
        actor(request)
        response.headers["Cache-Control"] = "no-store"
        try:
            return _current(service(), scope, gcs_settings(), gcs_inherited())
        except (OSError, RuntimeError, LookupError, ValueError, sqlite3.Error):
            raise HTTPException(503, "Project settings preset could not be read.") from None

    @router.put("/current/settings-preset", response_model=ProjectSettingsPresetResponse, openapi_extra={"requestBody": {"required": True, "content": {
        "application/json": {"schema": _UPDATE_SCHEMA},
    }}})
    async def save_settings_preset(request: Request, response: Response, scope: Literal["node", "gcs"] = "node"):
        user = actor(request)
        data = await read_body(request, ProjectSettingsPresetUpdate)
        response.headers["Cache-Control"] = "no-store"
        if data.profile.scope != scope:
            raise HTTPException(422, "Profile scope differs from the selected settings scope.")
        store = await run_in_threadpool(service)
        try:
            return await run_in_threadpool(_save, store, data, user, scope, gcs_settings(), gcs_inherited())
        except RevisionConflict:
            raise HTTPException(409, "Project or preset changed. Reload and review the current preset.") from None
        except BundleError:
            raise HTTPException(413, "The project backup cannot accommodate this preset.") from None
        except (OSError, RuntimeError, LookupError, ValueError, sqlite3.Error):
            raise HTTPException(503, "Project settings preset could not be saved.") from None
