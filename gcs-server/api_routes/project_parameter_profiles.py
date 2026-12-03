"""Admin access to parameter profiles archived in the selected project."""

import sqlite3

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from api_routes.project_request_body import read_project_body
from src.project_data.bundle_manifest import BundleError
from src.project_data.bundles import MAX_RESOURCES
from src.project_data.contracts import MAX_REVISION, PayloadTooLarge, RevisionConflict, canonical_bytes
from src.project_data.parameter_profile import (
    PARAMETER_PROFILE_DOMAIN, PortableParameterProfile, ProfileId, profile_resource_id,
)
from src.project_data.workspace import selection


class ProjectProfileSummary(BaseModel):
    profile_id: ProfileId
    name: str
    revision: int
    entry_count: int = Field(ge=1, le=4096)


class ProjectProfileList(BaseModel):
    project_id: str | None
    project_name: str | None
    workspace_generation: int
    profiles: list[ProjectProfileSummary]


class ProjectProfileDetail(BaseModel):
    project_id: str
    workspace_generation: int
    revision: int
    profile: PortableParameterProfile


class ProjectProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: str = Field(min_length=1, max_length=80)
    expected_generation: int = Field(ge=0, le=MAX_REVISION)
    expected_revision: int = Field(ge=0, le=MAX_REVISION)
    profile: PortableParameterProfile


_PATH = "/current/parameter-profiles"
_DETAIL = _PATH + "/{profile_id}"
_READ_ERRORS = (ValueError, sqlite3.Error, OSError, RuntimeError)
# The response model registers the same nested profile components with FastAPI.
_UPDATE_SCHEMA = ProjectProfileUpdate.model_json_schema(ref_template="#/components/schemas/{model}")
_UPDATE_SCHEMA.pop("$defs")


def _list_profiles(store):
    if store is None:
        return {"project_id": None, "project_name": None, "workspace_generation": 0, "profiles": []}
    catalog = store.catalog
    with catalog._transaction(write=False):
        generation, project_id = selection(catalog)
        project = catalog._db.execute("SELECT name FROM projects WHERE project_id=?", (project_id,)).fetchone()
        # Decode and verify the full typed document on detail reads. SQLite can
        # project this menu without moving every profile's entries into Python.
        rows = catalog._db.execute(
            """SELECT c.resource_id, c.revision,
                      json_type(r.payload, '$.schema_version') AS version_type,
                      json_extract(r.payload, '$.schema_version') AS schema_version,
                      json_extract(r.payload, '$.data.profile_id') AS profile_id,
                      json_extract(r.payload, '$.data.name') AS name,
                      json_array_length(r.payload, '$.data.entries') AS entry_count
               FROM current_revisions c JOIN revisions r USING (project_id, domain, resource_id, revision)
               WHERE c.project_id=? AND c.domain=? LIMIT ?""",
            (project_id, PARAMETER_PROFILE_DOMAIN, MAX_RESOURCES + 1),
        ).fetchall()
        if len(rows) > MAX_RESOURCES:
            raise ValueError("Too many profiles in the project catalog")
        profiles = []
        for row in rows:
            summary = ProjectProfileSummary.model_validate({key: row[key] for key in ProjectProfileSummary.model_fields})
            if (row["version_type"] != "integer" or row["schema_version"] != 1
                    or profile_resource_id(summary.profile_id) != row["resource_id"]):
                raise ValueError("Unsupported profile schema or mismatched identity in project catalog")
            profiles.append(summary.model_dump())
    profiles.sort(key=lambda item: (item["name"].casefold(), item["profile_id"]))
    return {"project_id": project_id, "project_name": project["name"] if project else None,
            "workspace_generation": generation, "profiles": profiles}


def _current_profile(store, profile_id):
    if store is None:
        return None, 0, None
    with store.catalog._transaction(write=False):
        generation, project_id = selection(store.catalog)
        record = None
        if project_id:
            record = store.get_resource(project_id, PARAMETER_PROFILE_DOMAIN, resource_id=profile_resource_id(profile_id))
        return project_id, generation, record


def _detail(project_id, generation, record):
    return {"project_id": project_id, "workspace_generation": generation,
            "revision": record["revision"], "profile": record["payload"]["data"]}


def _save(store, data, user):
    profile = data.profile.model_dump(mode="json", exclude_none=True)
    project_id, generation, record = _current_profile(store, profile["profile_id"])
    if (project_id != data.project_id or generation != data.expected_generation
            or (record["revision"] if record else 0) != data.expected_revision):
        raise RevisionConflict("Project or parameter profile changed since review")
    if record is None or canonical_bytes(record["payload"]["data"]) != canonical_bytes(profile):
        record = store.save_resource(
            project_id, PARAMETER_PROFILE_DOMAIN, profile, actor=user, resource_id=profile_resource_id(profile["profile_id"]),
            expected_revision=data.expected_revision or None, expected_workspace_generation=generation,
        )
    return _detail(project_id, generation, record)


def _invalid_update(exc):
    if isinstance(exc, ValidationError):
        error = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        location = error["loc"]
        # Never echo an unrecognized input field or value in a validation response.
        if location[:2] == ("profile", "entries") and len(location) > 2 and isinstance(location[2], int):
            return HTTPException(422, f"Parameter entry {location[2] + 1}: {error['msg']}")
        if len(location) >= 2 and location[0] == "profile" and location[1] in PortableParameterProfile.model_fields:
            return HTTPException(422, f"Profile {location[1]}: {error['msg']}")
    return HTTPException(422, "Invalid project parameter profile request.")


def add_parameter_profile_routes(router, *, actor, service):
    @router.get(_PATH, response_model=ProjectProfileList)
    def list_parameter_profiles(request: Request, response: Response):
        actor(request)
        response.headers["Cache-Control"] = "no-store"
        try:
            return _list_profiles(service())
        except _READ_ERRORS:
            raise HTTPException(503, "Project parameter profiles could not be read.") from None

    @router.get(_DETAIL, response_model=ProjectProfileDetail, response_model_exclude_none=True)
    def get_parameter_profile(profile_id: ProfileId, request: Request, response: Response):
        actor(request)
        response.headers["Cache-Control"] = "no-store"
        try:
            project_id, generation, record = _current_profile(service(), profile_id)
        except _READ_ERRORS:
            raise HTTPException(503, "Project parameter profile could not be read.") from None
        if record is None:
            raise HTTPException(404, "Parameter profile not found in the selected project.")
        return _detail(project_id, generation, record)

    @router.put(_DETAIL, response_model=ProjectProfileDetail, response_model_exclude_none=True,
                openapi_extra={"requestBody": {"required": True, "content": {
                    "application/json": {"schema": _UPDATE_SCHEMA},
                }}})
    async def save_parameter_profile(profile_id: ProfileId, request: Request, response: Response):
        user = actor(request)
        data = await read_project_body(request, ProjectProfileUpdate, _invalid_update)
        if profile_id != data.profile.profile_id:
            raise HTTPException(422, "Profile ID differs from the selected profile.")
        response.headers["Cache-Control"] = "no-store"
        store = await run_in_threadpool(service)
        try:
            return await run_in_threadpool(_save, store, data, user)
        except RevisionConflict:
            raise HTTPException(409, "Project or parameter profile changed. Reload and review the current profile.") from None
        except (BundleError, PayloadTooLarge):
            raise HTTPException(413, "The project backup cannot accommodate this profile.") from None
        except _READ_ERRORS:
            raise HTTPException(503, "Project parameter profile could not be saved.") from None
