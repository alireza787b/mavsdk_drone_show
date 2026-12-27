"""Core GCS FastAPI routes for health, telemetry, and heartbeats."""

import sqlite3
import time
from contextlib import nullcontext
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import JSONResponse

from auth_runtime import authorize_websocket
from node_boot_status import get_all_node_boot_statuses, handle_node_boot_status_post
from presence import build_presence_snapshot, resolve_presence_thresholds
from fleet_telemetry_snapshot import fleet_telemetry_snapshot
from px4_preflight_relay import monotonic_ms
from observation_stream import LatestObservationPublisher, serve_observations
from schemas import (
    HealthCheckResponse,
    FleetActionReadinessResponse,
    FleetActionReadinessTarget,
    HeartbeatData,
    HeartbeatPostResponse,
    HeartbeatRequest,
    HeartbeatResponse,
    HeartbeatSnapshotResponse,
    NativeConfigurationStatus,
    DataSettingsSummary,
    NetworkStatus,
    NetworkStatusResponse,
    NodeBootStatusPostResponse,
    NodeBootStatusReport,
    NodeBootStatusResponse,
    TelemetryResponse,
    TelemetrySnapshotResponse,
)

_PROCESS_START_MONOTONIC = time.monotonic()


def _data_settings_summary(deps: Any, hw_id: str, heartbeat: dict[str, Any], online: bool):
    """Join station publication ownership with accepted native readback."""
    lifecycle = ((heartbeat.get("network_info") or {}).get("native_lifecycle")
                 if isinstance(heartbeat, dict) else None)
    worker = getattr(deps, "configuration_publication", None)
    receiver_state = (worker.status().get("receivers", {}).get(str(hw_id))
                      if worker is not None else None)
    if not online:
        state = "last_seen" if lifecycle else "unknown"
        return DataSettingsSummary(state=state, label="Last seen" if lifecycle else "Unknown", stage="waiting" if lifecycle else "unknown",
                                   reason="offline", detail="Aircraft is offline; waiting for fresh confirmation.",
                                   can_resync=receiver_state in {"available", "unavailable", "review_required"})
    if receiver_state == "review_required":
        return DataSettingsSummary(state="review", label="Review", stage="review", reason="receiver_review",
                                   detail="Receiver identity or station assignment needs review.", can_resync=True)
    if receiver_state != "available" or not isinstance(lifecycle, dict):
        return DataSettingsSummary(state="pending", label="Pending", stage="checking", reason="assignment_check",
                                   detail="Checking the current station assignment.", can_resync=True)
    running = lifecycle.get("running") or {}
    desired = lifecycle.get("desired") or {}
    same_scope = bool(running.get("scope") and running.get("scope") == desired.get("scope"))
    same_content = bool(same_scope and running.get("digest") and running.get("digest") == desired.get("digest"))
    consumers = lifecycle.get("verified_consumers") or []
    if lifecycle.get("state") == "active" and same_content and running.get("boot_id") and consumers:
        return DataSettingsSummary(state="current", label="Synced", stage="synced", reason="verified",
                                   detail="Assigned data and settings are active.", can_resync=True,
                                   expected=desired, received=True, running=True,
                                   verified_consumers=consumers,
                                   settings_override_keys=lifecycle.get("settings_override_keys") or [])
    if lifecycle.get("state") in {"recovery_required", "stopped"} or lifecycle.get("delivery_state") in {"review_required", "access_denied"}:
        return DataSettingsSummary(state="review", label="Review", stage="review", reason="receiver_state",
                                   detail=lifecycle.get("reason") or "Receiver data and settings need review.", can_resync=True)
    return DataSettingsSummary(state="pending", label="Pending", stage="activating", reason="activation",
                               detail="Station assignment is waiting for active receiver readback.", can_resync=True,
                               expected=desired or None, received=bool(lifecycle.get("selected")), running=bool(running))


def _build_health_check_response(deps: Any) -> HealthCheckResponse:
    running = getattr(deps, "running_gcs_software", None)
    if running is not None:
        running = running.model_copy(update={"repository": None, "source_ref": None})
    return HealthCheckResponse(
        status="ok",
        timestamp=int(time.time() * 1000),
        uptime_seconds=max(0.0, time.monotonic() - _PROCESS_START_MONOTONIC),
        version=deps.MDS_VERSION,
        running_software=running,
    )


def _build_typed_telemetry_response(deps: Any, response: Response | None = None) -> TelemetryResponse:
    from overview_display_policy import resolve_overview_display_policy

    telemetry_data = fleet_telemetry_snapshot(deps)
    online_count = len([
        drone for drone in telemetry_data.values()
        if drone and drone.get("telemetry_available", True)
    ])
    if response is not None:
        response.headers["X-MDS-Server-Time"] = str(int(time.time() * 1000))

    return TelemetryResponse(
        telemetry=telemetry_data,
        total_drones=len(telemetry_data),
        online_drones=online_count,
        timestamp=int(time.time() * 1000),
        display_policy=resolve_overview_display_policy(getattr(deps, "Params", None)),
    )


def _build_fleet_action_readiness_response(
    deps: Any,
    target_drone_ids: list[str],
) -> FleetActionReadinessResponse:
    """Return fresh, target-scoped flight-readiness evidence."""

    requested = list(
        dict.fromkeys(
            str(item or "").strip()
            for item in target_drone_ids
            if str(item or "").strip()
        )
    )
    now = time.time()
    heartbeats = deps.get_all_heartbeats()
    configured_ids = {
        str(item.get("hw_id"))
        for item in (deps.load_config() or [])
        if item.get("hw_id") not in (None, "")
    }
    data_lock = getattr(deps, "data_lock", None)
    if data_lock is not None:
        with data_lock:
            telemetry_rows = {
                str(key): dict(value or {})
                for key, value in (deps.telemetry_data_all_drones or {}).items()
            }
            telemetry_success_times = {
                str(key): value
                for key, value in (getattr(deps, "last_telemetry_time", {}) or {}).items()
            }
    else:
        telemetry_rows = {
            str(key): dict(value or {})
            for key, value in (deps.telemetry_data_all_drones or {}).items()
        }
        telemetry_success_times = {
            str(key): value
            for key, value in (getattr(deps, "last_telemetry_time", {}) or {}).items()
        }
    telemetry_by_hw_id: dict[str, dict[str, Any]] = {}
    success_time_by_hw_id: dict[str, Any] = {}
    for key, row in telemetry_rows.items():
        hw_id = str(row.get("hw_id") or key)
        telemetry_by_hw_id[hw_id] = row
        if key in telemetry_success_times:
            success_time_by_hw_id[hw_id] = telemetry_success_times[key]
        elif hw_id in telemetry_success_times:
            success_time_by_hw_id[hw_id] = telemetry_success_times[hw_id]

    thresholds = resolve_presence_thresholds(deps.Params)
    targets: list[FleetActionReadinessTarget] = []
    for hw_id in requested:
        telemetry = telemetry_by_hw_id.get(hw_id, {})
        heartbeat = heartbeats.get(hw_id, {}) if isinstance(heartbeats.get(hw_id), dict) else {}
        presence = build_presence_snapshot(
            hw_id=hw_id,
            heartbeat=heartbeat,
            telemetry=telemetry,
            telemetry_success_time=success_time_by_hw_id.get(hw_id),
            configured=hw_id in configured_ids,
            now=now,
            thresholds=thresholds,
        )
        # A heartbeat proves companion presence, but readiness fields are
        # authoritative only while their telemetry sample is recent.
        live = bool(presence.get("telemetry_recent"))
        telemetry_available = bool(
            telemetry and telemetry.get("telemetry_available", True)
        )
        ready_value = telemetry.get("is_ready_to_arm")
        ready_to_arm = ready_value if isinstance(ready_value, bool) else None
        targets.append(
            FleetActionReadinessTarget(
                hw_id=hw_id,
                configured=hw_id in configured_ids,
                live=live,
                telemetry_available=telemetry_available,
                ready_to_arm=ready_to_arm,
                ready=bool(live and telemetry_available and ready_to_arm is True),
                presence_state=str(presence.get("state") or "unknown"),
                telemetry_age_sec=presence.get("telemetry_age_sec"),
            )
        )
    ready_target_count = sum(item.ready for item in targets)
    unavailable_target_ids = [item.hw_id for item in targets if not item.ready]
    return FleetActionReadinessResponse(
        target_drone_ids=requested,
        all_targets_ready=bool(requested) and ready_target_count == len(requested),
        ready_target_count=ready_target_count,
        unavailable_target_ids=unavailable_target_ids,
        targets=targets,
        timestamp=int(now * 1000),
    )


def _build_heartbeat_response(deps: Any) -> HeartbeatResponse:
    heartbeats_dict = deps.get_all_heartbeats()
    drones_config = deps.load_config()
    config_lookup = {str(drone["hw_id"]): drone for drone in drones_config}
    config_hw_ids = set(config_lookup)

    current_time = time.time()
    thresholds = resolve_presence_thresholds(deps.Params)
    heartbeats_list = []
    state_counts: dict[str, int] = {}

    data_lock = getattr(deps, "data_lock", None)
    telemetry_rows = getattr(deps, "telemetry_data_all_drones", {}) or {}
    telemetry_success_times = getattr(deps, "last_telemetry_time", {}) or {}
    if data_lock is not None:
        with data_lock:
            telemetry_rows = {str(key): dict(value or {}) for key, value in telemetry_rows.items()}
            telemetry_success_times = {str(key): value for key, value in telemetry_success_times.items()}
    else:
        telemetry_rows = {str(key): dict(value or {}) for key, value in telemetry_rows.items()}
        telemetry_success_times = {str(key): value for key, value in telemetry_success_times.items()}

    all_hw_ids = sorted(config_hw_ids | {str(key) for key in heartbeats_dict} | set(telemetry_rows))
    for hw_id in all_hw_ids:
        hb_data = heartbeats_dict.get(str(hw_id), {}) if isinstance(heartbeats_dict.get(str(hw_id)), dict) else {}
        last_timestamp = hb_data.get("timestamp", 0)
        presence = build_presence_snapshot(
            hw_id=hw_id,
            heartbeat=hb_data,
            telemetry=telemetry_rows.get(str(hw_id), {}),
            telemetry_success_time=telemetry_success_times.get(str(hw_id)),
            configured=str(hw_id) in config_hw_ids,
            now=current_time,
            thresholds=thresholds,
        )
        is_online = bool(presence["fresh"])
        presence_state = str(presence["state"])
        heartbeat_age_sec = presence.get("heartbeat_age_sec")
        state_counts[presence_state] = state_counts.get(presence_state, 0) + 1

        ip_value = hb_data.get("ip")
        if ip_value is not None:
            ip_value = str(ip_value).strip()
        if ip_value in {"", "unknown", "n/a", "none", None}:
            ip_value = config_lookup.get(str(hw_id), {}).get("ip", "unknown")

        heartbeat_obj = HeartbeatData(
            hw_id=str(hw_id),
            pos_id=int(hb_data.get("pos_id", 0)),
            ip=str(ip_value) if ip_value else "unknown",
            detected_pos_id=hb_data.get("detected_pos_id"),
            runtime_mode=hb_data.get("runtime_mode"),
            last_heartbeat=last_timestamp,
            online=is_online,
            heartbeat_age_sec=heartbeat_age_sec,
            presence_state=presence_state,
            presence=presence,
            native_lifecycle=(hb_data.get("network_info") or {}).get("native_lifecycle"),
            data_settings=hb_data.get("data_settings"),
        )
        heartbeat_obj.data_settings = _data_settings_summary(deps, str(hw_id), hb_data, is_online)
        heartbeats_list.append(heartbeat_obj)

    online_count = len([heartbeat for heartbeat in heartbeats_list if heartbeat.online])
    return HeartbeatResponse(
        heartbeats=heartbeats_list,
        total_drones=len(heartbeats_list),
        online_count=online_count,
        state_counts=state_counts,
        timestamp=int(time.time() * 1000),
    )


def _build_network_status_response(deps: Any) -> NetworkStatusResponse:
    # The accepted heartbeat snapshot contains slot, identity and GCS receipt
    # time together. The interface-details feed has a different owner/shape.
    now_ms = int(time.time() * 1000)
    live_ms = resolve_presence_thresholds(deps.Params).live_sec * 1000
    slots = {}
    for hw_id, heartbeat in deps.get_all_heartbeats().items():
        slot = heartbeat.get("pos_id")
        received = heartbeat.get("received_at_gcs_ms")
        if type(slot) is not int or slot < 1 or type(received) is not int or not 0 < received <= now_ms:
            continue
        key = str(slot)
        if key in slots and received <= slots[key].last_check:
            continue
        slots[key] = NetworkStatus(
            hw_id=str(hw_id), pos_id=slot, ip=heartbeat.get("ip") or "unknown",
            reachable=now_ms - received <= live_ms, last_check=received,
        )
    return NetworkStatusResponse(
        network_status=slots, total_drones=len(slots),
        reachable_count=sum(row.reachable for row in slots.values()), timestamp=now_ms,
    )


def _build_node_boot_status_response() -> NodeBootStatusResponse:
    nodes = get_all_node_boot_statuses()
    return NodeBootStatusResponse(
        nodes=nodes,
        total_nodes=len(nodes),
        timestamp=int(time.time() * 1000),
    )


def _configured_node_metadata(deps: Any) -> dict[str, dict[str, Any]]:
    loader = getattr(deps, "load_config", None)
    if not callable(loader):
        return {}
    try:
        rows = loader()
    except Exception as exc:
        raise ValueError(f"Unable to load fleet configuration for node boot status: {exc}") from exc
    if not isinstance(rows, list):
        return {}

    configured: dict[str, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict):
            value = row.get("hw_id")
            pos_id = row.get("pos_id")
            ip = row.get("ip")
        else:
            value = getattr(row, "hw_id", None)
            pos_id = getattr(row, "pos_id", None)
            ip = getattr(row, "ip", None)
        text = str(value if value is not None else "").strip()
        if text:
            configured[text] = {
                "pos_id": pos_id,
                "ip": str(ip).strip() if ip not in (None, "") else None,
            }
    return configured


def _accept_node_boot_status(deps: Any, report: NodeBootStatusReport, request: Request) -> NodeBootStatusPostResponse:
    client_ip = request.client.host if request.client else None
    configured_nodes = _configured_node_metadata(deps)
    if not configured_nodes:
        raise ValueError("Node boot status requires configured fleet hardware IDs")
    node_config = configured_nodes.get(str(report.hw_id).strip())
    if not node_config:
        raise ValueError(f"Node boot status rejected for unconfigured hw_id={report.hw_id}")

    configured_pos_id = node_config.get("pos_id")
    try:
        configured_pos_id = int(configured_pos_id) if configured_pos_id not in (None, "") else None
    except (TypeError, ValueError):
        configured_pos_id = None
    if report.pos_id is not None and configured_pos_id is not None and int(report.pos_id) != configured_pos_id:
        raise ValueError(
            f"Node boot status rejected for hw_id={report.hw_id}: pos_id does not match fleet configuration"
        )

    configured_ip = str(node_config.get("ip") or "").strip() or None
    if report.ip and configured_ip and report.ip.strip() != configured_ip:
        raise ValueError(
            f"Node boot status rejected for hw_id={report.hw_id}: ip does not match fleet configuration"
        )
    source_ip_matched = bool(configured_ip and client_ip == configured_ip)
    identity_trust = "source_ip_matched" if source_ip_matched else "config_bound"
    result = handle_node_boot_status_post(
        hw_id=report.hw_id,
        pos_id=configured_pos_id if configured_pos_id is not None else report.pos_id,
        ip=configured_ip or report.ip or client_ip,
        runtime_mode=report.runtime_mode,
        phase=report.phase,
        status=report.status,
        message=report.message,
        source=report.source,
        timestamp=report.timestamp,
        allowed_hw_ids=set(configured_nodes),
        identity_trust=identity_trust,
        source_ip_matched=source_ip_matched,
    )
    return NodeBootStatusPostResponse(
        success=True,
        message="Node boot status received",
        node=result["node"],
        server_time=int(time.time() * 1000),
    )


def _configuration_heartbeat(deps, heartbeat, request):
    info = heartbeat.network_info
    if not isinstance(info, dict) or "native_lifecycle" not in info:
        return info
    safe_info = dict(info)
    raw = safe_info.pop("native_lifecycle")
    registry = getattr(deps, "fleet_candidate_registry", None)
    if registry is None:
        return safe_info
    try:
        # The token identity is station-owned evidence, never a body claim.
        status = NativeConfigurationStatus.model_validate({**raw, "machine_token_id": None})
        if (status.hw_id, status.runtime_mode) != (heartbeat.hw_id, heartbeat.runtime_mode):
            return safe_info
        authenticated = bool(getattr(getattr(request.state, "mds_auth_settings", None), "api_auth_enabled", False))
        context = getattr(request.state, "mds_auth_context", {}) or {}
        with registry.enrolled_receiver(status.hw_id, runtime_mode=status.runtime_mode, load_config=deps.load_config,
                                       require_unique_machine_principal=authenticated) as (candidate, _):
            if candidate.node_uuid != status.node_uuid:
                return safe_info
            principal = (context.get("token") or {}).get("id")
            if authenticated and (context.get("kind") != "bearer" or "drone" not in context.get("scopes", ())
                                  or principal != candidate.machine_token_id):
                return safe_info
            safe_info["native_lifecycle"] = status.model_copy(
                update={"machine_token_id": principal if authenticated else None}).model_dump(mode="json")
    except (TypeError, ValueError, RuntimeError, sqlite3.Error, OSError):
        return safe_info
    return safe_info


def _accept_heartbeat(deps: Any, heartbeat: HeartbeatRequest, request: Request) -> HeartbeatPostResponse:
    client_ip = request.client.host if request.client else None
    heartbeat_ip = heartbeat.ip.strip() if heartbeat.ip else None
    if heartbeat_ip in {"", "unknown", "n/a", "none"}:
        heartbeat_ip = None
    observed_ip = heartbeat_ip or client_ip

    network_info = _configuration_heartbeat(deps, heartbeat, request)
    heartbeat_result = deps.handle_heartbeat_post(
        pos_id=heartbeat.pos_id,
        hw_id=heartbeat.hw_id,
        detected_pos_id=heartbeat.detected_pos_id,
        ip=observed_ip,
        timestamp=heartbeat.timestamp,
        network_info=network_info,
        runtime_mode=heartbeat.runtime_mode,
    )

    observer = getattr(deps, "observe_fleet_candidate_heartbeat", None)
    if heartbeat_result.get("accepted", True) and callable(observer):
        try:
            authenticated = getattr(getattr(request.state, "mds_auth_settings", None), "api_auth_enabled", False)
            auth = getattr(request.state, "mds_auth_context", {}) or {}
            principal = ((auth.get("token") or {}).get("id")
                         if authenticated and auth.get("kind") == "bearer" and "drone" in auth.get("scopes", ()) else None)
            native = (network_info or {}).get("native_lifecycle") or {}
            boot = (native.get("running") or {}).get("boot_id") if principal and native.get("machine_token_id") == principal else None
            trust = {"machine_token_id": principal, "process_boot_id": boot} if principal else {}
            observer(
                {
                    "pos_id": heartbeat.pos_id,
                    "hw_id": heartbeat.hw_id,
                    "detected_pos_id": heartbeat.detected_pos_id,
                    "ip": observed_ip,
                    "timestamp": heartbeat.timestamp,
                    "network_info": network_info,
                    "runtime_mode": heartbeat.runtime_mode,
                },
                **trust,
            )
        except Exception as exc:  # pragma: no cover - heartbeat acceptance remains primary
            deps.log_system_error(f"Fleet candidate heartbeat observation failed: {exc}", "fleet_enrollment")

    return HeartbeatPostResponse(
        success=True,
        accepted=heartbeat_result.get("accepted", True),
        message=heartbeat_result.get("message", "Heartbeat received"),
        server_time=int(time.time() * 1000),
    )


def create_core_router(deps: Any) -> APIRouter:
    router = APIRouter()
    telemetry_publisher = LatestObservationPublisher(
        lambda: _build_typed_telemetry_response(deps).model_dump(mode="json"),
        lambda body: {"type": "telemetry", "timestamp": body["timestamp"], "data": body["telemetry"]},
        interval=0.5,
        modern_fields=lambda body: {"display_policy": body["display_policy"]},
    )
    heartbeat_publisher = LatestObservationPublisher(
        lambda: _build_heartbeat_response(deps).model_dump(mode="json"),
        lambda body: {"type": "heartbeat", "timestamp": body["timestamp"], "data": body["heartbeats"]},
        interval=2.0,
    )

    @router.get("/api/v1/system/health", response_model=HealthCheckResponse, tags=["System"])
    @router.get("/ping", response_model=HealthCheckResponse, tags=["System"])
    @router.get("/health", response_model=HealthCheckResponse, tags=["System"])
    async def health_check():
        return _build_health_check_response(deps)

    @router.get("/api/v1/fleet/telemetry", response_model=TelemetrySnapshotResponse | TelemetryResponse, tags=["Telemetry"])
    async def get_telemetry_typed(response: Response, protocol_version: int = Query(0, ge=0, le=1)):
        if protocol_version == 1:
            return JSONResponse(
                telemetry_publisher.current().http_body(),
                headers={"X-MDS-Server-Time": str(int(time.time() * 1000)),
                         "X-MDS-Server-Monotonic": str(monotonic_ms())},
            )
        return _build_typed_telemetry_response(deps, response=response)

    @router.get("/api/v1/fleet/aircraft/{hw_id}/px4-arming-report", tags=["Telemetry"])
    async def get_px4_report_details(hw_id: str, revision: str = Query(..., min_length=24, max_length=24)):
        lock = getattr(deps, 'telemetry_lock', None) or getattr(deps, 'data_lock', None)
        with lock if lock is not None else nullcontext():
            cache = (deps.telemetry_data_all_drones.get(hw_id) or {}).get('_px4_preflight_cache', {})
            for deadline, verdict, reasons in cache.values():
                if deadline > monotonic_ms() and revision == verdict['revision'] and reasons is not None:
                    return {"revision": revision, "mode_problems": reasons}
        return {"revision": revision, "mode_problems": None}

    @router.get(
        "/api/v1/fleet/action-readiness",
        response_model=FleetActionReadinessResponse,
        tags=["Telemetry"],
    )
    async def get_fleet_action_readiness(
        target_drone_ids: list[str] = Query(..., min_length=1, max_length=100),
    ):
        return _build_fleet_action_readiness_response(deps, target_drone_ids)

    @router.websocket("/ws/telemetry")
    async def websocket_telemetry(websocket: WebSocket):
        auth_context = await authorize_websocket(websocket)
        if auth_context is None:
            return
        await websocket.accept()
        deps.log_system_event("Telemetry WebSocket client connected", "INFO", "websocket")
        if websocket.query_params.get('px4_reports') == '1':
            await websocket.send_json({'type': 'px4_clock', 'monotonic_ms': monotonic_ms()})
        try:
            requested_interval_ms = int(websocket.query_params.get("interval_ms", "1000"))
        except (TypeError, ValueError):
            requested_interval_ms = 1000
        stream_interval_sec = max(0.5, min(requested_interval_ms / 1000.0, 6.0))

        try:
            await serve_observations(
                websocket, telemetry_publisher, interval=stream_interval_sec, auth_context=auth_context,
            )
        finally:
            deps.log_system_event("Telemetry WebSocket client disconnected", "INFO", "websocket")

    @router.post("/api/v1/fleet/heartbeats", response_model=HeartbeatPostResponse, tags=["Heartbeat"])
    async def post_heartbeat(heartbeat: HeartbeatRequest, request: Request):
        try:
            return _accept_heartbeat(deps, heartbeat, request)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/v1/fleet/node-boot-status", response_model=NodeBootStatusPostResponse, tags=["Fleet"])
    async def post_node_boot_status(report: NodeBootStatusReport, request: Request):
        try:
            return _accept_node_boot_status(deps, report, request)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/v1/fleet/node-boot-status", response_model=NodeBootStatusResponse, tags=["Fleet"])
    async def get_node_boot_status():
        return _build_node_boot_status_response()

    @router.get("/api/v1/fleet/heartbeats", response_model=HeartbeatSnapshotResponse | HeartbeatResponse, tags=["Heartbeat"])
    async def get_heartbeats(protocol_version: int = Query(0, ge=0, le=1)):
        if protocol_version == 1:
            return JSONResponse(heartbeat_publisher.current().http_body())
        return _build_heartbeat_response(deps)

    @router.get("/api/v1/fleet/network-status", response_model=NetworkStatusResponse, tags=["Heartbeat"])
    async def get_network_status():
        return _build_network_status_response(deps)

    @router.websocket("/ws/heartbeats")
    async def websocket_heartbeats(websocket: WebSocket):
        auth_context = await authorize_websocket(websocket)
        if auth_context is None:
            return
        await websocket.accept()
        deps.log_system_event("Heartbeat WebSocket client connected", "INFO", "websocket")

        try:
            await serve_observations(websocket, heartbeat_publisher, auth_context=auth_context)
        finally:
            deps.log_system_event("Heartbeat WebSocket client disconnected", "INFO", "websocket")

    return router
