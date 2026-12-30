# gcs-server/app_fastapi.py
"""
GCS Server FastAPI Application
================================
High-performance FastAPI migration of GCS server with full backward compatibility.
Includes WebSocket support for real-time telemetry, git status, and heartbeats.

Features:
- All 71 endpoints from Flask version
- WebSocket streaming for telemetry, git status, heartbeats
- Async background services (telemetry polling, git polling)
- File upload/download with multipart support
- Pydantic validation for all requests/responses
- OpenAPI documentation at /docs

Author: MAVSDK Drone Show Team
Last Updated: 2025-11-22
"""

import os
import sys
import json
import time
import asyncio
import math
import traceback
import threading
import sqlite3

import httpx
from swarm_height_advisory import update_observed_rtk_fix
from telemetry_observation_order import preserve_observation_order
from fleet_git_poll import poll_git_reports
from fleet_telemetry import FleetTelemetryPoller, index_telemetry_targets
from fleet_telemetry_snapshot import telemetry_connection_matches
from endpoint_policy_source import StationEndpointPolicies
from node_http import NodeHttpClient, configure_node_routing
from typing import Optional, List, Dict, Any
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial

from fastapi import (
    FastAPI, HTTPException, WebSocket, WebSocketDisconnect,
    UploadFile, File, Form, Request, Response, Query, Path as PathParam
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, FileResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

# Import schemas
from schemas import *
from api_errors import DEFAULT_ERROR_RESPONSES, build_error_payload, normalize_validation_errors
from running_software import capture_running_software
from station_software_update import StationSoftwareUpdates
from station_dashboard import StationDashboardVerification

# Configure base directories
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
root_dir = BASE_DIR
running_gcs_software = capture_running_software(BASE_DIR)
dashboard_verification = None

# Add paths for imports
sys.path.append(os.path.join(BASE_DIR, 'src'))
sys.path.append(BASE_DIR)  # For functions module

from telemetry import telemetry_data_all_drones, data_lock as telemetry_lock
from command_execution_policy import (
    mission_requires_launch_armability_probe,
    resolve_mission_type,
)
from command_timeout_policy import estimate_command_tracking_timeout_ms
from fleet_rpc import FleetRPCService
from src.px4_preflight_telemetry import REPORT_KEYS
from config import (
    active_station_source, active_station_store, get_gcs_git_report, load_config, save_config,
    load_swarm, save_swarm, validate_and_process_config, get_all_drone_positions
)
from utils import allowed_file, clear_show_directories, zip_directory
from link_presence import get_recent_link_presence
from params import (
    DEFAULT_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC,
    Params,
    resolve_gcs_git_sync_verify_timeout_sec,
)
from drone_api_routes import DRONE_STATE_ROUTE
from src.enums import Mission
from src.project_data.settings_preset import current_gcs_overrides
from src.settings.gcs_preferences import resolve_gcs_settings
from get_elevation import get_elevation
from origin import (
    build_desired_launch_positions_report,
    build_position_deviation_report,
    compute_origin_from_drone,
    load_origin,
    save_origin,
)
from coordinate_utils import get_expected_position_from_trajectory
from heartbeat import (
    handle_heartbeat_post,
    get_all_heartbeats,
    get_network_info_from_heartbeats,
    last_heartbeats,
    last_heartbeats_lock,
)
from fleet_candidates import get_fleet_candidate_registry
from git_status import git_status_data_all_drones, data_lock_git_status, tracking_count
from command_tracker import get_command_tracker, init_command_tracker
from command_submission_coordinator import CommandSubmissionCoordinator
from src import __version__ as MDS_VERSION
from src.telemetry_display import build_altitude_report, retain_future_altitude_timing


# Preserve deployment defaults when another lifespan clears a project override.
_installation_params = Params

# One lifespan-owned async transport keeps fleet fan-out off the ASGI event
# loop and enforces shared routine/recovery concurrency budgets.
fleet_rpc_service = FleetRPCService(Params)
command_submission_coordinator = CommandSubmissionCoordinator(Params)


def get_fleet_rpc_service() -> FleetRPCService:
    return fleet_rpc_service


def get_command_submission_coordinator() -> CommandSubmissionCoordinator:
    return command_submission_coordinator

# Import SAR router
from api_routes.fleet_candidates import create_fleet_candidates_router
from api_routes.receiver_configuration import create_receiver_configuration_router
from api_routes.pixeagle import create_pixeagle_router
from api_routes.pixeagle_sign_in import create_pixeagle_sign_in_router
from pixeagle_preview import create_pixeagle_preview_router
from receiver_publication_worker import ReceiverPublicationWorker
from api_routes.fleet_sidecars import create_fleet_sidecars_router
from sar.routes import create_sar_router
from api_routes.auth import create_auth_router
from api_routes.commands import create_command_router
from api_routes.configuration import create_configuration_router
from api_routes.projects import create_project_router
from project_context import ProjectServiceProvider
from api_routes.core import create_core_router
from api_routes.git_status import create_git_router
from api_routes.management import create_management_router
from api_routes.map_settings import create_map_settings_router
from api_routes.station_recovery import create_station_recovery_router
from api_routes.origin import create_origin_router
from api_routes.px4_params import create_px4_params_router
from api_routes.show_management import create_show_management_router
from api_routes.simurgh import create_simurgh_router
from api_routes.sitl_control import create_sitl_control_router
from api_routes.static_assets import create_static_assets_router
from api_routes.swarm import create_swarm_router
from api_routes.swarm_runtime import create_swarm_runtime_router
from sequential_return_service import SequentialReturnService
from swarm_return_service import SwarmReturnService
from api_routes.swarm_trajectory import create_swarm_trajectory_router
from show_management import (
    CUSTOM_SHOW_REQUIRED_COLUMNS,
    custom_show_csv_path,
    custom_show_preview_path,
    generate_custom_show_preview,
    inspect_custom_show_csv,
    load_saved_metrics_if_current,
    refresh_saved_show_metrics,
)

# Import swarm trajectory functions
from functions import swarm_trajectory_service
from functions.swarm_trajectory_utils import get_swarm_trajectory_folders
from station_custom_show import station_custom_show_dir

# Unified logging system
from mds_logging.server import (
    get_logger, log_system_error, log_system_warning, log_system_event,
    init_server_logging, log_system_startup,
)
from mds_logging import register_component

# Configure simulation/production specific directories
if Params.sim_mode:
    plots_directory = os.path.join(BASE_DIR, 'shapes_sitl/swarm/plots')
    skybrush_dir = os.path.join(BASE_DIR, 'shapes_sitl/swarm/skybrush')
    processed_dir = os.path.join(BASE_DIR, 'shapes_sitl/swarm/processed')
    shapes_dir = os.path.join(BASE_DIR, 'shapes_sitl')
else:
    plots_directory = os.path.join(BASE_DIR, 'shapes/swarm/plots')
    skybrush_dir = os.path.join(BASE_DIR, 'shapes/swarm/skybrush')
    processed_dir = os.path.join(BASE_DIR, 'shapes/swarm/processed')
    shapes_dir = os.path.join(BASE_DIR, 'shapes')

from process_formation import run_formation_process
from request_logging import get_request_log_level
from auth_runtime import MDSAuthMiddleware
from src.security.auth import AuthSettings

# Import metrics engine
try:
    from functions.drone_show_metrics import DroneShowMetrics
    METRICS_AVAILABLE = True
except ImportError as e:
    METRICS_AVAILABLE = False
    log_system_warning(f"DroneShowMetrics not available: {e}", "metrics")


def _custom_show_csv_path() -> str:
    return custom_show_csv_path(station_custom_show_dir(sys.modules[__name__]))


def _custom_show_preview_path() -> str:
    return custom_show_preview_path(station_custom_show_dir(sys.modules[__name__]))


_inspect_custom_show_csv = inspect_custom_show_csv
_generate_custom_show_preview = generate_custom_show_preview


def _load_saved_metrics_if_current() -> Optional[Dict[str, Any]]:
    return load_saved_metrics_if_current(
        shapes_dir=shapes_dir,
        processed_dir=processed_dir,
        log_warning=log_system_warning,
    )


def _refresh_saved_show_metrics(show_filename: Optional[str] = None) -> Optional[Dict[str, Any]]:
    return refresh_saved_show_metrics(
        processed_dir=processed_dir,
        metrics_available=METRICS_AVAILABLE,
        metrics_engine_cls=DroneShowMetrics if METRICS_AVAILABLE else None,
        show_filename=show_filename,
    )


# ============================================================================
# Background Services
# ============================================================================

class BackgroundServices:
    """Manages async background services for telemetry and git polling"""

    def __init__(self):
        self.telemetry_task: Optional[asyncio.Task] = None
        self.git_status_task: Optional[asyncio.Task] = None
        self.command_timeout_task: Optional[asyncio.Task] = None
        self.running = False
        self.drones = []
        self._telemetry_targets = {}
        self.configure_runtime(resolve_gcs_settings(_installation_params, {}))

    def configure_runtime(self, snapshot) -> None:
        """Apply one project-resolved snapshot before workers are started."""
        self.gcs_runtime_settings = snapshot
        self.params = snapshot.params
        self.git_poll_interval = snapshot.params.GCS_GIT_STATUS_POLL_INTERVAL_SEC

    def settings_restart_required(self, overrides) -> bool:
        return resolve_gcs_settings(_installation_params, overrides).values != self.gcs_runtime_settings.values

    @property
    def git_report_max_age(self) -> float:
        return 2 * self.git_poll_interval + self.params.GCS_GIT_STATUS_REQUEST_TIMEOUT_SEC

    @property
    def gcs_settings(self) -> dict[str, str]:
        return dict(self.gcs_runtime_settings.values)

    @property
    def gcs_inherited_settings(self) -> dict[str, str]:
        return dict(self.gcs_runtime_settings.inherited)

    def _normalize_drones(self, drones: List[Dict]) -> List[Dict[str, Any]]:
        """Normalize managed drone targets into a stable internal representation."""
        normalized: List[Dict[str, Any]] = []
        for drone in drones or []:
            try:
                hw_id = str(drone.get("hw_id")).strip()
            except Exception:
                hw_id = ""
            ip = str(drone.get("ip", "")).strip()
            if not hw_id or not ip:
                continue

            try:
                pos_id = int(drone.get("pos_id", 0) or 0)
            except Exception:
                pos_id = 0

            normalized.append(
                {
                    "hw_id": hw_id,
                    "pos_id": pos_id,
                    "ip": ip,
                }
            )
        return normalized

    def apply_drone_targets(self, drones: List[Dict]) -> dict[str, int]:
        """
        Reconcile in-memory polling targets with the current fleet manifest.

        This keeps the FastAPI runtime aligned with config.json / Fleet Enrollment
        changes without requiring a backend restart.
        """
        normalized = self._normalize_drones(drones)
        previous_ids = {str(drone.get("hw_id")) for drone in self.drones}
        next_ids = {str(drone.get("hw_id")) for drone in normalized}
        added_ids = next_ids - previous_ids
        removed_ids = previous_ids - next_ids

        self.drones = normalized
        self._telemetry_targets = index_telemetry_targets(normalized)

        policies = station_endpoint_policies.snapshot()
        with telemetry_lock:
            for drone in normalized:
                hw_id = str(drone["hw_id"])
                ip = drone["ip"]
                policy = policies.get(hw_id)
                if policy is not None and policy.primary_ip != ip:
                    policy = None
                telemetry_data_all_drones[hw_id] = _build_background_unavailable_record(
                    hw_id=hw_id,
                    pos_id=drone.get("pos_id", 0),
                    ip=ip,
                    error_message="Waiting for drone telemetry.",
                    existing=_telemetry_history(telemetry_data_all_drones.get(hw_id) or {}, ip, policy),
                )

            for hw_id in list(telemetry_data_all_drones.keys()):
                if str(hw_id) not in next_ids:
                    telemetry_data_all_drones.pop(hw_id, None)

        with data_lock_git_status:
            for hw_id in list(git_status_data_all_drones.keys()):
                if str(hw_id) not in next_ids:
                    git_status_data_all_drones.pop(hw_id, None)

        return {
            "managed": len(normalized),
            "added": len(added_ids),
            "removed": len(removed_ids),
        }

    async def start(self, drones: List[Dict]):
        """Start all background services"""
        target_summary = self.apply_drone_targets(drones)
        if self.running:
            log_system_event(
                (
                    "Background services target set refreshed "
                    f"({target_summary['managed']} managed, "
                    f"+{target_summary['added']}, -{target_summary['removed']})"
                ),
                "INFO",
                "system",
            )
            return

        self.running = True

        # Start telemetry polling
        self.telemetry_task = asyncio.create_task(self._poll_telemetry())
        log_system_event(
            f"Telemetry polling started for {len(self.drones)} drones",
            "INFO", "telemetry"
        )

        # Start git status polling
        self.git_status_task = asyncio.create_task(self._poll_git_status())
        log_system_event(
            f"Git status polling started for {len(self.drones)} drones "
            f"(interval {self.git_poll_interval}s, report age limit {self.git_report_max_age:g}s)",
            "INFO", "git"
        )

        self.command_timeout_task = asyncio.create_task(self._poll_command_timeouts())
        log_system_event("Command timeout monitoring started", "INFO", "command")

    async def reconcile(self, drones: List[Dict]):
        """Apply a fresh fleet manifest to the live background pollers."""
        if not self.running:
            await self.start(drones)
            return

        target_summary = self.apply_drone_targets(drones)
        log_system_event(
            (
                "Background services reconciled with current fleet manifest "
                f"({target_summary['managed']} managed, "
                f"+{target_summary['added']}, -{target_summary['removed']})"
            ),
            "INFO",
            "system",
        )

    async def stop(self):
        """Stop all background services gracefully"""
        self.running = False

        if self.telemetry_task:
            self.telemetry_task.cancel()
            try:
                await self.telemetry_task
            except asyncio.CancelledError:
                pass

        if self.git_status_task:
            self.git_status_task.cancel()
            try:
                await self.git_status_task
            except asyncio.CancelledError:
                pass

        if self.command_timeout_task:
            self.command_timeout_task.cancel()
            try:
                await self.command_timeout_task
            except asyncio.CancelledError:
                pass

        self.telemetry_task = None
        self.git_status_task = None
        self.command_timeout_task = None

        log_system_event("Background services stopped", "INFO", "system")

    async def _poll_telemetry(self):
        """Monitor peers independently; preserve native freshness and bounded I/O."""
        def publish(drone, data, error):
            hw_id, ip = str(drone['hw_id']), drone['ip']
            policy = station_endpoint_policies.get(hw_id, ip)
            receipt = (data or {}).get('connection')
            # The poller's revision can be replaced by a station transaction
            # after it accepted a sample and before this callback runs.
            if data is not None and not telemetry_connection_matches(receipt, policy):
                return
            with telemetry_lock:
                existing = _telemetry_history(telemetry_data_all_drones.get(hw_id) or {}, ip, policy)
                now_ms = time.time_ns() // 1_000_000
                if data is None:
                    record = _build_background_unavailable_record(hw_id, drone.get('pos_id', 0), ip,
                                                                  error, existing=existing)
                else:
                    record = _build_background_telemetry_record(hw_id, ip, data)
                    address = receipt['address'] if receipt else ip
                    record['_observation_endpoint'] = address
                    if receipt:
                        record['ip'] = ip
                    # The address is diagnostic. Samples from a verified pair
                    # share one source even when the path changes.
                    previous = {**existing, '_observation_endpoint': address}
                    preserve_observation_order(record, previous, now_ms)
                    _ensure_position_quality_fields(record, now_ms)
                    _ensure_altitude_policy_fields(record, now_ms, existing)
                update_observed_rtk_fix(record, existing, now_ms)
                telemetry_data_all_drones[hw_id] = record
        while self.running:
            poller = FleetTelemetryPoller(self.params, lambda: self._telemetry_targets, publish,
                                          policy_lookup=station_endpoint_policies.get,
                                          policy_snapshot=station_endpoint_policies.snapshot)
            try:
                await poller.run()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log_system_error(f"Telemetry monitoring failed: {exc}", "telemetry")
                await asyncio.sleep(5)

    async def _poll_git_status(self):
        """Poll on a dedicated maintenance pool, separate from telemetry and command traffic."""
        concurrency = min(8, max(1, self.params.GCS_FLEET_RPC_CONCURRENCY))
        async with httpx.AsyncClient(limits=httpx.Limits(max_connections=concurrency), trust_env=False) as client:
            node_client = NodeHttpClient(client)
            while self.running:
                targets = self.drones

                def publish(hw_id, started, report):
                    if targets is not self.drones:
                        return
                    with data_lock_git_status:
                        previous = git_status_data_all_drones.get(hw_id, {})
                        if (previous.get("last_check") or 0) <= started:
                            git_status_data_all_drones[hw_id] = report

                try:
                    await poll_git_reports(node_client, targets, port=self.params.drone_api_port,
                                           timeout=self.params.GCS_GIT_STATUS_REQUEST_TIMEOUT_SEC,
                                           concurrency=concurrency, publish=publish)
                except Exception as exc:
                    log_system_error(f"Git status polling error: {exc}", "git")
                await asyncio.sleep(self.git_poll_interval)

    async def _poll_command_timeouts(self):
        """Promote stale tracked commands to terminal timeout states."""
        tracker = get_command_tracker()
        interval_sec = max(
            0.5,
            float(getattr(Params, "COMMAND_TRACKING_CHECK_INTERVAL_SEC", 1.0)),
        )

        while self.running:
            try:
                await tracker.check_timeouts()
                await asyncio.sleep(interval_sec)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log_system_error(f"Command timeout polling error: {exc}", "command")
                await asyncio.sleep(interval_sec)


# Global background services instance
background_services = BackgroundServices()
fleet_candidate_registry = get_fleet_candidate_registry(station_store=active_station_store())
station_endpoint_policies = StationEndpointPolicies(fleet_candidate_registry)


def _normalize_heartbeat_first_seen(value: Any) -> Optional[int]:
    """Normalize legacy heartbeat first_seen values into Unix milliseconds."""
    if value in (None, ""):
        return None

    try:
        numeric_value = float(value)
    except (TypeError, ValueError):
        return None

    if numeric_value <= 0:
        return None

    if numeric_value < 1_000_000_000_000:
        numeric_value *= 1000.0

    return int(numeric_value)


def _normalize_update_time_ms(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None

    try:
        numeric_value = float(value)
    except (TypeError, ValueError):
        return None

    if numeric_value <= 0:
        return None

    if numeric_value < 1_000_000_000_000:
        numeric_value *= 1000.0

    return int(numeric_value)


def observe_fleet_candidate_heartbeat(heartbeat: dict[str, Any], *, machine_token_id=None, process_boot_id=None):
    """Update the durable fleet-candidate registry from a live heartbeat."""
    return fleet_candidate_registry.observe_heartbeat(heartbeat, load_config=load_config,
        machine_token_id=machine_token_id, process_boot_id=process_boot_id)


def list_fleet_candidates(*, include_inactive: bool = False, runtime_mode: str | None = None):
    """List durable fleet-candidate records."""
    return fleet_candidate_registry.list_candidates(
        load_config=load_config,
        include_inactive=include_inactive,
        runtime_mode=runtime_mode,
    )


def get_fleet_candidate(candidate_id: str):
    """Fetch one durable fleet-candidate record."""
    return fleet_candidate_registry.get_candidate(candidate_id, load_config=load_config)


def announce_fleet_candidate(payload: FleetCandidateAnnounceRequest, *, machine_token_id: str | None = None):
    """Merge an explicit bootstrap/node announce payload into the candidate registry."""
    if machine_token_id is not None:
        return fleet_candidate_registry.announce_candidate(
            payload, load_config=load_config, machine_token_id=machine_token_id
        )
    return fleet_candidate_registry.announce_candidate(payload, load_config=load_config)


def _validate_fleet_config(rows):
    # Enrollment must read the same installed show as the configuration editor.
    from station_show_geometry import station_geometry_options
    return validate_and_process_config(rows, **station_geometry_options(sys.modules[__name__]))


def submit_fleet_decision(candidate_id, payload, *, reviewed_project_scope=None, actor=None):
    return fleet_candidate_registry.submit_decision(
        candidate_id, payload, load_config=load_config, save_config=save_config,
        validate_and_process_config=_validate_fleet_config,
        reviewed_project_scope=reviewed_project_scope, actor=actor,
    )


def accept_fleet_candidate(candidate_id: str, payload: FleetCandidateAcceptRequest, *, actor=None):
    """Accept a candidate as a new fleet member."""
    return fleet_candidate_registry.accept_candidate(
        candidate_id,
        payload,
        load_config=load_config,
        save_config=save_config,
        validate_and_process_config=_validate_fleet_config, actor=actor,
    )


def replace_fleet_candidate(candidate_id: str, payload: FleetCandidateReplaceRequest, *, reviewed_project_scope=None, actor=None):
    """Replace an existing configured fleet member with a pending candidate."""
    return fleet_candidate_registry.replace_candidate(
        candidate_id,
        payload,
        load_config=load_config,
        save_config=save_config,
        load_swarm=load_swarm,
        save_swarm=save_swarm,
        validate_and_process_config=_validate_fleet_config,
        reviewed_project_scope=reviewed_project_scope, actor=actor,
    )


def recover_fleet_candidate(candidate_id: str, payload: FleetCandidateRecoverRequest, *, actor=None):
    """Recover an existing configured fleet member using the same hardware ID."""
    return fleet_candidate_registry.recover_candidate(
        candidate_id,
        payload,
        load_config=load_config,
        save_config=save_config,
        validate_and_process_config=_validate_fleet_config, actor=actor,
    )


def set_fleet_candidate_state(
    candidate_id: str,
    new_state: FleetCandidateState,
    *,
    reason: Optional[str] = None,
    actor=None,
):
    """Mutate one candidate's resolved state without changing fleet config."""
    return fleet_candidate_registry.update_candidate_state(
        candidate_id,
        new_state=new_state,
        load_config=load_config,
        reason=reason, actor=actor,
    )


async def reconcile_background_services() -> list[dict[str, Any]]:
    """Refresh live pollers after fleet-manifest mutations without restarting GCS."""
    drones = load_config()
    await background_services.reconcile(drones)
    return drones


def _local_mavlink_stale_threshold_ms() -> int:
    configured_timeout = getattr(Params, "LOCAL_MAVLINK_STALE_TIMEOUT_SEC", None)
    if configured_timeout is None:
        configured_timeout = (
            max(1, int(getattr(Params, "LOCAL_MAVLINK_TIMEOUT_SEC", 5)))
            * max(1, int(getattr(Params, "LOCAL_MAVLINK_RECONNECT_AFTER_TIMEOUTS", 3)))
        )

    return max(1000, int(float(configured_timeout) * 1000))


def _build_stale_background_blocker(message: str, timestamp_ms: int) -> Dict[str, Any]:
    return {
        "source": "telemetry",
        "severity": "warning",
        "message": message,
        "timestamp": timestamp_ms,
    }


def _has_valid_global_position(record: Dict[str, Any]) -> bool:
    try:
        lat = float(record.get("position_lat"))
        lon = float(record.get("position_long"))
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(value) for value in [lat, lon]):
        return False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return False
    return abs(lat) > 0.000001 or abs(lon) > 0.000001


def _position_unavailable_reason(record: Dict[str, Any]) -> Optional[str]:
    try:
        gps_fix_type = int(record.get("gps_fix_type", 0) or 0)
    except (TypeError, ValueError):
        gps_fix_type = 0
    if gps_fix_type >= 3:
        return "GPS fix present, waiting for valid PX4 global position."
    if gps_fix_type > 0:
        return "GPS fix is not 3D yet."
    return "No GPS fix reported."


def _ensure_position_quality_fields(record: Dict[str, Any], now_ms: int) -> Dict[str, Any]:
    explicit_global_flag = record.get("global_position_valid")
    valid_global = bool(explicit_global_flag) and _has_valid_global_position(record)
    if not isinstance(explicit_global_flag, bool):
        valid_global = _has_valid_global_position(record)

    record["global_position_valid"] = valid_global
    # A fresh telemetry packet does not establish when its cached position was sampled.
    record.setdefault("global_position_timestamp_ms", 0)
    global_ts = _normalize_update_time_ms(record.get("global_position_timestamp_ms"))
    record["global_position_age_ms"] = now_ms - global_ts if global_ts is not None and global_ts <= now_ms else None

    try:
        gps_fix_type = int(record.get("gps_fix_type", 0) or 0)
    except (TypeError, ValueError):
        gps_fix_type = 0
    record.setdefault("gps_raw_valid", gps_fix_type >= 3)
    record.setdefault("gps_raw_timestamp_ms", 0)
    gps_ts = _normalize_update_time_ms(record.get("gps_raw_timestamp_ms"))
    record["gps_raw_age_ms"] = now_ms - gps_ts if gps_ts is not None and gps_ts <= now_ms else None
    record.setdefault("position_source", "global_position_int" if valid_global else "unavailable")
    record["position_unavailable_reason"] = None if valid_global else (
        record.get("position_unavailable_reason") or _position_unavailable_reason(record)
    )
    if not valid_global or record.get("home_position_set") is not True:
        record["distance_to_home_m"] = None
    return record


def _first_update_timestamp_ms(record: Dict[str, Any], *keys: str) -> int:
    for key in keys:
        timestamp_ms = _normalize_update_time_ms(record.get(key))
        if timestamp_ms is not None:
            return timestamp_ms
    return 0


def _ensure_altitude_policy_fields(record: Dict[str, Any], now_ms: int, previous=None) -> Dict[str, Any]:
    # Recompute age from the observation, never from a cached verdict or packet receipt.
    global_timestamp_ms = _first_update_timestamp_ms(record, "global_position_timestamp_ms")
    local_timestamp_ms = _first_update_timestamp_ms(record, "local_position_timestamp_ms")
    report = build_altitude_report(
        position={"alt": record.get("position_alt")},
        local_position_ned={
            "z": record.get("local_position_down"),
            "time_boot_ms": record.get("local_position_time_boot_ms"),
            "timestamp_ms": local_timestamp_ms,
        },
        home_position_set=record.get("home_position_set") is True,
        home_altitude_valid=record.get("home_altitude_valid"),
        gps_fix_type=record.get("gps_fix_type", 0),
        global_position_timestamp_ms=global_timestamp_ms,
        global_position_valid=record.get("global_position_valid"),
        relative_altitude_m=record.get("relative_altitude_m"),
        baro_altitude_m=record.get("baro_altitude_m"),
        baro_timestamp_ms=_first_update_timestamp_ms(record, "baro_timestamp_ms"),
        now_ms=now_ms,
    )
    retain_future_altitude_timing(report, record.get("altitude_report"))
    retain_future_altitude_timing(report, (previous or {}).get("altitude_report"))
    record["altitude_report"] = report
    record["altitude_display_m"] = report.get("display_m")
    record["altitude_source"] = report.get("source")
    record["relative_altitude_m"] = report.get("relative_home_m")
    record["baro_altitude_m"] = report.get("baro_m")
    return record


def _telemetry_history(existing, primary_ip, policy):
    endpoint = existing.get('ip') if existing.get('connection') else existing.get('_observation_endpoint', existing.get('ip'))
    if endpoint != primary_ip or not telemetry_connection_matches(existing.get('connection'), policy):
        return {}
    return existing


def _build_background_unavailable_record(
    hw_id: Any,
    pos_id: Any,
    ip: str,
    error_message: str,
    *,
    existing: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build a stable typed telemetry row even when live telemetry is unavailable."""
    normalized_hw_id = str(hw_id)
    now_ms = int(time.time() * 1000)
    stale_threshold_ms = _local_mavlink_stale_threshold_ms()
    existing = dict(existing or {})

    with last_heartbeats_lock:
        heartbeat_data = (last_heartbeats.get(normalized_hw_id) or {}).copy()

    record = {
        "hw_id": str(existing.get("hw_id", normalized_hw_id)),
        "pos_id": int(existing.get("pos_id", pos_id or 0) or 0),
        "detected_pos_id": existing.get("detected_pos_id", 0),
        "state": existing.get("state", 999),
        "mission": existing.get("mission", 0),
        "last_mission": existing.get("last_mission", 0),
        "position_lat": existing.get("position_lat", 0.0),
        "position_long": existing.get("position_long", 0.0),
        "position_alt": existing.get("position_alt", 0.0),
        "velocity_north": existing.get("velocity_north", 0.0),
        "velocity_east": existing.get("velocity_east", 0.0),
        "velocity_down": existing.get("velocity_down", 0.0),
        "yaw": existing.get("yaw", 0.0),
        "battery_voltage": existing.get("battery_voltage", 0.0),
        "follow_mode": existing.get("follow_mode", 0),
        "update_time": existing.get("update_time"),
        "timestamp": existing.get("timestamp", now_ms),
        "server_time": existing.get("server_time"),
        "trigger_time": existing.get("trigger_time", 0),
        "flight_mode": existing.get("flight_mode", "UNKNOWN"),
        "base_mode": existing.get("base_mode", "UNKNOWN"),
        "system_status": existing.get("system_status", "UNKNOWN"),
        "is_armed": bool(existing.get("is_armed", False)),
        "is_ready_to_arm": False,
        "home_position_set": bool(existing.get("home_position_set", False)),
        "distance_to_home_m": existing.get("distance_to_home_m"),
        "global_position_valid": existing.get("global_position_valid"),
        "global_position_timestamp_ms": existing.get("global_position_timestamp_ms", 0),
        "global_position_age_ms": existing.get("global_position_age_ms"),
        "gps_raw_valid": bool(existing.get("gps_raw_valid", False)),
        "gps_raw_timestamp_ms": existing.get("gps_raw_timestamp_ms", 0),
        "gps_raw_age_ms": existing.get("gps_raw_age_ms"),
        "relative_altitude_m": existing.get("relative_altitude_m"),
        "home_altitude_valid": existing.get("home_altitude_valid"),
        "baro_altitude_m": existing.get("baro_altitude_m"),
        "baro_timestamp_ms": existing.get("baro_timestamp_ms", 0),
        "local_position_timestamp_ms": existing.get("local_position_timestamp_ms", 0),
        "local_position_ok": bool(existing.get("local_position_ok", False)),
        "local_position_north": existing.get("local_position_north"),
        "local_position_east": existing.get("local_position_east"),
        "local_position_down": existing.get("local_position_down"),
        "local_position_time_boot_ms": existing.get("local_position_time_boot_ms", 0),
        "position_source": existing.get("position_source", "unavailable"),
        "position_unavailable_reason": existing.get("position_unavailable_reason"),
        "readiness_status": "unknown",
        "readiness_summary": error_message,
        "readiness_checks": existing.get("readiness_checks", []),
        "preflight_blockers": [_build_stale_background_blocker(error_message, now_ms)],
        "preflight_warnings": [],
        "status_messages": existing.get("status_messages", []),
        "preflight_last_update": now_ms,
        "hdop": existing.get("hdop", 99.99),
        "vdop": existing.get("vdop", 99.99),
        "gps_fix_type": existing.get("gps_fix_type", 0),
        "satellites_visible": existing.get("satellites_visible", 0),
        "ip": existing.get("ip", ip),
        "telemetry_available": False,
        "telemetry_error": error_message,
        "heartbeat_last_seen": heartbeat_data.get("received_at_gcs_ms", heartbeat_data.get("timestamp")),
        "heartbeat_network_info": heartbeat_data.get("network_info") or {},
        "heartbeat_first_seen": _normalize_heartbeat_first_seen(heartbeat_data.get("first_seen")),
        "telemetry_last_update_age_ms": None,
        "telemetry_stale_threshold_ms": stale_threshold_ms,
    }
    for key in ('connection', '_observation_endpoint', '_px4_preflight_cache', '_observation_clocks',
                'process_boot_id', 'node_uuid', 'runtime_mode'):
        if key in existing:
            record[key] = existing[key]

    update_time_ms = _normalize_update_time_ms(record.get("update_time"))
    if update_time_ms is not None:
        record["telemetry_last_update_age_ms"] = max(0, now_ms - update_time_ms)

    _ensure_position_quality_fields(record, now_ms)
    return _ensure_altitude_policy_fields(record, now_ms, existing)


def _build_background_telemetry_record(hw_id: Any, ip: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """Keep FastAPI background telemetry aligned with the typed telemetry API contract."""
    normalized_hw_id = str(hw_id)
    now_ms = int(time.time() * 1000)
    stale_threshold_ms = _local_mavlink_stale_threshold_ms()

    with last_heartbeats_lock:
        heartbeat_data = (last_heartbeats.get(normalized_hw_id) or {}).copy()

    record = {
        **data,
        **dict.fromkeys(REPORT_KEYS),
        "px4_report_epoch": None,
        "px4_node_monotonic_ms": None,
        "hw_id": str(data.get("hw_id", normalized_hw_id)),
        "ip": data.get("ip", ip),
        "telemetry_available": data.get("telemetry_available", True),
        "telemetry_error": data.get("telemetry_error"),
        "heartbeat_last_seen": heartbeat_data.get("received_at_gcs_ms", heartbeat_data.get("timestamp")),
        "heartbeat_network_info": heartbeat_data.get("network_info") or {},
        "heartbeat_first_seen": _normalize_heartbeat_first_seen(heartbeat_data.get("first_seen")),
    }

    update_time_ms = _normalize_update_time_ms(record.get("update_time"))
    telemetry_age_ms = (now_ms - update_time_ms) if update_time_ms is not None else None
    record["telemetry_last_update_age_ms"] = telemetry_age_ms
    record["telemetry_stale_threshold_ms"] = stale_threshold_ms
    _ensure_position_quality_fields(record, now_ms)
    _ensure_altitude_policy_fields(record, now_ms)

    if update_time_ms is None:
        record["telemetry_available"] = False
        record["telemetry_error"] = record.get("telemetry_error") or "Waiting for PX4 telemetry."
        return record

    if telemetry_age_ms is not None and telemetry_age_ms > stale_threshold_ms:
        stale_message = (
            f"Local MAVLink telemetry is stale ({telemetry_age_ms / 1000.0:.1f}s since last update). "
            "Readiness is currently unavailable."
        )
        record.update({
            "telemetry_available": False,
            "telemetry_error": stale_message,
            "is_ready_to_arm": False,
            "readiness_status": "unknown",
            "readiness_summary": stale_message,
            "preflight_blockers": [_build_stale_background_blocker(stale_message, now_ms)],
            "preflight_warnings": [],
            "preflight_last_update": now_ms,
        })

    return record


# ============================================================================
# FastAPI Lifespan
# ============================================================================

project_mode = Params.runtime_mode
_project_service_provider = ProjectServiceProvider(code_root=BASE_DIR, mode=project_mode)
get_project_service = _project_service_provider.get
configuration_publication = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Lifespan context manager for startup/shutdown"""
    global fleet_rpc_service, command_submission_coordinator, Params
    # Initialize unified logging (session file, console, SSE watcher handlers)
    init_server_logging()
    register_component("gcs", "gcs", "GCS FastAPI server")

    # Startup - only runs in worker process
    mode = "Simulation" if Params.sim_mode else "Production"
    log_system_event(f"Starting GCS FastAPI server ({mode} mode)...", "INFO", "startup")
    log_system_event(f"Active fleet, formation and origin: {active_station_source()}", "INFO", "startup")

    try:
        project_service = get_project_service(create=False)
        if project_service is None and active_station_store() is not None:
            if _project_service_provider.paths.catalog.parent.is_dir():
                raise ValueError("Project catalog is missing. Recover the existing station data.")
            log_system_warning("No project catalog on this station. Using inherited GCS preferences.", "startup")
        overrides = current_gcs_overrides(project_service)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        if active_station_store() is not None:
            raise
        # A legacy file-backed GCS can run without a project library.
        log_system_error(f"Project settings unavailable. Using inherited GCS preferences: {exc}", "startup")
        overrides = {}

    # Resolve project-owned GCS transport preferences once, before any worker
    # or client is constructed.  Invalid inherited deployment values use the
    # shipped defaults; invalid saved project values remain an actionable
    # startup error rather than silently changing the flight-control policy.
    gcs_runtime_settings = resolve_gcs_settings(
        _installation_params, overrides,
        warn=lambda message: log_system_warning(message, "startup"),
    )
    Params = gcs_runtime_settings.params
    configure_node_routing(station_endpoint_policies, Params.drone_api_port)
    background_services.configure_runtime(gcs_runtime_settings)

    # Services are lifespan-owned.  Reconstructing them here is what makes a
    # project override reach every transport consumer instead of only the
    # software-status poller.
    fleet_rpc_service = FleetRPCService(Params)
    command_submission_coordinator = CommandSubmissionCoordinator(Params)

    # Load drones
    drones = load_config()
    if not drones:
        log_system_warning("No drones found in configuration", "startup")
    else:
        log_system_event(f"Loaded {len(drones)} drone(s) from configuration", "INFO", "startup")

    tracker = init_command_tracker(
        mission_enum=Mission,
        default_timeout_ms=Params.COMMAND_TRACKING_DEFAULT_TIMEOUT_MS,
        state_dir=Params.GCS_COMMAND_STATE_DIR,
    )
    reconciliation = await tracker.reconcile_after_restart()
    if reconciliation["restored_commands"]:
        log_system_event(
            (
                "Restored durable command journal "
                f"({reconciliation['restored_commands']} tracked, "
                f"{reconciliation['failed_before_dispatch']} interrupted before dispatch, "
                f"{reconciliation['delivery_unknown_targets']} delivery-unknown targets)"
            ),
            "INFO",
            "command",
        )

    await fleet_rpc_service.start()
    await command_submission_coordinator.start()
    global sequential_return_service, swarm_return_service
    swarm_return_service = SwarmReturnService(sys.modules[__name__])
    sequential_return_service = SequentialReturnService(sys.modules[__name__])

    # Start background services even with an empty manifest so runtime fleet
    # changes can reconcile in-process without requiring a backend restart.
    await background_services.start(drones)

    log_system_event("GCS FastAPI server ready - all services started", "INFO", "startup")

    # Start background log puller (no-op loop if disabled via env)
    await background_puller.start()

    from ulog_copies import get_ulog_copies

    copy_maintenance = asyncio.create_task(get_ulog_copies().maintain())
    global configuration_publication
    configuration_publication = ReceiverPublicationWorker(sys.modules[__name__],
                                                          authenticated=AuthSettings.from_env().api_auth_enabled)
    await configuration_publication.start()
    try:
        global dashboard_verification
        dashboard_verification = StationDashboardVerification(BASE_DIR, running_gcs_software)
        dashboard_verification.request()
        try:
            updates = StationSoftwareUpdates(Params.GCS_COMMAND_STATE_DIR, BASE_DIR)
            updates.observe_startup(running_gcs_software)
            updates.record_verified_defaults(running_gcs_software)
        except (OSError, sqlite3.Error, ValueError) as exc:
            log_system_warning(f"Station software update receipt unavailable: {exc}", "startup")
        yield
    finally:
        await dashboard_verification.close()
        copy_maintenance.cancel()
        await asyncio.gather(copy_maintenance, return_exceptions=True)

        log_system_event("GCS FastAPI server shutting down...", "INFO", "shutdown")
        # Draining requests may still read installed files through the project provider.
        await swarm_return_service.close()
        await sequential_return_service.close()
        await command_submission_coordinator.stop()
        await background_puller.stop()
        await background_services.stop()
        await fleet_rpc_service.close()
        tracker.close()
        try:
            await configuration_publication.close()
        finally:
            _project_service_provider.close()
        log_system_event("GCS FastAPI server stopped", "INFO", "shutdown")


# ============================================================================
# FastAPI Application
# ============================================================================

_auth_settings = AuthSettings.from_env()
_cors_origin_regex = os.environ.get(
    "MDS_CORS_ALLOW_ORIGIN_REGEX",
    r"https?://(?:(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?|[^/:]+(?::(?:3030|5030))?)",
)

app = FastAPI(
    title="GCS Server API",
    description="MDS Ground Control Station with HTTP REST and WebSocket support",
    version=MDS_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan
)

# Auth middleware must be registered before CORS so CORS remains the outer
# wrapper and auth errors still include browser CORS headers.
app.add_middleware(MDSAuthMiddleware)

# CORS middleware.
#
# The dashboard sends credentialed API requests in both auth-enabled and
# auth-disabled modes. Browsers reject `Access-Control-Allow-Origin: *` for
# credentialed requests, so use a regex that echoes trusted development,
# reverse-proxy, and standard dashboard/API origins instead of wildcard CORS.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[],
    allow_origin_regex=_cors_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # With credentials, browsers treat '*' as a literal header name, not a
    # wildcard. Expose the metadata used by freshness and bounded exports.
    expose_headers=[
        "ETag", "X-MDS-Server-Time", "X-MDS-Server-Monotonic", "Content-Disposition", "Content-Length",

        "X-MDS-Export-Records", "X-MDS-Export-Skipped", "X-MDS-Export-Scope",
    ],
    max_age=3600,
)

# Register SAR router
app.include_router(create_sar_router(sys.modules[__name__]))
app.include_router(create_auth_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_command_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_core_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_configuration_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_project_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_fleet_candidates_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_receiver_configuration_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_pixeagle_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_pixeagle_preview_router(sys.modules[__name__]))
app.include_router(create_pixeagle_sign_in_router(sys.modules[__name__]))
app.include_router(create_fleet_sidecars_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_git_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_management_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_map_settings_router(), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_station_recovery_router(), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_origin_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_px4_params_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_show_management_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_simurgh_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_sitl_control_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_static_assets_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_swarm_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_swarm_runtime_router(sys.modules[__name__]), responses=DEFAULT_ERROR_RESPONSES)
app.include_router(create_swarm_trajectory_router(sys.modules[__name__]))

# Background log puller (disabled by default, enable via MDS_LOG_BACKGROUND_PULL=true)
from log_background import BackgroundLogPuller
background_puller = BackgroundLogPuller()

# Register Log API router (puller injected to avoid circular import)
from log_routes import create_log_router
app.include_router(create_log_router(puller=background_puller), responses=DEFAULT_ERROR_RESPONSES)


# ============================================================================
# Middleware & Logging
# ============================================================================

@app.middleware("http")
async def log_requests(request: Request, call_next):
    """Log API requests with intelligent filtering"""
    start_time = time.time()
    response = await call_next(request)
    duration = time.time() - start_time

    path = str(request.url.path)
    level = get_request_log_level(path, response.status_code, method=request.method)
    log_system_event(
        f"API {request.method} {path} → {response.status_code} ({duration:.3f}s)",
        level, "api"
    )

    return response

# ============================================================================
# Git Status Endpoints
# ============================================================================

# Module-level sync operation state (protected by _sync_lock)
_sync_state = {"active": False, "started_at": None, "results": None}
_sync_lock = asyncio.Lock()
_SYNC_VERIFY_POLL_SEC = 2.0


def _select_sync_target_drones(
    drones_config: List[Dict[str, Any]],
    pos_ids: Optional[List[int]],
) -> tuple[List[Dict[str, Any]], List[int]]:
    """Choose which drones a sync operation should target.

    When no explicit target list is given, prefer drones with recent link presence
    so the operator sees results for the actively running fleet instead of stale
    config entries that are not part of the current SITL session.
    """
    if pos_ids:
        requested = {int(pos_id) for pos_id in pos_ids}
        targets = [d for d in drones_config if int(d.get('pos_id', 0)) in requested]
        return targets, []

    link_presence = get_recent_link_presence(d.get('hw_id') for d in drones_config)
    if not link_presence:
        return drones_config, []

    active_hw_ids = {
        str(hw_id)
        for hw_id, snapshot in link_presence.items()
        if snapshot.get('online_recent')
    }

    if not active_hw_ids:
        return drones_config, []

    targets = [d for d in drones_config if str(d.get('hw_id')) in active_hw_ids]
    skipped = [int(d.get('pos_id', d.get('hw_id', 0))) for d in drones_config if str(d.get('hw_id')) not in active_hw_ids]
    return targets, skipped


def _is_git_sync_verified(
    git_status: Dict[str, Any],
    expected_branch: str,
    expected_commit: str,
    expected_hw_id: str,
    *,
    expected_approval=None,
) -> bool:
    """Check whether a drone repo actually converged to the expected revision."""
    if not git_status or git_status.get('error'):
        return False

    # The configured IP is routing information, not identity authority. A
    # postcondition observed from that host is valid only when the updated node
    # reports the exact hardware identity that was targeted.
    if str(git_status.get('hw_id') or '').strip() != str(expected_hw_id).strip():
        return False

    if expected_approval is not None:
        return expected_approval.matches_running_report(git_status)

    if git_status.get('branch') != expected_branch:
        return False

    if git_status.get('commit') != expected_commit:
        return False

    if git_status.get('status') != 'clean':
        return False

    if git_status.get('uncommitted_changes'):
        return False

    return all(tracking_count(git_status, field) == 0 for field in ("commits_ahead", "commits_behind"))


async def _verify_sync_targets(
    target_drones: List[Dict[str, Any]],
    expected_branch: str,
    expected_commit: str,
    timeout_sec: Optional[float] = None,
    poll_interval_sec: float = _SYNC_VERIFY_POLL_SEC,
    *, on_verified=None, expected_approval=None,
) -> tuple[List[str], List[str]]:
    """Poll targeted drones until their repos actually match the expected revision."""
    if not target_drones:
        return [], []

    if timeout_sec is None:
        timeout_sec = resolve_gcs_git_sync_verify_timeout_sec(
            getattr(
                Params,
                "GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC",
                DEFAULT_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC,
            )
        )
    pending: Dict[str, Dict[str, Any]] = {str(d['hw_id']): d for d in target_drones}
    verified_hw_ids: set[str] = set()
    deadline = time.monotonic() + timeout_sec

    concurrency = min(8, max(1, Params.GCS_FLEET_RPC_CONCURRENCY))
    newly_verified: list[str] = []

    def observe(hw_id, started, report):
        if str(report.get("hw_id")) != hw_id or report.get("error"):
            return
        with data_lock_git_status:
            previous = git_status_data_all_drones.get(hw_id, {})
            if (previous.get("last_check") or 0) <= started:
                git_status_data_all_drones[hw_id] = report
        if _is_git_sync_verified(report, expected_branch, expected_commit, hw_id, expected_approval=expected_approval):
            pending.pop(hw_id, None)
            verified_hw_ids.add(hw_id)
            newly_verified.append(hw_id)

    async def publish_progress():
        batch = newly_verified.copy()
        newly_verified.clear()
        if batch and on_verified is not None:
            await on_verified(batch)

    async with httpx.AsyncClient(limits=httpx.Limits(max_connections=concurrency), trust_env=False) as client:
        node_client = NodeHttpClient(client)
        while pending and (remaining := deadline - time.monotonic()) > 0:
            # Coalesce per-aircraft observations into a few receipt writes, even on a large fleet.
            poll = asyncio.create_task(asyncio.wait_for(poll_git_reports(
                node_client, list(pending.values()), port=Params.drone_api_port, timeout=Params.GCS_GIT_STATUS_REQUEST_TIMEOUT_SEC,
                concurrency=concurrency, publish=observe,
            ), timeout=remaining))
            try:
                while not poll.done():
                    await asyncio.wait({poll}, timeout=0.5)
                    await publish_progress()
                await poll
            except asyncio.TimeoutError:
                break
            finally:
                poll.cancel()
                await asyncio.gather(poll, return_exceptions=True)
            if pending:
                await asyncio.sleep(min(poll_interval_sec, remaining))
        await publish_progress()

    verified = sorted(verified_hw_ids)
    failed = sorted(str(d['hw_id']) for d in target_drones if str(d['hw_id']) not in verified_hw_ids)
    return verified, failed


# ============================================================================
# Error Handlers
# ============================================================================

@app.exception_handler(RequestValidationError)
async def request_validation_error_handler(request: Request, exc: RequestValidationError):
    """Return one consistent validation-error envelope for typed request parsing."""
    return JSONResponse(
        status_code=422,
        content=build_error_payload(
            request,
            status_code=422,
            detail=normalize_validation_errors(exc),
        ),
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    """Return one consistent HTTP-error envelope for FastAPI and Starlette errors."""
    if exc.status_code >= 500:
        log_system_error(f"HTTP {exc.status_code} on {request.url.path}: {exc.detail}", "api")
    safe_detail = exc.detail
    if exc.status_code >= 500 and not (isinstance(exc.detail, dict) and exc.detail.get("code")):
        safe_detail = None
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content=build_error_payload(
            request,
            status_code=exc.status_code,
            detail=safe_detail,
        ),
    )


@app.exception_handler(Exception)
async def internal_error_handler(request: Request, exc: Exception):
    """Handle uncaught server errors without exposing raw internals to clients."""
    log_system_error(f"Internal error on {request.url.path}: {exc}", "api")
    return JSONResponse(
        status_code=500,
        content=build_error_payload(
            request,
            status_code=500,
        ),
    )


# ============================================================================
# Main Entry Point
# ============================================================================

if __name__ == "__main__":
    import uvicorn

    # Read environment configuration
    port = int(os.getenv('MDS_GCS_API_PORT', Params.gcs_api_port))
    env_mode = os.getenv('GCS_ENV', 'development')
    is_dev = env_mode == 'development'

    print(f"\n{'='*60}")
    print(f"  GCS FastAPI Server")
    print(f"{'='*60}")
    print(f"  Mode:    {env_mode.upper()}")
    print(f"  Host:    0.0.0.0")
    print(f"  Port:    {port}")
    print(f"  Reload:  {'Enabled (auto-reload on file changes)' if is_dev else 'Disabled'}")
    print(f"  Active fleet, formation and origin: {active_station_source()}")
    print(f"{'='*60}\n")

    uvicorn.run(
        "app_fastapi:app",
        host="0.0.0.0",
        port=port,
        reload=is_dev,  # Only use auto-reload in development
        log_level="info" if is_dev else "warning",  # Less verbose in production
        access_log=is_dev  # Disable access logs in production (reduces noise)
    )
