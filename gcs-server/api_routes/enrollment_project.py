"""Connect a reviewed enrollment to one project definition, independently of device state."""
from __future__ import annotations

from receiver_publication_worker import notify_configuration_saved

import sqlite3
import time

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from auth_runtime import require_admin_request
from fleet_candidates import FleetCandidateConflictError, FleetCandidateNotFoundError
from receiver_publication import current_publication
from schemas import FleetCandidateState, FleetConfigurationRecoveryRequest
from src.security.auth import _token_record_is_active, build_auth_service
from src.gcs_api_routes import GCS_FLEET_CANDIDATE_ROUTE_TEMPLATE
from src.project_data.contracts import RevisionConflict, content_digest
from src.project_data.resources import FleetEntry
from src.project_data.workspace import read_workspace

_ROUTE = GCS_FLEET_CANDIDATE_ROUTE_TEMPLATE + "/project-definition"
_RECOVERY = GCS_FLEET_CANDIDATE_ROUTE_TEMPLATE + "/configuration-recovery"
_NO_STORE = {"Cache-Control": "no-store"}


def project_actor(request):
    auth = require_admin_request(request, detail="Admin access is required to save project definitions.")
    actor = auth.get("username") or auth.get("token_id")
    if not isinstance(actor, str) or not actor.strip():
        raise HTTPException(403, "Admin access is required to save project definitions.")
    return actor.strip()


def _context(deps, candidate):
    if candidate.runtime_mode != deps.project_mode:
        return None, None, None, {"state": "other_mode"}
    service = deps.get_project_service(create=False)
    workspace = read_workspace(service.catalog if service else None)
    project = workspace["project"]
    if project is None:
        return None, None, None, {"state": "no_project"}
    record = service.get_resource(project["project_id"], "fleet-plan")
    if record is None:
        raise HTTPException(409, "The current project has no fleet definition.")
    data = record["payload"]["data"]
    hw_id = str(candidate.hw_id)
    row = next((item for item in data["fleet"] if str(item["hw_id"]) == hw_id), None)
    tag = content_digest([deps.project_mode, project["project_id"], workspace["generation"],
                          record["revision"], record["digest"], candidate.candidate_id, candidate.node_uuid, hw_id], ())
    detail = {"state": "defined" if row else "missing", "hw_id": hw_id, "review": tag,
              "definition": row, "candidate_id": candidate.candidate_id}
    return service, workspace, record, detail


def review_definition(deps, candidate):
    return _context(deps, candidate)[3]


def reviewed_project_scope(deps, reviewed):
    """Check the existing project-link review while the enrollment decision owns the receiver."""
    if reviewed is None:
        return None

    def scope(candidate):
        try:
            _, workspace, record, detail = _context(deps, candidate)
        except (HTTPException, sqlite3.Error, OSError, ValueError, RuntimeError):
            return None  # The physical enrollment can commit independently of the project link.
        if detail.get("review") == reviewed:
            return {"project_id": record["project_id"], "workspace_generation": workspace["generation"]}
        return None

    return scope


def save_enrolled_definition(deps, candidate, reviewed, actor):
    """A retry can recognize a matching definition without repeating enrollment."""
    service, workspace, record, detail = _context(deps, candidate)
    if candidate.registration_state != FleetCandidateState.ACCEPTED:
        raise HTTPException(409, "Enroll this aircraft before saving its definition.")
    if not reviewed or detail.get("review") != reviewed:
        raise HTTPException(409, "Mission Config changed. Review this aircraft again.")
    if detail["state"] == "defined":
        return detail
    plan = record["payload"]["data"]
    hw_id = detail["hw_id"]
    old_id = candidate.replacement_target_hw_id
    if old_id and str(old_id) != hw_id and any(str(row["hw_id"]) == str(old_id) for row in plan["fleet"]):
        raise HTTPException(409, "Review the previous aircraft and its slot in Mission Config.")
    matches = [item for item in deps.load_config() if str(item.get("hw_id")) == hw_id]
    if len(matches) != 1 or str(matches[0].get("pos_id")) != str(candidate.replacement_target_pos_id):
        raise HTTPException(409, "The enrolled aircraft or its station slot changed. Review Mission Config.")
    source = matches[0]
    # New enrollments use native station transport fields. Descriptive project
    # fields on an existing definition are never replaced by station readback.
    values = {key: source[key] for key in FleetEntry.model_fields if key in source}
    for key in ("mavlink_port", "baudrate"):
        if isinstance(values.get(key), str) and values[key].isdecimal():
            values[key] = int(values[key])
    row = FleetEntry.model_validate(values).model_dump(exclude_none=True)
    if any(r["pos_id"] == row["pos_id"] or r["ip"] == row["ip"] for r in plan["fleet"]):
        raise HTTPException(409, "This slot or address belongs to another project aircraft. Review Mission Config.")
    service.save_configuration(record["project_id"], [*plan["fleet"], row], plan["swarm"], plan["origin"],
                               actor=actor, expected_revision=record["revision"],
                               expected_workspace_generation=workspace["generation"], schema_version=record["payload"]["schema_version"])
    return {"state": "defined", "hw_id": hw_id, "definition": row}


def _configuration_recovery_review(deps, candidate):
    _, workspace, record, detail = _context(deps, candidate)
    if candidate.registration_state != FleetCandidateState.ACCEPTED or detail["state"] != "defined":
        raise HTTPException(409, "Link this enrolled aircraft to its selected project first.")
    result = {"project_id": record["project_id"], "workspace_generation": workspace["generation"],
              "candidate_id": candidate.candidate_id, "node_uuid": candidate.node_uuid,
              "hw_id": str(candidate.hw_id), "runtime_mode": candidate.runtime_mode,
              "machine_token_id": candidate.machine_token_id}
    return {**result, "review": content_digest([detail["review"], result], ())}


def _current_recovery_receipt(deps, request, candidate_id, payload, reviewed, actor):
    def validate_principal(token_id):
        auth = build_auth_service()
        if not auth.settings.api_auth_enabled:
            raise FleetCandidateConflictError("Enable machine API authentication before changing its credential.")
        token = next((token for token in auth.store.list_tokens() if token["id"] == token_id), None)
        if token is None or "drone" not in token["scopes"] or not _token_record_is_active(token, now_epoch=int(time.time())):
            raise FleetCandidateConflictError("Choose an active credential with drone access.")

    def review_scope(candidate):
        current = _configuration_recovery_review(deps, candidate)
        if current["review"] != reviewed:
            raise RevisionConflict("Aircraft credential or project changed. Review configuration recovery again.")
        return {key: current[key] for key in ("project_id", "workspace_generation")}

    candidate, scope = deps.fleet_candidate_registry.recover_configuration_scope(
        candidate_id, payload, reviewed=reviewed, review_scope=review_scope, load_config=deps.load_config,
        validate_principal=validate_principal, actor=actor)

    def verify_current(current):
        if (current.candidate_id, current.node_uuid, current.machine_token_id) != (
                candidate.candidate_id, candidate.node_uuid, candidate.machine_token_id):
            raise RevisionConflict("This receiver has changed. Review configuration recovery again.")

    # Publication may be resumed after this receipt by the startup worker or an
    # authorized reconnect. Never repeat the physical/credential decision.
    notify_configuration_saved(deps)
    result = current_publication(deps, candidate.hw_id,
        authenticated=bool(getattr(getattr(request.state, "mds_auth_settings", None), "api_auth_enabled", False)),
        authorize=verify_current, expected_scope=(scope["project_id"], scope["workspace_generation"]))
    projection = result["projection"]
    return {**scope, "candidate_id": candidate.candidate_id, "node_uuid": candidate.node_uuid,
            "hw_id": str(candidate.hw_id), "runtime_mode": candidate.runtime_mode,
            "machine_token_id": candidate.machine_token_id, "request_id": str(payload.request_id),
            "intent_id": result["intent_id"],
            **{key: projection[key] for key in ("deployment_id", "incarnation", "revision", "digest")}}


def add_enrollment_project_routes(router, deps):
    @router.get(_RECOVERY, tags=["Fleet Enrollment"])
    def review_configuration_recovery(candidate_id: str, request: Request):
        project_actor(request)
        try:
            candidate = deps.get_fleet_candidate(candidate_id)
            return JSONResponse(_configuration_recovery_review(deps, candidate), headers=_NO_STORE)
        except FleetCandidateNotFoundError:
            raise HTTPException(404, "Aircraft enrollment was not found.", headers=_NO_STORE) from None
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            raise HTTPException(503, "Aircraft recovery review could not be read.", headers=_NO_STORE) from None

    @router.put(_RECOVERY, tags=["Fleet Enrollment"])
    def confirm_configuration_recovery(candidate_id: str, request: Request, payload: FleetConfigurationRecoveryRequest):
        actor = project_actor(request)
        reviewed = request.headers.get("if-match", "").strip('"')
        if not reviewed:
            raise HTTPException(428, "Review configuration recovery first.", headers=_NO_STORE)
        try:
            return JSONResponse(_current_recovery_receipt(deps, request, candidate_id, payload, reviewed, actor), headers=_NO_STORE)
        except FleetCandidateNotFoundError:
            raise HTTPException(404, "Aircraft enrollment was not found.", headers=_NO_STORE) from None
        except (FleetCandidateConflictError, RevisionConflict) as exc:
            raise HTTPException(409, str(exc), headers=_NO_STORE) from None
        except (LookupError, sqlite3.Error, OSError, ValueError, RuntimeError):
            raise HTTPException(503, "Check the saved configuration recovery before retrying.", headers=_NO_STORE) from None


    @router.get(_ROUTE, tags=["Fleet Enrollment"])
    def review(candidate_id: str, request: Request):
        project_actor(request)
        try:
            candidate = deps.get_fleet_candidate(candidate_id)
            return JSONResponse(review_definition(deps, candidate), headers=_NO_STORE)
        except FleetCandidateNotFoundError:
            raise HTTPException(404, "Aircraft enrollment was not found.") from None
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            raise HTTPException(503, "Mission Config could not be read.") from None

    @router.put(_ROUTE, tags=["Fleet Enrollment"])
    def finish_link(candidate_id: str, request: Request):
        actor = project_actor(request)
        review = request.headers.get("if-match", "").strip('"')
        if not review:
            raise HTTPException(428, "Review the project definition first.")
        try:
            result = save_enrolled_definition(deps, deps.get_fleet_candidate(candidate_id), review, actor)
            notify_configuration_saved(deps)
            return result
        except FleetCandidateNotFoundError:
            raise HTTPException(404, "Aircraft enrollment was not found.") from None
        except (RevisionConflict, ValueError):
            raise HTTPException(409, "Review the aircraft definition in Mission Config.") from None
        except (sqlite3.Error, OSError, RuntimeError):
            raise HTTPException(503, "Mission Config could not be updated.") from None
