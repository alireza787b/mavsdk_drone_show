"""Shared tracked command submission helpers for GCS routes and internal services."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Mapping
from contextlib import nullcontext
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from src.command_execution_contract import independent_takeoff

from station_custom_show import station_custom_show_dir
from station_skybrush import selected_skybrush
from command_tracker import (
    CommandCompletionAuthority,
    CommandIdempotencyConflictError,
)
from command_execution_policy import (
    CommandSubmissionAuthority,
    CommandSubmissionPolicyError,
    enforce_command_submission_policy,
    mission_is_recovery,
)
from command_submission_coordinator import (
    CommandSubmissionCapacityError,
    CommandSubmissionUnavailableError,
    SubmissionReservation,
)
from command_submission_pipeline import (
    TrackedSubmissionWork,
    build_submission_receipt,
    ensure_sitl_callback_endpoint_matches,
    record_command_acknowledgements,
    run_tracked_submission,
    terminalize_submission_failure,
)
from schemas import (
    CommandSubmissionReceipt,
    SubmitCommandRequest,
)
from target_command_payloads import per_target_payload_digests, validate_per_target_payloads
from swarm_configuration_guard import configuration_lock
_ensure_sitl_callback_endpoint_matches = ensure_sitl_callback_endpoint_matches


def _get_telemetry_record_for_hw_id(
    telemetry_snapshot: Dict[Any, Dict[str, Any]],
    hw_id: Any,
) -> Dict[str, Any]:
    """Return telemetry for a drone regardless of whether storage keys are ints or strings."""
    if hw_id in telemetry_snapshot:
        return telemetry_snapshot.get(hw_id) or {}

    normalized_hw_id = str(hw_id)
    if normalized_hw_id in telemetry_snapshot:
        return telemetry_snapshot.get(normalized_hw_id) or {}

    try:
        numeric_hw_id = int(normalized_hw_id)
    except (TypeError, ValueError):
        numeric_hw_id = None

    if numeric_hw_id is not None and numeric_hw_id in telemetry_snapshot:
        return telemetry_snapshot.get(numeric_hw_id) or {}

    return {}


def estimate_max_target_relative_altitude_m(
    deps: Any,
    drones: List[Dict[str, Any]],
    target_hw_ids: List[str],
) -> Optional[float]:
    """Best-effort relative altitude hint for LAND / RTL tracker timeout sizing."""
    if not target_hw_ids:
        return None

    with deps.telemetry_lock:
        telemetry_snapshot = {
            key: (dict(value) if isinstance(value, dict) else value)
            for key, value in deps.telemetry_data_all_drones.items()
        }

    max_relative_altitude_m: Optional[float] = None

    for target_hw_id in target_hw_ids:
        telemetry = _get_telemetry_record_for_hw_id(telemetry_snapshot, target_hw_id)
        try:
            telemetry_relative_altitude_m = float(telemetry.get("relative_altitude_m"))
        except (TypeError, ValueError):
            telemetry_relative_altitude_m = None

        # Timeout sizing is advisory and must never block or delay a LAND/RTL
        # request with per-node network calls. If relative altitude is absent,
        # the tracker policy uses its conservative fallback budget.
        if telemetry_relative_altitude_m is None:
            continue
        relative_altitude_m = max(0.0, telemetry_relative_altitude_m)

        if max_relative_altitude_m is None or relative_altitude_m > max_relative_altitude_m:
            max_relative_altitude_m = relative_altitude_m

    return max_relative_altitude_m


def build_replay_receipt(
    command_status: Dict[str, Any],
) -> CommandSubmissionReceipt:
    """Recover the stable tracking identity without duplicating tracker state."""
    target_drones = list(command_status.get("target_drones") or [])
    command_id = str(command_status["command_id"])
    return CommandSubmissionReceipt(
        accepted_for_tracking=True,
        command_id=command_status["command_id"],
        idempotency_key=command_status.get("idempotency_key"),
        replayed=True,
        mission_type=int(command_status["mission_type"]),
        mission_name=command_status["mission_name"],
        target_drones=target_drones,
        tracking_url=f"/api/v1/commands/{command_id}",
        message=(
            "Recovered the existing tracked command. Monitor the tracking URL "
            "for its current lifecycle state."
        ),
        timestamp=int(time.time() * 1000),
    )


def build_submit_request_fingerprint(
    command: SubmitCommandRequest,
    *,
    per_target_payloads: Mapping[str, Mapping[str, Any]] | None = None,
) -> str:
    payload = command.model_dump(exclude_none=True)
    payload.pop("idempotency_key", None)
    if isinstance(payload.get("target_drone_ids"), list):
        payload["target_drone_ids"] = sorted(
            str(value).strip()
            for value in payload["target_drone_ids"]
            if value not in (None, "")
        )
    if per_target_payloads is not None:
        payload["per_target_payloads"] = per_target_payloads
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


async def submit_tracked_command(
    deps: Any,
    command: SubmitCommandRequest,
    *,
    authority: CommandSubmissionAuthority = CommandSubmissionAuthority.OPERATOR_COMMAND,
    per_target_payloads: Mapping[str, Mapping[str, Any]] | None = None,
) -> CommandSubmissionReceipt:
    """Submit a tracked command using the canonical GCS lifecycle."""
    if getattr(command, "swarm_return_guards", None):
        service = getattr(deps, "swarm_return_service", None)
        if service is None or not service.owns_current_task():
            raise HTTPException(409, "Submit Swarm Return through its reviewed operation")
    mission_type = command.mission_type
    resolved_mission = deps.resolve_mission_type(mission_type)
    if resolved_mission is None or resolved_mission == deps.Mission.UNKNOWN:
        raise HTTPException(
            status_code=400,
            detail="mission_type must identify an executable mission; no command was created",
        )
    try:
        enforce_command_submission_policy(
            resolved_mission,
            command,
            params=deps.Params,
            authority=authority,
        )
    except CommandSubmissionPolicyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    normalized_per_target_payloads = validate_per_target_payloads(
        resolved_mission,
        list(command.target_drone_ids or []),
        per_target_payloads,
    )
    tracker = deps.get_command_tracker()
    command_data = command.model_dump(exclude_none=True)
    dispatch_payload = command.to_drone_payload()
    request_fingerprint = build_submit_request_fingerprint(
        command,
        per_target_payloads=normalized_per_target_payloads,
    )
    idempotency_key = command.idempotency_key
    provisional_timeout_ms = max(
        1_000,
        int(
            getattr(
                deps.Params,
                "GCS_COMMAND_PREPARATION_PROVISIONAL_TIMEOUT_MS",
                300_000,
            )
        ),
    )

    if idempotency_key:
        existing_command = await tracker.lookup_command_by_idempotency_key(
            idempotency_key,
            request_fingerprint=request_fingerprint,
        )
        if existing_command is not None:
            return build_replay_receipt(existing_command)

    if command.smart_swarm is not None:
        from src.smart_swarm_contract import topology_revision
        if command.smart_swarm.revision != topology_revision(deps.load_swarm() or []):
            raise HTTPException(409, "Swarm configuration changed; review the saved layout")
        if set(command.target_drone_ids or []) != set(command.smart_swarm.expected_hw_ids):
            raise HTTPException(400, "Smart Swarm session and dispatch targets must match")

    trigger_time = command.trigger_time
    operator_label = command.operator_label
    log_suffix = f", operator_label={operator_label}" if operator_label else ""
    deps.log_system_event(
        f"Command received: mission_type={mission_type}, trigger_time={trigger_time}{log_suffix}",
        "INFO",
        "command",
    )

    normalized_target_ids = set(command.target_drone_ids or [])

    if command.auto_global_origin:
        try:
            origin = deps.load_origin()
            if (
                origin
                and origin.get("lat") not in ("", None)
                and origin.get("lon") not in ("", None)
            ):
                origin_payload = {
                    "lat": float(origin["lat"]),
                    "lon": float(origin["lon"]),
                    "alt": float(origin.get("alt", 0)),
                    "timestamp": origin.get("timestamp", ""),
                    "source": origin.get("alt_source", "gcs"),
                }
                command_data["origin"] = origin_payload
                dispatch_payload["origin"] = origin_payload
        except Exception as exc:
            deps.log_system_error(f"Failed to load origin for command: {exc}", "command")

    drones = deps.load_config()
    if not drones:
        raise HTTPException(
            status_code=409,
            detail="Fleet configuration has no drones. No command was dispatched.",
        )

    drones_by_hw_id: Dict[str, Dict[str, Any]] = {}
    invalid_hw_ids: List[str] = []
    duplicate_hw_ids: List[str] = []
    for drone in drones:
        hw_id = str(drone.get("hw_id", "")).strip()
        if not hw_id:
            invalid_hw_ids.append("missing")
            continue
        if hw_id in drones_by_hw_id:
            duplicate_hw_ids.append(hw_id)
            continue
        drones_by_hw_id[hw_id] = drone

    if invalid_hw_ids or duplicate_hw_ids or len(drones_by_hw_id) != len(drones):
        duplicate_summary = ", ".join(sorted(set(duplicate_hw_ids))) or "none"
        raise HTTPException(
            status_code=409,
            detail=(
                "Fleet configuration has invalid or duplicate hardware identities; "
                f"duplicate hardware IDs: {duplicate_summary}. No command was dispatched."
            ),
        )

    if normalized_target_ids:
        unmatched_target_ids = sorted(normalized_target_ids - set(drones_by_hw_id))
        if unmatched_target_ids:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Unknown target hardware ID(s): "
                    + ", ".join(unmatched_target_ids)
                    + ". No command was dispatched."
                ),
            )
        # Resolve strictly by hardware identity. Position/trajectory slots are
        # intentionally not accepted as command addresses because role swaps
        # can make an unqualified number ambiguous.
        actual_targets = [
            drone for drone in drones
            if str(drone.get("hw_id", "")).strip() in normalized_target_ids
        ]
    else:
        actual_targets = drones

    target_hw_ids = [str(drone["hw_id"]) for drone in actual_targets]

    if resolved_mission == deps.Mission.TAKE_OFF:
        mode = (command_data.get('takeoff_mode') or 'coordinated') if len(target_hw_ids) > 1 else 'independent'
        command_data['takeoff_mode'] = mode
        dispatch_payload['takeoff_mode'] = mode

    if resolved_mission == deps.Mission.SMART_SWARM:
        from smart_swarm_service import build_preview
        from smart_swarm_targets import validate_cluster_targets
        try:
            preview = build_preview(deps)
            assignments = [member for cluster in preview['clusters'] for member in cluster['members']]
            validate_cluster_targets(
                assignments, target_hw_ids,
                excluded=command.smart_swarm.excluded_hw_ids if command.smart_swarm else (),
                references=command.smart_swarm.reference_hw_ids if command.smart_swarm else (),
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(409, str(exc)) from exc

    # Every Smart Swarm launch, including the advanced Swarm page and API
    # clients, receives the same immutable session snapshot.  The dashboard
    # quick-start endpoint supplies an explicit snapshot when it has shown a
    # partial-availability confirmation; ordinary callers are bound here
    # after target resolution so they cannot accidentally run against a
    # later-edited topology.  This is a session/identity boundary only: the
    # node still performs the authoritative airborne and PX4 checks.
    if resolved_mission == deps.Mission.SMART_SWARM and command.smart_swarm is None:
        from src.smart_swarm_contract import (
            SmartSwarmSession,
            normalize_topology,
            topology_revision,
        )

        try:
            assignments = normalize_topology(deps.load_swarm() or [])
            assignment_ids = {member["hw_id"] for member in assignments}
        except (TypeError, ValueError, KeyError) as exc:
            raise HTTPException(
                status_code=409,
                detail=f"Saved Smart Swarm layout is invalid; no command was dispatched: {exc}",
            ) from exc

        missing_assignments = sorted(set(target_hw_ids) - assignment_ids, key=int)
        if missing_assignments:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Smart Swarm target is not present in the saved layout: "
                    + ", ".join(missing_assignments)
                ),
            )
        expected = set(target_hw_ids)
        orphaned_followers = sorted([
            member["hw_id"]
            for member in assignments
            if member["hw_id"] in expected
            and member["follow"] != "0"
            and member["follow"] not in expected
        ], key=int)
        if orphaned_followers:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Smart Swarm target selection omits a required upstream leader: "
                    + ", ".join(orphaned_followers)
                ),
            )
        session = SmartSwarmSession(
            revision=topology_revision(assignments),
            assignments=assignments,
            expected_hw_ids=target_hw_ids,
        )
        command_data["smart_swarm"] = session.model_dump(mode="json")
        dispatch_payload["smart_swarm"] = command_data["smart_swarm"]
    if resolved_mission == deps.Mission.SWARM_TRAJECTORY:
        try:
            status_payload = deps.swarm_trajectory_service.get_processing_status_payload()["status"]
            structure = {
                "swarm_config": {
                    int(drone_id): {"follow": follow_id}
                    for drone_id, follow_id in (status_payload.get("follow_map") or {}).items()
                },
            }
            scope_issues = deps.swarm_trajectory_service.validate_target_scope_for_swarm_trajectory(
                structure=structure,
                processed_drones=status_payload.get("processed_drones") or [],
                target_drone_ids=[int(drone_id) for drone_id in target_hw_ids],
            )
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Swarm Trajectory target scope could not be verified: {exc}",
            ) from exc

        if scope_issues:
            formatted_issues = []
            for issue in scope_issues:
                drone_id = issue.get("drone_id")
                leader_id = issue.get("leader_id")
                issue_code = issue.get("issue")
                if issue_code == "missing_processed_trajectory":
                    formatted_issues.append(
                        f"Drone {drone_id} has no processed trajectory in the active package"
                    )
                elif issue_code == "leader_not_in_active_mission_set":
                    formatted_issues.append(
                        f"Drone {drone_id} requires leader {leader_id} in the same target set"
                    )
                elif issue_code == "missing_swarm_assignment":
                    formatted_issues.append(
                        f"Drone {drone_id} is not present in the current swarm configuration"
                    )
                elif issue_code == "circular_leader_chain":
                    formatted_issues.append(
                        f"Drone {drone_id} has an invalid circular leader chain"
                    )

            raise HTTPException(
                status_code=400,
                detail="Unsafe Swarm Trajectory target set. " + "; ".join(formatted_issues[:4]),
            )

        # File presence and a valid target chain do not establish package
        # freshness. Apply the same canonical validation used by review and
        # publication to every launch, including the implicit all-fleet scope.
        # A subset does not bypass a stale or incomplete package revision.
        try:
            validation = deps.swarm_trajectory_service.get_validation_payload()
            if not isinstance(validation, dict):
                raise ValueError("Validation response is unavailable")
            blockers = validation.get("blockers")
            if not isinstance(blockers, list):
                raise ValueError("Validation blockers are unavailable")
            if any(not isinstance(item, dict) for item in blockers):
                raise ValueError("Validation blockers are malformed")
        except Exception as exc:
            deps.log_system_error(f"Swarm Trajectory validation failed: {exc}", "command")
            raise HTTPException(
                status_code=409,
                detail=("Swarm Trajectory readiness could not be verified. "
                        "Refresh the mission review before starting. No command was dispatched."),
            ) from exc

        if validation.get("success") is not True or validation.get("ready") is not True or blockers:
            reasons = [str(item["message"]) for item in blockers[:4] if item.get("message")]
            reason = "; ".join(reasons) or "Package validation has not confirmed readiness."
            raise HTTPException(
                status_code=409,
                detail=(f"Swarm Trajectory is not ready: {reason} "
                        "Review and regenerate the package before starting. No command was dispatched."),
            )

    if resolved_mission == deps.Mission.SWARM_TRAJECTORY:
        from src.swarm_trajectory_contract import SwarmTrajectoryPackage
        try:
            station_options = {}
            if getattr(deps, 'active_station_store', lambda: None)() is not None:
                service = deps.get_project_service(create=False)
                if service is None:
                    raise ValueError('Managed trajectory station storage is unavailable')
                station_options['station_service'] = service
            package = SwarmTrajectoryPackage.model_validate(await asyncio.to_thread(
                deps.swarm_trajectory_service.get_dispatch_package_payload, target_hw_ids, **station_options))
            if command.swarm_trajectory is not None and command.swarm_trajectory != package:
                raise ValueError('The reviewed trajectory package changed; review it again')
        except Exception as exc:
            raise HTTPException(409, f'Trajectory package could not be bound to this launch: {exc}') from exc
        command_data['swarm_trajectory'] = package.model_dump(mode='json')
        dispatch_payload['swarm_trajectory'] = command_data['swarm_trajectory']

    if resolved_mission == deps.Mission.SMART_SWARM:
        from swarm_start_readiness import require_start_admissions, require_reference_admissions
        scoped = bool(command.smart_swarm and command.smart_swarm.reference_hw_ids)
        if command.accept_swarm_readiness_advisories is not True or scoped:
            await require_start_admissions(deps, actual_targets, scoped=scoped)
        await require_reference_admissions(deps, command.smart_swarm.reference_hw_ids if command.smart_swarm else [])

    mission_type_int = resolved_mission.value
    launch_preparation_required = (deps.mission_requires_launch_armability_probe(resolved_mission)
                                   and not independent_takeoff(resolved_mission, command_data.get("takeoff_mode")))
    tracking_skybrush_dir = deps.skybrush_dir
    tracking_processed_dir = deps.processed_dir
    tracking_shapes_dir = deps.shapes_dir
    if resolved_mission == deps.Mission.DRONE_SHOW_FROM_CSV:
        try:
            installed = await asyncio.to_thread(selected_skybrush, deps)
            if installed:
                tracking_skybrush_dir = str(installed.raw)
        except HTTPException:
            tracking_skybrush_dir = None
    if resolved_mission == deps.Mission.CUSTOM_CSV_DRONE_SHOW and tracking_shapes_dir:
        try:
            tracking_shapes_dir = str(await asyncio.to_thread(station_custom_show_dir, deps))
        except HTTPException:
            # An unavailable station duration uses the tracker's existing default.
            tracking_shapes_dir = None

    if resolved_mission == deps.Mission.SWARM_TRAJECTORY:
        trajectory_folders = deps.get_swarm_trajectory_folders()
        tracking_processed_dir = trajectory_folders.get("processed", deps.processed_dir)

    tracking_max_relative_altitude_m = None
    if resolved_mission in {deps.Mission.LAND, deps.Mission.RETURN_RTL}:
        tracking_max_relative_altitude_m = estimate_max_target_relative_altitude_m(
            deps,
            drones,
            target_hw_ids,
        )

    fleet_git_completion = (
        resolved_mission is deps.Mission.UPDATE_CODE
        and authority is CommandSubmissionAuthority.FLEET_OPS_GIT_SYNC
    )
    completion_authority = (
        CommandCompletionAuthority.FLEET_GIT_POSTCONDITION
        if fleet_git_completion
        else CommandCompletionAuthority.NODE_CALLBACK
    )

    get_coordinator = getattr(deps, "get_command_submission_coordinator", None)
    if not callable(get_coordinator):
        raise HTTPException(
            status_code=503,
            detail="Tracked command submission service is unavailable; no command was created",
        )
    coordinator = get_coordinator()
    recovery = mission_is_recovery(resolved_mission)
    try:
        reservation: SubmissionReservation = await coordinator.reserve(recovery=recovery)
    except (CommandSubmissionCapacityError, CommandSubmissionUnavailableError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    command_id: Optional[str] = None
    launched = False
    try:
        # Sampling/preflight happens outside this short local transaction.
        # A capture-derived inactive Apply and every generic Smart Swarm Start
        # registration share it, including Starts without an explicit session.
        async with (configuration_lock(deps) if resolved_mission == deps.Mission.SMART_SWARM else nullcontext()):
            if resolved_mission == deps.Mission.SMART_SWARM:
                from src.smart_swarm_contract import topology_revision
                if (command_data.get('smart_swarm') or {}).get('revision') != topology_revision(deps.load_swarm() or []):
                    raise HTTPException(409, 'Swarm configuration changed during Start review; review the saved layout')
            creation_result = await tracker.create_or_replay_command(
                mission_type=mission_type_int,
                target_drones=target_hw_ids,
                params={
                    "trigger_time": trigger_time,
                    **(
                        {"per_target_payload_sha256": per_target_payload_digests(normalized_per_target_payloads)}
                        if normalized_per_target_payloads
                        else {}
                    ),
                    **{
                        k: v
                        for k, v in command_data.items()
                        if k not in [
                            "idempotency_key",
                            "mission_type",
                            "trigger_time",
                            "target_drone_ids",
                            "target_scope",
                        ]
                    },
                },
                timeout_ms=provisional_timeout_ms,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                preparation_required=launch_preparation_required,
                start_preparing=True,
                completion_authority=completion_authority,
            )
        command_id = creation_result.command_id

        if creation_result.replayed:
            await coordinator.release(reservation)
            tracked_status = await tracker.get_status(command_id)
            if tracked_status is None:
                raise HTTPException(
                    status_code=500,
                    detail="Replay-safe command lookup lost tracker state",
                )
            return build_replay_receipt(tracked_status)

        fence = getattr(tracker, "supersede_pending_flight_commands", None)
        if recovery and callable(fence):
            await fence(command_id, target_hw_ids)

        if resolved_mission not in {deps.Mission.TEST_LED, deps.Mission.UPDATE_CODE}:
            for name in ("sequential_return_service", "swarm_return_service"):
                return_service = getattr(deps, name, None)
                if return_service is not None and not return_service.owns_current_task():
                    await return_service.supersede(target_hw_ids)

        dispatch_payload["command_id"] = command_id
        work = TrackedSubmissionWork(
            deps=deps,
            tracker=tracker,
            command_id=command_id,
            command_data=command_data,
            dispatch_payload=dispatch_payload,
            actual_targets=actual_targets,
            target_hw_ids=target_hw_ids,
            resolved_mission=resolved_mission,
            mission_type_int=mission_type_int,
            launch_preparation_required=launch_preparation_required,
            tracking_max_relative_altitude_m=tracking_max_relative_altitude_m,
            tracking_skybrush_dir=tracking_skybrush_dir,
            tracking_processed_dir=tracking_processed_dir,
            tracking_shapes_dir=tracking_shapes_dir,
            per_target_payloads=normalized_per_target_payloads,
            allow_legacy_update_envelope=fleet_git_completion,
        )
        tracked_status = await tracker.get_status(command_id)
        if tracked_status is None:
            raise RuntimeError("New command tracker state disappeared before response")
        try:
            mission_name = deps.Mission(mission_type_int).name
        except ValueError:
            mission_name = f"MISSION_{mission_type}"
        submission_receipt = build_submission_receipt(
            command_id=command_id,
            idempotency_key=idempotency_key,
            mission_type_int=mission_type_int,
            mission_name=mission_name,
            target_hw_ids=target_hw_ids,
        )
        await coordinator.launch(
            reservation,
            command_id=command_id,
            operation_factory=lambda: run_tracked_submission(work),
            on_failure=lambda reason: terminalize_submission_failure(work, reason),
            log_error=lambda message: deps.log_system_error(message, "command"),
        )
        launched = True
        return submission_receipt
    except (Exception, asyncio.CancelledError):
        if not launched:
            await coordinator.release(reservation)
            if command_id is not None:
                await tracker.fail_command_before_dispatch(
                    command_id,
                    "GCS could not start the owned command preparation task",
                )
        raise


__all__ = [
    "CommandIdempotencyConflictError",
    "build_submit_request_fingerprint",
    "build_replay_receipt",
    "estimate_max_target_relative_altitude_m",
    "record_command_acknowledgements",
    "submit_tracked_command",
]
