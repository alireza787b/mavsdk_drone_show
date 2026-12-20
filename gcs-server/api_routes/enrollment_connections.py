"""Inspect or approve one optional backup path for an enrolled board."""
import asyncio
from contextlib import contextmanager
import sqlite3
import time

from fastapi import HTTPException, Request, Response
from pydantic import ValidationError

from auth_runtime import require_admin_request
from fleet_candidates import FleetCandidateConflictError, FleetCandidateNotFoundError
from receiver_publication_worker import notify_configuration_saved
from src.endpoint_probe import probe_service_identity_result as probe_service_identity
from src.enrollment_endpoints import (
    ConnectionObservation, ConnectionProbeRequest, ConnectionProbeResult, ConnectionReview, ConnectionUpdate,
)
from src.gcs_api_routes import GCS_FLEET_CANDIDATE_CONNECTIONS_ROUTE_TEMPLATE


@contextmanager
def connection_operation(request, response):
    auth = require_admin_request(request, detail="Admin access is required to review aircraft connection settings.")
    response.headers["Cache-Control"] = "no-store"
    try:
        yield auth.get("username") or auth.get("token_id") or "admin"
    except FleetCandidateNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except FleetCandidateConflictError as exc:
        raise HTTPException(409, str(exc)) from None
    except (OSError, sqlite3.Error, ValueError):
        raise HTTPException(503, "Aircraft connection settings could not be read.") from None


def _include_telemetry_observation(review, deps):
    telemetry = getattr(deps, "telemetry_data_all_drones", None)
    if not review.enabled or telemetry is None:
        return review
    with deps.telemetry_lock:
        row = telemetry.get(review.hw_id) or {}
        receipt = row.get("connection")
        current = row.get("telemetry_available") is True
    if receipt is None:
        return review
    try:
        observation = ConnectionObservation.model_validate(receipt)
    except ValidationError:
        return review
    approved_address = review.backup_ip if observation.path == "backup" else review.primary_ip
    if observation.revision != review.revision or observation.address != approved_address:
        return review
    return review.model_copy(update={"observation": observation, "observation_current": current})


def add_enrollment_connection_routes(router, deps):
    route = GCS_FLEET_CANDIDATE_CONNECTIONS_ROUTE_TEMPLATE

    def identify(address):
        return asyncio.run(probe_service_identity(address, deps.Params.drone_api_port))

    @router.get(route, response_model=ConnectionReview, tags=["Fleet Enrollment"])
    def inspect(candidate_id: str, request: Request, response: Response):
        with connection_operation(request, response):
            review = deps.fleet_candidate_registry.inspect_connections(candidate_id)
            result = _include_telemetry_observation(review, deps)
            response.headers["X-MDS-Server-Time"] = str(time.time_ns() // 1_000_000)
            return result

    @router.post(route + "/probe", response_model=ConnectionProbeResult, tags=["Fleet Enrollment"])
    def probe(candidate_id: str, payload: ConnectionProbeRequest, request: Request, response: Response):
        with connection_operation(request, response):
            return deps.fleet_candidate_registry.probe_connection(candidate_id, payload, identify=identify)

    @router.put(route, response_model=ConnectionReview, tags=["Fleet Enrollment"])
    def save(candidate_id: str, payload: ConnectionUpdate, request: Request, response: Response):
        with connection_operation(request, response) as actor:
            result = deps.fleet_candidate_registry.save_connections(candidate_id, payload, identify=identify, actor=actor)
            notify_configuration_saved(deps)
            return result
