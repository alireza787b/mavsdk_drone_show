"""Admin-only desired-project library; never selects or activates a runtime."""
from __future__ import annotations

from receiver_publication_worker import notify_configuration_saved

import re
import sqlite3
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from starlette.concurrency import run_in_threadpool

from auth_runtime import require_admin_request
from api_routes.project_bundle_transfer import add_bundle_transfer_routes
from api_routes.project_parameter_profiles import add_parameter_profile_routes
from api_routes.project_library_review import add_library_review_routes
from api_routes.project_station_snapshot import station_snapshot_router
from api_routes.project_request_body import read_project_body
from api_routes.project_workspace import add_workspace_routes
from api_routes.receiver_settings_preset import add_receiver_settings_routes
from station_software_update import StationSoftwareUpdates
from api_routes.project_settings_preset import add_settings_preset_routes
from src.project_data.workspace import selection_generation
from src.project_data.contracts import RevisionConflict, identifier
from src.project_data.resources import ExtensionReviewRequired, configuration_envelope
from src.project_data.library_review import list_saved_projects
from src.settings.swarm_policy import SwarmPolicyError
from src.settings.precision_move_policy import PrecisionMovePolicyError


_ADMIN_DETAIL = "Admin role required for project maintenance."
_ETAG = re.compile(r'"project:([A-Za-z0-9][A-Za-z0-9_.-]{0,79}):fleet-plan:([1-9][0-9]*):([0-9a-f]{64})(?::w([1-9][0-9]{0,18}))?"\Z')
_SAFE_LOCATIONS = {"body", "name", "request_id", "configuration", "fleet", "swarm", "origin"}


class ProjectConfigurationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    fleet: list[dict]
    swarm: list[dict]
    origin: dict | None
    schema_version: int | None = Field(default=None, ge=1, le=2)

    def envelope(self, reviewed: dict | None = None) -> dict:
        return configuration_envelope(self.model_dump(exclude={"schema_version"}),
                                      requested_version=self.schema_version, reviewed=reviewed)


class ProjectCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: UUID
    name: str = Field(min_length=1, max_length=160)
    configuration: ProjectConfigurationRequest

    @field_validator("request_id", mode="before")
    @classmethod
    def request_identity(cls, value):
        if not isinstance(value, str):
            raise ValueError("Expected a UUID request identity")
        return UUID(value)


_CONFIGURATION_SCHEMA = ProjectConfigurationRequest.model_json_schema()
_CREATE_SCHEMA = ProjectCreateRequest.model_json_schema()
# Manual bounded parsing retains schema documentation without FastAPI reading
# the request body before authorization. This one nested model is primitive.
_CREATE_SCHEMA["properties"]["configuration"] = _CONFIGURATION_SCHEMA
_CREATE_SCHEMA.pop("$defs", None)


def _actor(request: Request) -> str:
    context = require_admin_request(request, detail=_ADMIN_DETAIL)
    for key in ("username", "token_id"):
        value = context.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise HTTPException(status_code=403, detail=_ADMIN_DETAIL)


def _invalid(exc: ValueError | None = None) -> HTTPException:
    detail = {"message": "Invalid project configuration."}
    if isinstance(exc, ValidationError):
        # Only the policy's fixed relationship messages may cross this boundary;
        # input values, other validator context and arbitrary field names may not.
        policy_errors = [error.get("ctx", {}).get("error") for error in exc.errors(include_input=False, include_url=False)]
        messages = [str(error) for error in policy_errors if isinstance(error, (SwarmPolicyError, PrecisionMovePolicyError))]
        if messages:
            detail["settings_errors"] = messages
        detail["errors"] = [
            {"loc": [part if isinstance(part, int) or part in _SAFE_LOCATIONS else "field"
                     for part in error["loc"]], "type": error["type"]}
            for error in exc.errors(include_input=False, include_context=False, include_url=False)[:100]
        ]
    return HTTPException(status_code=422, detail=detail)


async def _body(request: Request, model):
    return await read_project_body(request, model, _invalid)


def _service(deps, *, create: bool = False):
    try:
        return deps.get_project_service(create=create)
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        raise HTTPException(status_code=503, detail="Project storage unavailable.") from None


def _required_service(deps):
    service = _service(deps)
    if service is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return service


def _configuration_record(service, project_id):
    try:
        identifier(project_id)
    except ValueError:
        raise _invalid() from None
    try:
        record = service.get_resource(project_id, "fleet-plan")
        if record is None:
            raise LookupError("Project has no fleet plan")
        return record
    except LookupError:
        raise HTTPException(status_code=404, detail="Project configuration not found.") from None
    except (ValueError, RuntimeError, OSError, sqlite3.Error):
        raise HTTPException(status_code=503, detail="Project storage unavailable.") from None


def _etag(record, generation=0):
    suffix = f":w{generation}" if generation else ""
    return f'"project:{record["project_id"]}:fleet-plan:{record["revision"]}:{record["digest"]}{suffix}"'


def _configuration_response(mode, record):
    return {
        "mode": mode,
        "configuration": record,
        "metadata": {
            "project_id": record["project_id"], "desired_revision": record["revision"],
            "desired_digest": record["digest"], "authority": "project_catalog",
            "scope": "desired_data_only",
        },
        "operational_adoption": False,
    }


def create_project_router(deps) -> APIRouter:
    router = APIRouter(prefix="/api/v1/system/projects", tags=["Project library"])
    router.include_router(station_snapshot_router(
        lambda: Path(deps.BASE_DIR), deps.project_mode, lambda: deps._project_service_provider.paths,
        require_admin_request, prefix="/station", active_store=getattr(deps, "active_station_store", None),
    ))
    add_workspace_routes(router, deps=deps, actor=_actor, service=lambda: _service(deps), read_body=_body)
    add_receiver_settings_routes(router, deps, _actor, _body)
    add_parameter_profile_routes(router, actor=_actor, service=lambda: _service(deps))
    add_settings_preset_routes(
        router, actor=_actor, service=lambda: _service(deps), read_body=_body,
        gcs_settings=lambda: getattr(getattr(deps, "background_services", None), "gcs_settings", {}),
        paths=lambda: deps._project_service_provider.paths,
        defaults=lambda: (StationSoftwareUpdates(deps.Params.GCS_COMMAND_STATE_DIR, deps.BASE_DIR).defaults_references()
                          if getattr(getattr(deps, "Params", None), "GCS_COMMAND_STATE_DIR", None) else (None, None)),
        mode=deps.project_mode, on_saved=lambda: notify_configuration_saved(deps),
        gcs_inherited=lambda: getattr(getattr(deps, "background_services", None), "gcs_inherited_settings", {}),
    )
    add_bundle_transfer_routes(router, actor=_actor, service=lambda **kwargs: _service(deps, **kwargs))
    add_library_review_routes(router, actor=_actor, required_service=lambda: _required_service(deps), read_body=_body)

    @router.get("")
    def list_projects(request: Request, response: Response, archived: bool = False):
        _actor(request)
        service = _service(deps)
        try:
            projects = list_saved_projects(service.catalog, archived=archived) if service is not None else []
        except (OSError, RuntimeError, sqlite3.Error, ValueError):
            raise HTTPException(status_code=503, detail="Project storage unavailable.") from None
        result = {"mode": deps.project_mode, "initialized": service is not None,
                  "projects": projects, "operational_adoption": False}
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.post("", status_code=201, openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": _CREATE_SCHEMA}}},
    })
    async def create_project(request: Request, response: Response):
        actor = _actor(request)
        body = await _body(request, ProjectCreateRequest)
        service = await run_in_threadpool(_service, deps, create=True)
        if service is None:
            raise HTTPException(status_code=503, detail="Project storage unavailable.")
        try:
            imported = await run_in_threadpool(service.import_snapshot, body.name, [{
                "domain": "fleet-plan",
                "payload": body.configuration.envelope(),
                "assets": [],
            }], actor=actor, new_project_id=str(body.request_id))
        except sqlite3.IntegrityError as exc:
            if getattr(exc, "sqlite_errorcode", None) in {
                sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY, sqlite3.SQLITE_CONSTRAINT_UNIQUE,
            }:
                raise HTTPException(status_code=409, detail={
                    "message": "Project creation identity already exists; look up its configuration.",
                    "recovery_url": f"/api/v1/system/projects/{body.request_id}/configuration",
                }) from None
            raise HTTPException(status_code=503, detail="Project storage unavailable.") from None
        except RevisionConflict:
            raise HTTPException(status_code=409, detail="Project configuration changed; review again.") from None
        except ValueError as exc:
            raise _invalid(exc) from None
        except (OSError, RuntimeError, sqlite3.Error):
            raise HTTPException(status_code=503, detail="Project storage unavailable.") from None
        record = imported["resources"][0]
        response.headers["ETag"] = _etag(record)
        return {"project": imported["project"], **_configuration_response(deps.project_mode, record)}

    @router.get("/{project_id}/configuration")
    def get_configuration(project_id: str, request: Request, response: Response):
        _actor(request)
        service = _required_service(deps)
        generation = selection_generation(service.catalog)
        record = _configuration_record(service, project_id)
        response.headers["ETag"] = _etag(record, generation)
        response.headers["Cache-Control"] = "no-store"
        return _configuration_response(deps.project_mode, record)

    @router.put("/{project_id}/configuration", openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {"schema": _CONFIGURATION_SCHEMA}}},
    })
    async def put_configuration(project_id: str, request: Request, response: Response):
        actor = _actor(request)
        reviewed = request.headers.get("if-match")
        if reviewed is None:
            raise HTTPException(status_code=428, detail="Review the configuration and provide its exact If-Match ETag.")
        parsed = _ETAG.fullmatch(reviewed)
        if parsed is None or parsed[1] != project_id:
            raise HTTPException(status_code=409, detail="Project configuration changed; review again.")
        body = await _body(request, ProjectConfigurationRequest)
        service = await run_in_threadpool(_required_service, deps)
        record = await run_in_threadpool(_configuration_record, service, project_id)
        generation = int(parsed[4] or 0)
        if reviewed != _etag(record, generation):
            raise HTTPException(status_code=409, detail="Project configuration changed; review again.")
        try:
            # The editor changes configuration fields. Keep the reviewed revision's
            # attachments and references when publishing its successor.
            envelope = body.envelope(record["payload"])
            updated = await run_in_threadpool(
                service.save_resource, project_id, "fleet-plan", envelope["data"],
                schema_version=envelope["schema_version"],
                expected_revision=record["revision"], actor=actor,
                asset_digests=tuple(record["assets"]), references=record["references"],
                expected_workspace_generation=generation,
            )
        except RevisionConflict:
            raise HTTPException(status_code=409, detail="Project configuration changed; review again.") from None
        except LookupError:
            raise HTTPException(status_code=404, detail="Project configuration not found.") from None
        except ExtensionReviewRequired as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except ValueError as exc:
            raise _invalid(exc) from None
        except (OSError, RuntimeError, sqlite3.Error):
            raise HTTPException(status_code=503, detail="Project storage unavailable.") from None
        notify_configuration_saved(deps)
        response.headers["ETag"] = _etag(updated, generation)
        return _configuration_response(deps.project_mode, updated)

    return router
