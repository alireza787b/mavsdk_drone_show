# smart_swarm/smart_swarm.py
# Copyright (c) 2025 Alireza Ghaderi
# SPDX-License-Identifier: CC-BY-NC-SA-4.0
#
# This file is part of MAVSDK Drone Show
# https://github.com/alireza787b/mavsdk_drone_show
#
# Licensed under Creative Commons Attribution-NonCommercial-ShareAlike 4.0
# For commercial licensing, contact: p30planets@gmail.com

"""Smart Swarm runtime orchestration for one MDS node.

The node resolves its saved GCS assignment, validates fresh leader and local
motion evidence, converts the configured formation target into the follower's
NED frame, and streams bounded commands through the cohesive follower motion
controller. Formation admission, velocity shaping, and source validity live in
focused ``smart_swarm_src`` modules; this file owns transport, MAVSDK lifecycle,
role changes, and failover to explicit PX4 HOLD.
"""


import os
import sys
import logging
import time
import uuid
import asyncio
import math
import csv
import subprocess
import socket
import psutil
import argparse
from typing import Optional
from collections import namedtuple
from src.async_stream_utils import managed_async_stream, monotonic_deadline, next_stream_sample
from src.mavsdk_runtime import udp_listen_url
from mavsdk_grpc import System
from mavsdk_grpc.offboard import VelocityBodyYawspeed, VelocityNedYaw, OffboardError
import numpy as np  # Added for numerical computations

from src.drone_config import ConfigLoader
from src.drone_api_routes import DRONE_SWARM_STATE_ROUTE, DRONE_WS_SWARM_STATE_ROUTE
from src.gcs_api_routes import (
    GCS_CONFIG_SWARM_ASSIGNMENT_ROUTE_TEMPLATE,
    GCS_CONFIG_SWARM_ROUTE,
)
from src.led_controller import LEDController
from src.params import Params
from src.project_data.child_context_transport import consume_child_context

NATIVE_CONTEXT = consume_child_context()
from src.gcs_auth_client import gcs_auth_headers
from src.action_safety import (
    observe_authoritative_vehicle_state,
)
from src.swarm_runtime_state import build_runtime_swarm_assignment, write_runtime_swarm_assignment, clear_runtime_swarm_assignment
from src.smart_swarm_contract import normalize_topology, topology_revision, required_reference_ids
from smart_swarm_src.control_authority import MODE_OBSERVATION_TIMEOUT_SEC, ControlAuthority
from smart_swarm_src.link_evidence import LinkEvidence
from smart_swarm_src.session_runtime import SwarmSessionRuntime
from smart_swarm_src.formation_acknowledgement import effective_revision
from smart_swarm_src.config_transport import FormationSubscription
from smart_swarm_src.leader_transport import LeaderStateSupervisor, LeaderTransportPolicy
import aiohttp 

from smart_swarm_src.leader_motion import (
    leader_heading_rate_deg_s,
    project_leader_heading,
    project_leader_motion,
)
from smart_swarm_src.leader_recovery import LeaderRecoveryWindow
from smart_swarm_src.failover import choose_leader_loss_response
from smart_swarm_src.assignment_recovery import LocalRecoveryOverride, recovery_assignment
from smart_swarm_src.follower_controller import FollowerMotionController
from smart_swarm_src.formation_guard import FormationGuard
from smart_swarm_src.motion_state_validity import (
    validate_leader_motion_sample,
    validate_recovery_source_activity,
    validate_own_motion_state,
)
from smart_swarm_src.runtime_shutdown import (
    SmartSwarmRuntimeLifecycle,
    VehicleHandoffResult,
    install_shutdown_signal_handlers,
    resolve_shutdown_budget_sec,
)
from src.control_release_protocol import CONTROL_RELEASE_FD_ENV, emit_control_release
from smart_swarm_src.velocity_command_shaper import (
    NedVelocityCommandShaper,
    VelocityCommandShapeError,
)
from smart_swarm_src.utils import (
    transform_body_to_nea,
    fetch_home_position,
    lla_to_ned
)

# Unified logging system
from mds_logging.drone import init_drone_logging
from mds_logging import get_logger, register_component
from mds_logging.cli import add_log_arguments, apply_log_args

# ----------------------------- #
#        Data Structures        #
# ----------------------------- #

DroneConfig = namedtuple(
    "DroneConfig", "hw_id pos_id x y ip"
)

SwarmConfig = namedtuple(
    "SwarmConfig", "hw_id follow offset_x offset_y offset_z frame"
)

# ----------------------------- #
#        Global Variables       #
# ----------------------------- #

HW_ID = None  # Hardware ID of the drone
DRONE_CONFIG = {}  # Drone configurations from config.json
SWARM_CONFIG = {}  # Swarm configurations from swarm.json
RECOVERY_OVERRIDE = LocalRecoveryOverride()
DRONE_STATE = {}  # Own drone's state
LEADER_STATE = {}  # Leader drone's state
OWN_STATE = {}  # Own drone's NED state
IS_LEADER = False  # Flag indicating if this drone is a leader
OFFSETS = {'x': 0.0, 'y': 0.0, 'z': 0.0}  # Offsets from the leader
FRAME = "ned"  # Coordinate frame for offsets: "ned" or "body"
LEADER_HW_ID = None  # Hardware ID of the leader drone
LEADER_IP = None  # IP address of the leader drone
REFERENCE_POS = None  # Reference position (latitude, longitude, altitude)


DRONE_INSTANCE = None  # MAVSDK drone instance
FOLLOWER_TASKS = {}  # Dictionary to hold tasks for follower mode (leader update, state update, control loop)

LEADER_FAILOVER_IN_PROGRESS = False  # Prevent duplicate failover runs while leader health is degraded
LAST_LEADER_SAMPLE_REJECTION_CODE = None

# for leader-election cooldown
last_election_time = 0.0
FORMATION_CONFIG_VERSION = 0
LEADER_STREAM_TARGET_VERSION = 0
LEADER_STREAM_TARGET_CHANGED = asyncio.Event()


# ----------------------------- #
#         Helper Functions      #
# ----------------------------- #


def parse_float(field_value, default=0.0):
    """
    Safely convert a field value to float. If it's missing or invalid, log a warning and return default.
    """
    logger = logging.getLogger(__name__)
    try:
        return float(field_value)
    except (TypeError, ValueError):
        logger.warning(f"parse_float: Invalid or missing value '{field_value}', using default={default}")
        return default


def normalize_hw_id(hw_id):
    """Normalize a hardware ID for dict lookups. Returns None for leader/no-follow."""
    try:
        normalized = int(hw_id)
    except (TypeError, ValueError):
        return None

    if normalized <= 0:
        return None
    return str(normalized)


def get_drone_config_for_hw_id(hw_id):
    """Resolve a drone config entry regardless of string/int HW ID input."""
    normalized = normalize_hw_id(hw_id)
    if normalized is None:
        return None
    return DRONE_CONFIG.get(normalized)


def reset_leader_tracking():
    """Drop leader-estimation state when the follow target changes."""
    global LEADER_STATE, LEADER_FAILOVER_IN_PROGRESS
    global LAST_LEADER_SAMPLE_REJECTION_CODE
    LEADER_STATE.clear()
    if LINK_EVIDENCE is not None:
        LINK_EVIDENCE.reset_target()
    LEADER_FAILOVER_IN_PROGRESS = False
    LAST_LEADER_SAMPLE_REJECTION_CODE = None


def bump_formation_config_version(reason: str):
    """Signal the control loop to reset/blend after a live formation change."""
    global FORMATION_CONFIG_VERSION
    FORMATION_CONFIG_VERSION += 1
    logging.getLogger(__name__).info(
        "Formation control version advanced to %s (%s).",
        FORMATION_CONFIG_VERSION,
        reason,
    )


def current_leader_stream_target():
    """Return the currently expected leader-stream target identity."""
    return LEADER_STREAM_TARGET_VERSION, LEADER_HW_ID, LEADER_IP


def leader_stream_target_changed(expected_version, expected_hw_id, expected_ip) -> bool:
    """Detect whether the leader stream must reconnect to a new target."""
    return (
        expected_version != LEADER_STREAM_TARGET_VERSION
        or expected_hw_id != LEADER_HW_ID
        or expected_ip != LEADER_IP
    )


RUNTIME_SESSION = None
CONTROL_AUTHORITY = None
RUNTIME_PHASE = "ready"
RUNTIME_DETAIL = ""
CONFIG_REFRESH_ERROR = None
LINK_EVIDENCE = None
RECOVERY_ENTRY_DEADLINE = None
RECOVERY_ENTRY_VERSION = None


def _link_fields():
    fields = LINK_EVIDENCE.fields(
        hw_id=HW_ID, leader_hw_id=LEADER_HW_ID, leader=LEADER_STATE, own=OWN_STATE,
        source_limit=Params.SMART_SWARM_SOURCE_MAX_AGE_SEC,
        hard_limit=Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC,
    )
    if CONTROL_AUTHORITY is not None and CONTROL_AUTHORITY.has_fresh_mode():
        fields["mode"] = CONTROL_AUTHORITY.mode
        fields["mode_age_ms"] = round((time.monotonic() - CONTROL_AUTHORITY.mode_at) * 1000)
    return fields


def _record_link_event(event, **details):
    if LINK_EVIDENCE is not None and HW_ID is not None:
        LINK_EVIDENCE.emit(event, _link_fields(), **details)


async def _observe_mode_request(action, reason, operation):
    request_id = str(uuid.uuid4())
    details = dict(action=action, reason=reason, request_id=request_id,
                   process_id=os.getpid(), requested_monotonic_ns=time.monotonic_ns(),
                   command_id=getattr(RUNTIME_SESSION, "command_id", None))
    _record_link_event("mode_requested", **details)
    try:
        value = await operation
    except (asyncio.CancelledError, Exception) as exc:
        outcome = ("cancelled" if isinstance(exc, asyncio.CancelledError) else
                   "timeout" if isinstance(exc, asyncio.TimeoutError) else "error")
        _record_link_event("mode_result", **details,
                           outcome=outcome, error=type(exc).__name__, completed_monotonic_ns=time.monotonic_ns())
        raise
    _record_link_event("mode_result", **details, outcome="accepted", completed_monotonic_ns=time.monotonic_ns())
    return value


def publish_owned_follower_mode(mode, observed_at):
    """Update the local supervisor from PX4 events, independent of GCS reporting."""
    if RUNTIME_SESSION is None:
        return
    if IS_LEADER or not LEADER_HW_ID or RUNTIME_PHASE in {"ready", "review_required", "failed", "takeover", "stopped"}:
        mode = None
    RUNTIME_SESSION.publish_owned_mode(HW_ID, LEADER_HW_ID, mode, observed_at)


def publish_runtime_assignment(entry=None, *, force_follow=None, active=True):
    """Publish the active Smart Swarm assignment for local telemetry/API readers."""
    logger = logging.getLogger(__name__)

    if HW_ID is None:
        return

    source = entry
    if source is None:
        source = SWARM_CONFIG.get(str(HW_ID), {})

    try:
        payload = build_runtime_swarm_assignment(
            HW_ID,
            source,
            force_follow=force_follow,
            session_id=RUNTIME_SESSION.command_id if RUNTIME_SESSION else None,
            active=active,
        )
        payload.update(phase=RUNTIME_PHASE, detail=RUNTIME_DETAIL)
        payload.update(runtime_id=getattr(RUNTIME_SESSION, 'runtime_id', None),
                       configuration_revision=topology_revision(list(SWARM_CONFIG.values())))
        payload['applied_revision'] = effective_revision(
            list(SWARM_CONFIG.values()), HW_ID, is_leader=IS_LEADER,
            follow=0 if IS_LEADER else LEADER_HW_ID, offsets=OFFSETS, frame=FRAME,
            controller_running=not _follower_task_missing('control_task'),
            takeover=bool(LEADER_FAILOVER_IN_PROGRESS or (CONTROL_AUTHORITY and CONTROL_AUTHORITY.takeover_reason)),
        )
        if LINK_EVIDENCE is not None and active and LEADER_HW_ID and not IS_LEADER:
            payload["link_observation"] = LINK_EVIDENCE.summary(_link_fields)
        write_runtime_swarm_assignment(payload)
        logger.debug("Published runtime swarm assignment: %s", payload)
    except Exception as exc:
        logger.warning("Failed to publish runtime swarm assignment: %s", exc)


def should_use_local_ned(sample: dict) -> bool:
    """Decide whether local NED can be used directly for Smart Swarm tracking."""
    return bool(
        getattr(Params, "SMART_SWARM_USE_LOCAL_NED_WHEN_VALID", False)
        and sample.get("source_frame") == "local_ned"
        and sample.get("source_time_boot_ms", 0)
    )


def estimate_yaw_rate_deg_s(sample: dict, measurement_time: float) -> float:
    """Use the attitude source clock, never the compatibility arrival-time argument."""
    return leader_heading_rate_deg_s(
        sample, LEADER_STATE,
        max_sample_interval_s=float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC),
    )


def build_leader_measurement_from_sample(sample: dict):
    """Normalize a streamed/polled leader sample into the Smart Swarm internal measurement."""
    if should_use_local_ned(sample):
        leader_n = float(sample.get("local_position_north", 0.0))
        leader_e = float(sample.get("local_position_east", 0.0))
        leader_d = float(sample.get("local_position_down", 0.0))
        vel_n = float(sample.get("local_velocity_north", 0.0))
        vel_e = float(sample.get("local_velocity_east", 0.0))
        vel_d = float(sample.get("local_velocity_down", 0.0))
        source_frame = "local_ned"
    else:
        leader_n, leader_e, leader_d = lla_to_ned(
            sample['position_lat'],
            sample['position_long'],
            sample['position_alt'],
            REFERENCE_POS['latitude'],
            REFERENCE_POS['longitude'],
            REFERENCE_POS['altitude']
        )
        vel_n = float(sample.get('velocity_north', 0.0))
        vel_e = float(sample.get('velocity_east', 0.0))
        vel_d = float(sample.get('velocity_down', 0.0))
        source_frame = "global_lla_ned"

    return {
        'pos_n': leader_n,
        'pos_e': leader_e,
        'pos_d': leader_d,
        'vel_n': vel_n,
        'vel_e': vel_e,
        'vel_d': vel_d,
        'source_frame': source_frame,
    }


def apply_leader_state_sample(sample: dict, source: str) -> bool:
    """Apply one leader sample from WebSocket or HTTP fallback."""
    logger = logging.getLogger(__name__)
    global LEADER_STATE, LAST_LEADER_SAMPLE_REJECTION_CODE

    received_monotonic = time.monotonic()
    received_at_ms = int(time.time() * 1000)
    use_local_ned = should_use_local_ned(sample)
    validity = validate_leader_motion_sample(
        sample,
        expected_hw_id=LEADER_HW_ID,
        use_local_ned=use_local_ned,
        now_epoch_ms=received_at_ms,
        max_source_age_sec=float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC),
    )
    if not validity.valid:
        if LINK_EVIDENCE is not None:
            LINK_EVIDENCE.sample_rejected(f"{validity.source}:{validity.code}")
        log = logger.warning if validity.code != LAST_LEADER_SAMPLE_REJECTION_CODE else logger.debug
        log(
            "Rejected leader motion sample via %s (%s): %s",
            source,
            validity.code,
            validity.reason,
        )
        LAST_LEADER_SAMPLE_REJECTION_CODE = validity.code
        return False

    if LAST_LEADER_SAMPLE_REJECTION_CODE is not None:
        logger.info("Leader motion source recovered via %s.", source)
        LAST_LEADER_SAMPLE_REJECTION_CODE = None

    source_timestamp_field = (
        'local_position_timestamp_ms' if use_local_ned else 'global_position_timestamp_ms'
    )
    motion_source_timestamp_ms = int(sample[source_timestamp_field])
    previous_motion_source_timestamp_ms = int(
        LEADER_STATE.get('motion_source_timestamp_ms', 0) or 0
    )
    position_advanced = motion_source_timestamp_ms > previous_motion_source_timestamp_ms
    attitude_timestamp_ms = int(sample['attitude_timestamp_ms'])
    heading_advanced = attitude_timestamp_ms > int(LEADER_STATE.get('attitude_timestamp_ms', 0))
    if (motion_source_timestamp_ms < previous_motion_source_timestamp_ms
            or not position_advanced and not heading_advanced):
        if LINK_EVIDENCE is not None:
            LINK_EVIDENCE.duplicate += 1
        logger.debug(
            "Ignoring duplicate/out-of-order leader motion sample via %s (%s=%s <= %s).",
            source,
            source_timestamp_field,
            motion_source_timestamp_ms,
            previous_motion_source_timestamp_ms,
        )
        return False

    source_update_monotonic = received_monotonic - float(validity.age_sec or 0.0)
    # Position prediction remains anchored to position-source age. Heading
    # differencing uses its own source clock, never transport jitter.
    measurement_time = received_monotonic

    stream_seq = int(sample.get('stream_seq', 0) or 0)
    telemetry_timestamp_ms = int(sample.get('telemetry_timestamp_ms', 0) or 0)

    previous_seq = int(LEADER_STATE.get('stream_seq', 0) or 0)
    previous_ts_ms = int(LEADER_STATE.get('telemetry_timestamp_ms', 0) or 0)
    if stream_seq and previous_seq and stream_seq <= previous_seq and telemetry_timestamp_ms <= previous_ts_ms:
        if LINK_EVIDENCE is not None:
            LINK_EVIDENCE.duplicate += 1
        logger.debug(
            "Ignoring duplicate/out-of-order leader sample via %s (seq=%s ts_ms=%s <= seq=%s ts_ms=%s).",
            source,
            stream_seq,
            telemetry_timestamp_ms,
            previous_seq,
            previous_ts_ms,
        )
        return False

    if stream_seq and previous_seq and stream_seq > (previous_seq + 1):
        logger.debug(
            "Leader sample gap detected via %s: seq advanced from %s to %s.",
            source,
            previous_seq,
            stream_seq,
        )

    source_time_boot_ms = int(sample.get('source_time_boot_ms', 0) or 0)
    previous_boot_ms = int(LEADER_STATE.get('source_time_boot_ms', 0) or 0)
    if source_time_boot_ms and previous_boot_ms and source_time_boot_ms < previous_boot_ms:
        logger.warning(
            "Leader PX4 boot clock rolled back from %sms to %sms; resetting estimator state.",
            previous_boot_ms,
            source_time_boot_ms,
        )
        reset_leader_tracking()

    measurement = build_leader_measurement_from_sample(sample)
    yaw_deg = float(sample.get('yaw_deg', sample.get('yaw', 0.0)))
    yaw_rate_deg_s = estimate_yaw_rate_deg_s(sample, measurement_time)
    sample_age_ms = max(0, received_at_ms - int(sample.get('emitted_at_ms', received_at_ms) or received_at_ms))

    LEADER_STATE.update({
        **(measurement if position_advanced else {}),
        'yaw': yaw_deg if heading_advanced else LEADER_STATE['yaw'],
        'yaw_rate_deg_s': yaw_rate_deg_s if heading_advanced else LEADER_STATE['yaw_rate_deg_s'],
        'attitude_timestamp_ms': attitude_timestamp_ms if heading_advanced else LEADER_STATE['attitude_timestamp_ms'],
        'attitude_update_time': (received_monotonic - max(
            0.0, (received_at_ms - attitude_timestamp_ms) / 1000.0)) if heading_advanced else LEADER_STATE['attitude_update_time'],
        'update_time': source_update_monotonic if position_advanced else LEADER_STATE['update_time'],
        'received_monotonic': received_monotonic,
        'stream_seq': stream_seq,
        'telemetry_timestamp_ms': telemetry_timestamp_ms,
        'received_at_ms': received_at_ms,
        'emitted_at_ms': int(sample.get('emitted_at_ms', received_at_ms) or received_at_ms),
        'process_boot_id': sample.get('process_boot_id'),
        'capture_activity': dict(sample.get('capture_activity') or {}),
        'activity_received_monotonic': received_monotonic,
        'activity_received_epoch_ms': received_at_ms,
        'sample_age_ms': sample_age_ms,
        'source_time_boot_ms': source_time_boot_ms,
        'motion_source_timestamp_ms': motion_source_timestamp_ms,
        'source_age_sec': validity.age_sec,
        'transport': source,
    })

    if LINK_EVIDENCE is not None:
        LINK_EVIDENCE.sample_accepted(received_monotonic)
    logger.debug(
        "Leader sample via %s applied: seq=%s age_ms=%s frame=%s pos=(%.2f, %.2f, %.2f) vel=(%.2f, %.2f, %.2f)",
        source,
        stream_seq,
        sample_age_ms,
        measurement['source_frame'],
        measurement['pos_n'],
        measurement['pos_e'],
        measurement['pos_d'],
        measurement['vel_n'],
        measurement['vel_e'],
        measurement['vel_d'],
    )
    return True


def assign_leader_target(new_leader_hw_id):
    """Apply a new follow target and reset estimation state."""
    global LEADER_HW_ID, LEADER_IP, LEADER_STREAM_TARGET_VERSION

    normalized = normalize_hw_id(new_leader_hw_id)
    if normalized is None:
        target_changed = LEADER_HW_ID is not None or LEADER_IP is not None
        LEADER_HW_ID = None
        LEADER_IP = None
        if target_changed:
            LEADER_STREAM_TARGET_VERSION += 1
            reset_leader_tracking()
            LEADER_STREAM_TARGET_CHANGED.set()
        return None

    leader_cfg = get_drone_config_for_hw_id(normalized)
    if leader_cfg is None:
        return None

    new_ip = leader_cfg['ip']
    target_changed = normalized != LEADER_HW_ID or new_ip != LEADER_IP
    LEADER_HW_ID = normalized
    LEADER_IP = new_ip
    if target_changed:
        LEADER_STREAM_TARGET_VERSION += 1
        reset_leader_tracking()
        LEADER_STREAM_TARGET_CHANGED.set()
    return leader_cfg


FOLLOWER_MOTION_LEASE = None


async def cancel_follower_tasks(logger):
    """Cancel follower-mode tasks without leaking unfinished coroutines."""
    global FOLLOWER_TASKS, FOLLOWER_MOTION_LEASE

    if not FOLLOWER_TASKS:
        if FOLLOWER_MOTION_LEASE is not None:
            FOLLOWER_MOTION_LEASE.release()
            FOLLOWER_MOTION_LEASE = None
        return

    current_task = asyncio.current_task()
    tasks = list(FOLLOWER_TASKS.items())

    # Signal every sibling before awaiting any one of them. A single task with
    # slow cancellation must never leave another control/setpoint producer
    # running during the shutdown handoff.
    for task_name, task in tasks:
        if task is current_task:
            logger.debug("Follower task %s is completing its own transition.", task_name)
            continue
        if not task.done():
            task.cancel()

    for task_name, task in tasks:
        if task is current_task:
            continue
        try:
            await task
        except asyncio.CancelledError:
            logger.debug("Cancelled follower task: %s", task_name)
        except Exception:
            logger.exception("Follower task %s exited with an error during cancellation", task_name)
    FOLLOWER_TASKS.clear()
    if FOLLOWER_MOTION_LEASE is not None:
        FOLLOWER_MOTION_LEASE.release()
        FOLLOWER_MOTION_LEASE = None


def _follower_task_missing(task_name: str) -> bool:
    task = FOLLOWER_TASKS.get(task_name)
    return task is None or task.done()


def _swarm_reentry_allowed():
    return (RUNTIME_PHASE != 'review_required'
            and (RUNTIME_SESSION is None or RUNTIME_SESSION.allows_reentry()))


def _recovery_entry_current(now=None):
    if RECOVERY_ENTRY_DEADLINE is None:
        return True
    now = time.monotonic() if now is None else now
    return (FORMATION_CONFIG_VERSION == RECOVERY_ENTRY_VERSION
            and now < RECOVERY_ENTRY_DEADLINE
            and 0 <= now - min(LEADER_STATE.get('update_time', float('-inf')),
                              LEADER_STATE.get('attitude_update_time', float('-inf')))
                <= float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC)
            and validate_recovery_source_activity(LEADER_STATE, now_monotonic=now,
                        max_age_sec=MODE_OBSERVATION_TIMEOUT_SEC).valid)


def _assignment_chain_revision(entries):
    normalized = normalize_topology(list(entries.values()))
    wanted = {str(HW_ID), *required_reference_ids(normalized, [str(HW_ID)])}
    return topology_revision([row for row in normalized if str(row['hw_id']) in wanted])


async def ensure_offboard_active_for_follower(drone: System, logger, reason: str) -> bool:
    """Start only from a newly reported eligible native mode."""
    global FOLLOWER_MOTION_LEASE
    from src.mavsdk_server_ownership import MotionControlLease

    authority = CONTROL_AUTHORITY
    if authority is None or authority.releasing or authority.takeover_reason:
        return False
    if not _swarm_reentry_allowed() or not _recovery_entry_current():
        return False
    if FOLLOWER_MOTION_LEASE is None:
        FOLLOWER_MOTION_LEASE = MotionControlLease.acquire(Params.DEFAULT_GRPC_PORT)
        if FOLLOWER_MOTION_LEASE is None:
            return False
    if authority.owns_fresh_offboard():
        return True
    try:
        # Prime only while the observed mode is eligible. Then require another
        # native report before the RPC; telemetry can change during the setter.
        if not authority.can_request_offboard():
            if not await authority.next_mode() or not authority.can_request_offboard():
                return False
        origin = authority.mode_changes
        authority.prime_sender()
        await asyncio.wait_for(drone.offboard.set_velocity_body(VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0)),
                               timeout=MODE_OBSERVATION_TIMEOUT_SEC)
        if not await authority.next_mode() or authority.releasing:
            return False
        if authority.mode_changes != origin:
            authority.preserve_external("PX4 mode changed while preparing follower entry")
            return False
        if not _swarm_reentry_allowed() or not _recovery_entry_current():
            return False
        if not authority.can_request_offboard() or not authority.expect("OFFBOARD"):
            return False
        deadline = authority.pending_until
        superseded = "Newer local flight command superseded follower entry"

        dispatched = False

        async def start_if_current():
            nonlocal dispatched
            # The task can first run after the caller yields to a due override.
            if not _swarm_reentry_allowed() or not _recovery_entry_current() or authority.takeover_reason:
                return False
            if time.monotonic() >= deadline:
                raise asyncio.TimeoutError
            dispatched = True
            await _observe_mode_request("offboard_start", reason, drone.offboard.start())
            return True

        start = asyncio.create_task(start_if_current())
        try:
            while not start.done() and _swarm_reentry_allowed() and not authority.takeover_reason:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise asyncio.TimeoutError
                await asyncio.wait((start,), timeout=min(0.05, remaining))
            if not _swarm_reentry_allowed():
                if dispatched:
                    authority.relinquish_unconfirmed(superseded)
                else:
                    authority.preserve_external(superseded)
                return False
            if authority.takeover_reason or not start.result():
                return False
        finally:
            if not start.done():
                start.cancel()
                await asyncio.gather(start, return_exceptions=True)
            elif not start.cancelled():
                start.exception()
        if not _swarm_reentry_allowed():
            authority.relinquish_unconfirmed(superseded)
            return False
        if not _recovery_entry_current():
            return False
        if not authority.accept_offboard_request():
            return False
        while not authority.owns_fresh_offboard():
            if not _swarm_reentry_allowed():
                authority.relinquish_unconfirmed(superseded)
                return False
            if authority.takeover_reason or time.monotonic() >= deadline:
                authority.relinquish_unconfirmed("PX4 Offboard entry was not confirmed")
                return False
            await asyncio.sleep(0.05)
        if not _swarm_reentry_allowed():
            authority.relinquish_unconfirmed(superseded)
            return False
        if not _recovery_entry_current():
            return False
        logger.info("Follower offboard control active (%s).", reason)
        return True
    except asyncio.CancelledError:
        if authority.pending_mode == "OFFBOARD":
            authority.relinquish_unconfirmed("PX4 Offboard entry was interrupted")
        raise
    except OffboardError as exc:
        authority.relinquish_unconfirmed("PX4 Offboard entry failed")
        logger.error("Failed to start follower offboard control (%s): %s", reason, exc)
        return False
    except Exception as exc:
        authority.relinquish_unconfirmed("PX4 Offboard entry failed")
        logger.error("Unexpected error while starting follower offboard control (%s): %s", reason, exc)
        return False


async def ensure_follower_runtime(drone: System, logger, reason: str) -> bool:
    """Ensure the follower control runtime is fully active and recover crashed tasks."""
    if _follower_task_missing('leader_update_task'):
        FOLLOWER_TASKS['leader_update_task'] = asyncio.create_task(update_leader_state())
    if _follower_task_missing('own_state_task'):
        FOLLOWER_TASKS['own_state_task'] = asyncio.create_task(update_own_state(drone))
    if _follower_task_missing('own_attitude_task'):
        FOLLOWER_TASKS['own_attitude_task'] = asyncio.create_task(update_own_attitude(drone))
    session = RUNTIME_SESSION if reason == "startup" else None
    deadline = time.monotonic() + (30.0 if session else float(Params.SMART_SWARM_LEADER_RECOVERY_WAIT_SEC))
    next_report = 0.0
    while True:
        now = time.monotonic()
        if now >= deadline or not _swarm_reentry_allowed() or CONTROL_AUTHORITY.takeover_reason:
            logger.warning("Follower entry stopped while acquiring navigation data")
            return False
        activity = validate_recovery_source_activity(LEADER_STATE, now_monotonic=now,
                                                     max_age_sec=MODE_OBSERVATION_TIMEOUT_SEC)
        if activity.code == "source_inactive":
            logger.warning("Leader is no longer airborne")
            return False
        own = dict(OWN_STATE)
        if (activity.valid and validate_own_motion_state(own, updated_monotonic=own.get('updated_monotonic'), now_monotonic=now,
                max_age_sec=float(Params.SMART_SWARM_OWN_STATE_MAX_AGE_SEC)).valid
                and _fresh_own_yaw(own, now) is not None
                and 0 <= now-min(LEADER_STATE.get('update_time', float('-inf')),
                                 LEADER_STATE.get('attitude_update_time', float('-inf')))
                        <= float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC)):
            break
        if session and now >= next_report:
            session.phase = "acquiring"
            session.detail = "Waiting for leader data" if not activity.valid else "Acquiring position"
            result = await session.report(HW_ID, LEADER_HW_ID, topology_revision(list(SWARM_CONFIG.values())))
            if result.get("abort"):
                return False
            next_report = now + 2.0
        await asyncio.sleep(.05)
    if not await ensure_offboard_active_for_follower(drone, logger, reason):
        return False
    if _follower_task_missing('control_task'):
        FOLLOWER_TASKS['control_task'] = asyncio.create_task(control_loop(drone))
    return True


async def handle_leader_unavailability(drone: System, logger, reason: str):
    """Hold and rejoin the same session on stable data; explicit overrides win."""
    global LEADER_FAILOVER_IN_PROGRESS, RUNTIME_PHASE, RUNTIME_DETAIL, RECOVERY_ENTRY_DEADLINE, RECOVERY_ENTRY_VERSION

    if CONTROL_AUTHORITY is not None and CONTROL_AUTHORITY.takeover_reason:
        return False
    if LEADER_FAILOVER_IN_PROGRESS:
        logger.debug("Leader failover already in progress (%s).", reason)
        return False

    LEADER_FAILOVER_IN_PROGRESS = True
    RUNTIME_PHASE, RUNTIME_DETAIL = "holding", "Holding — waiting for fresh leader data"
    try:
        started = time.monotonic()
        source_time = min(LEADER_STATE.get('update_time', started),
                          LEADER_STATE.get('attitude_update_time', started))
        if not math.isfinite(source_time):
            source_time = started - float(Params.SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC)
        deadline = source_time + float(Params.SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC)
        if RECOVERY_ENTRY_DEADLINE is not None:
            deadline = min(deadline, RECOVERY_ENTRY_DEADLINE)
        original_boot = LEADER_STATE.get('process_boot_id')
        window = LeaderRecoveryWindow(
            started_at=started,
            wait_sec=float(Params.SMART_SWARM_LEADER_RECOVERY_WAIT_SEC),
            stable_sec=float(Params.SMART_SWARM_LEADER_RECOVERY_STABLE_SEC),
            keep_waiting=Params.SMART_SWARM_LEADER_LOSS_STRATEGY == "hold_recover",
            auto_rejoin_deadline=deadline if Params.SMART_SWARM_LEADER_LOSS_STRATEGY == 'hold_recover' else None,
        )
        target_version = FORMATION_CONFIG_VERSION
        await execute_failsafe(drone, reason=reason, operation_timeout_sec=2.0)
        while True:
            if not _swarm_reentry_allowed():
                _record_link_event("recovery", reason="superseded by newer local flight command", outcome="cancelled")
                return False
            now = time.monotonic()
            own = dict(OWN_STATE)
            own_valid = validate_own_motion_state(
                own, updated_monotonic=own.get('updated_monotonic'),
                now_monotonic=now,
                max_age_sec=float(Params.SMART_SWARM_OWN_STATE_MAX_AGE_SEC),
            ).valid and _fresh_own_yaw(own, now) is not None
            leader_age = now - min(
                float(LEADER_STATE.get('update_time', float('-inf'))),
                float(LEADER_STATE.get('attitude_update_time', float('-inf'))))
            authority = CONTROL_AUTHORITY
            hold_confirmed = bool(
                authority is not None and authority.internal_hold
                and authority.has_fresh_mode(now=now) and authority.mode == "HOLD"
                and authority.armed is True and authority.landed == "IN_AIR"
            )
            source_fresh = 0 <= leader_age <= float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC)
            activity = validate_recovery_source_activity(LEADER_STATE, now_monotonic=now,
                                                        max_age_sec=MODE_OBSERVATION_TIMEOUT_SEC)
            if activity.code == 'source_inactive' or LEADER_STATE.get('process_boot_id') != original_boot:
                RUNTIME_PHASE, RUNTIME_DETAIL = 'review_required', 'Leader changed — review before rejoining'
                return False
            detail = ("Leader data restored — holding while checking stability" if source_fresh
                      else "Holding — waiting for fresh leader data; automatic rejoin armed")
            if RUNTIME_DETAIL != detail:
                RUNTIME_DETAIL = detail
                _record_link_event("recovery_state", reason=reason, detail=detail)
            if Params.SMART_SWARM_LEADER_LOSS_STRATEGY == "hold_recover":
                if (authority is None or authority.takeover_reason
                        or FORMATION_CONFIG_VERSION != target_version):
                    return False
                # A revocation disables re-entry immediately. Keep publishing
                # only genuine protective Hold while native Land takes custody.
                observed = now < getattr(RUNTIME_SESSION, "return_observed_until", 0)
                passive = now < getattr(RUNTIME_SESSION, "return_hold_until", 0)
                if observed and RECOVERY_ENTRY_DEADLINE is None:
                    granted = RUNTIME_SESSION.return_rejoin_until
                    if granted:
                        deadline = window.deadline = granted
                if passive and (not observed or now >= deadline):
                    await asyncio.sleep(0.1)
                    continue
                if not observed and now >= source_time + float(Params.SMART_SWARM_AUTO_REJOIN_MAX_AGE_SEC):
                    break
            outcome = window.observe(
                now=now,
                ready=(hold_confirmed and own_valid
                       and source_fresh and activity.valid),
                sample_time=(LEADER_STATE.get('motion_source_timestamp_ms'), LEADER_STATE.get('attitude_timestamp_ms')),
                cancelled=bool(
                    authority is None or authority.takeover_reason
                    or FORMATION_CONFIG_VERSION != target_version
                ),
            )
            if outcome != "waiting":
                _record_link_event("recovery", reason=reason, outcome=outcome)
            if outcome == "recovered":
                RECOVERY_ENTRY_DEADLINE = deadline
                RECOVERY_ENTRY_VERSION = target_version
                RUNTIME_PHASE, RUNTIME_DETAIL = "acquiring", "Leader data recovered — rejoining smoothly"
                logger.info("Leader data stable again; retaining assigned leader %s.", LEADER_HW_ID)
                return True
            if outcome == "cancelled":
                if authority is not None and not authority.takeover_reason and _swarm_reentry_allowed():
                    RUNTIME_PHASE, RUNTIME_DETAIL = 'review_required', 'Formation changed — review before rejoining'
                return False
            if outcome in {"expired", 'review_required'}:
                break
            await asyncio.sleep(0.1)
        if Params.SMART_SWARM_LEADER_LOSS_STRATEGY != "hold_recover":
            await elect_new_leader()
            return True
        RUNTIME_PHASE = "review_required"
        RUNTIME_DETAIL = "Rejoin required — automatic recovery window ended"
        logger.warning("Leader recovery window expired; follower paused, saved formation unchanged.")
        return False
    finally:
        LEADER_FAILOVER_IN_PROGRESS = False


async def transition_to_leader_mode(drone: System, logger, reason: str):
    """Stop follower control and leave the vehicle in an explicit leader-safe HOLD state."""
    global IS_LEADER

    await execute_failsafe(drone, reason=reason)
    IS_LEADER = True
    assign_leader_target(0)
    await cancel_follower_tasks(logger)

    publish_runtime_assignment(force_follow=0)


async def transition_to_follower_mode(drone: System, new_leader_hw_id, logger, reason: str):
    """Start follower-mode tasks against a validated leader target."""
    global IS_LEADER, RUNTIME_PHASE, RUNTIME_DETAIL

    leader_cfg = assign_leader_target(new_leader_hw_id)
    if leader_cfg is None:
        logger.error("[Periodic Update] Leader config missing for HW_ID=%s", new_leader_hw_id)
        return False

    IS_LEADER = False
    publish_runtime_assignment(force_follow=new_leader_hw_id)
    logger.info("[Periodic Update] Ensuring follower runtime (%s).", reason)
    # Publishing the follower assignment prevents admission of another leader
    # action. An already-running borrowed action keeps movement authority until
    # its cleanup completes. Do not seed Offboard or replace its commands.
    RUNTIME_PHASE = "holding"
    RUNTIME_DETAIL = "Waiting for the current movement to finish"
    from src.mavsdk_server_ownership import MotionControlLease
    global FOLLOWER_MOTION_LEASE
    if FOLLOWER_MOTION_LEASE is None:
        FOLLOWER_MOTION_LEASE = MotionControlLease.acquire(Params.DEFAULT_GRPC_PORT)
        if FOLLOWER_MOTION_LEASE is None:
            return False
    RUNTIME_DETAIL = "Joining formation"
    return await ensure_follower_runtime(drone, logger, reason)

def read_config(filename: str):
    """
    Reads the drone configurations from the config JSON file and populates DRONE_CONFIG.

    Note: x,y positions now come from trajectory CSV files (single source of truth),
    not from config.json.

    Args:
        filename (str): Path to the config JSON file.
    """
    logger = logging.getLogger(__name__)
    global DRONE_CONFIG
    if NATIVE_CONTEXT is not None:
        DRONE_CONFIG = {str(row["hw_id"]): {**row, "hw_id": str(row["hw_id"])}
                        for row in NATIVE_CONTEXT.payload["fleet"]}
        return
    try:
        import json
        with open(filename, 'r') as f:
            data = json.load(f)
        entries = data.get('drones', data) if isinstance(data, dict) else data
        for entry in entries:
            try:
                hw_id = str(int(entry["hw_id"]))
                pos_id = int(entry["pos_id"])

                # Get position from trajectory CSV (single source of truth)
                base_dir = 'shapes_sitl' if Params.sim_mode else 'shapes'
                trajectory_file = os.path.join(
                    os.path.dirname(__file__),  # Project root
                    base_dir,
                    'swarm',
                    'processed',
                    f"Drone {pos_id}.csv"
                )

                x, y = 0.0, 0.0  # Default values
                try:
                    if os.path.exists(trajectory_file):
                        with open(trajectory_file, 'r') as traj_f:
                            traj_reader = csv.DictReader(traj_f)
                            first_waypoint = next(traj_reader, None)
                            if first_waypoint:
                                x = float(first_waypoint.get('px', 0))  # North
                                y = float(first_waypoint.get('py', 0))  # East
                            else:
                                logger.warning(f"Trajectory file empty for pos_id={pos_id}")
                    else:
                        logger.warning(f"Trajectory file not found for pos_id={pos_id}: {trajectory_file}")
                except Exception as e:
                    logger.error(f"Error reading trajectory for pos_id={pos_id}: {e}")

                DRONE_CONFIG[hw_id] = {
                    'hw_id': hw_id,
                    'pos_id': pos_id,
                    'x': x,
                    'y': y,
                    'ip': entry["ip"],
                }
            except ValueError as ve:
                logger.error(f"Invalid data type in config file entry: {entry}. Error: {ve}")
        logger.info(f"Read {len(DRONE_CONFIG)} drone configurations from '{filename}' with positions from trajectory CSV.")
    except FileNotFoundError:
        logger.exception(f"Config file '{filename}' not found.")
        sys.exit(1)
    except Exception:
        logger.exception(f"Error reading config file '{filename}'.")
        sys.exit(1)

def read_swarm(filename: str):
    """
    Reads the swarm configurations from the swarm JSON file and populates SWARM_CONFIG.

    Args:
        filename (str): Path to the swarm JSON file.
    """
    logger = logging.getLogger(__name__)
    if NATIVE_CONTEXT is not None:
        replace_swarm_config(NATIVE_CONTEXT.payload["swarm"], source_name="selected native inputs", announce_level=logging.INFO)
        return
    try:
        import json
        with open(filename, 'r') as f:
            data = json.load(f)
        entries = data.get('assignments', data) if isinstance(data, dict) else data
        replace_swarm_config(entries, source_name=f"local file '{filename}'", announce_level=logging.INFO)
    except FileNotFoundError:
        logger.exception(f"Swarm file '{filename}' not found.")
        sys.exit(1)
    except Exception:
        logger.exception(f"Error reading swarm file '{filename}'.")
        sys.exit(1)


def parse_swarm_entries(entries):
    """Parse raw swarm assignment entries into the normalized in-memory map."""
    logger = logging.getLogger(__name__)
    parsed = {}
    for entry in entries:
        try:
            hw_id = str(int(entry["hw_id"]))
            parsed[hw_id] = {
                'hw_id': hw_id,
                'follow': int(entry["follow"]),
                'offset_x': float(entry["offset_x"]),
                'offset_y': float(entry["offset_y"]),
                'offset_z': float(entry["offset_z"]),
                'frame': str(entry.get("frame", "ned")),
            }
        except (KeyError, TypeError, ValueError) as exc:
            logger.error("Invalid swarm entry %s. Error: %s", entry, exc)
    return parsed


def replace_swarm_config(entries, source_name: str, announce_level=logging.DEBUG):
    """Replace the global swarm assignment map from a raw entry list."""
    global SWARM_CONFIG

    SWARM_CONFIG.clear()
    SWARM_CONFIG.update(parse_swarm_entries(entries))
    logging.getLogger(__name__).log(
        announce_level,
        "Loaded %d swarm configurations from %s.",
        len(SWARM_CONFIG),
        source_name,
    )


async def refresh_swarm_config_from_gcs(logger, source_label: str, session: Optional[aiohttp.ClientSession] = None):
    """
    Refresh swarm assignments from GCS.

    Returns True when the GCS snapshot was fetched and applied, False when the
    local swarm file remains in effect.
    """
    global CONFIG_REFRESH_ERROR
    state_url = f"http://{Params.GCS_IP}:{Params.gcs_api_port}{GCS_CONFIG_SWARM_ROUTE}"
    owns_session = session is None
    active_session = session

    try:
        if active_session is None:
            active_session = aiohttp.ClientSession()

        timeout = aiohttp.ClientTimeout(
            total=float(Params.SMART_SWARM_GCS_CONFIG_TIMEOUT_SEC)
        )
        async with active_session.get(
            state_url,
            headers=gcs_auth_headers(),
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            api_data = await resp.json()

        entries = api_data.get("assignments", api_data) if isinstance(api_data, dict) else api_data
        entries = normalize_topology(entries)  # reject malformed snapshots atomically
        if source_label != "startup" and RECOVERY_OVERRIDE.assignment is not None:
            # Compare parsed slots so JSON numeric/string ID formatting cannot
            # accidentally clear the local recovery decision.
            incoming = parse_swarm_entries(entries)
            own_key = str(HW_ID)
            if own_key in incoming:
                incoming[own_key] = RECOVERY_OVERRIDE.resolve(incoming[own_key])
            entries = list(incoming.values())
        if source_label == "startup" and RUNTIME_SESSION and RUNTIME_SESSION.snapshot:
            if topology_revision(entries) != RUNTIME_SESSION.snapshot.revision:
                raise RuntimeError("Swarm configuration changed after command confirmation")
        replace_swarm_config(
            entries,
            source_name=f"GCS API ({source_label})",
            announce_level=logging.INFO if source_label == "startup" else logging.DEBUG,
        )
        if CONFIG_REFRESH_ERROR:
            logger.info("Swarm configuration refresh recovered")
        CONFIG_REFRESH_ERROR = None
        return True
    except Exception as exc:
        failure = f"{type(exc).__name__}: {exc}"
        log = logger.warning if failure != CONFIG_REFRESH_ERROR else logger.debug
        log(
            "[%s] Failed to refresh swarm configuration from GCS; continuing with local swarm file. Error: %s",
            source_label,
            exc,
        )
        CONFIG_REFRESH_ERROR = failure
        return False
    finally:
        if owns_session and active_session is not None:
            await active_session.close()

def get_mavsdk_server_path():
    """
    Constructs the absolute path to the mavsdk_server executable.

    Returns:
        str: Path to mavsdk_server.
    """
    # Match the installer: the pinned server lives beside this mission script.
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "mavsdk_server")

# ----------------------------- #
#       MAVSDK Server Control   #
# ----------------------------- #

def start_mavsdk_server(udp_port: int):
    """
    Start MAVSDK server instance for the drone.

    Args:
        udp_port (int): UDP port for MAVSDK server communication.

    Returns:
        subprocess.Popen: MAVSDK server subprocess if started successfully, else None.
    """
    logger = logging.getLogger(__name__)
    try:
        # Check if MAVSDK server is already running
        is_running, pid = check_mavsdk_server_running(Params.DEFAULT_GRPC_PORT)
        if is_running:
            logger.info(f"MAVSDK server already running on port {Params.DEFAULT_GRPC_PORT}. Terminating...")
            try:
                psutil.Process(pid).terminate()
                psutil.Process(pid).wait(timeout=5)
                logger.info(f"Terminated existing MAVSDK server with PID: {pid}")
            except psutil.NoSuchProcess:
                logger.warning(f"No process found with PID: {pid} to terminate.")
            except psutil.TimeoutExpired:
                logger.warning(f"Process with PID: {pid} did not terminate gracefully. Killing it.")
                psutil.Process(pid).kill()
                psutil.Process(pid).wait()
                logger.info(f"Killed MAVSDK server with PID: {pid}")

        # Construct the absolute path to mavsdk_server
        mavsdk_server_path = get_mavsdk_server_path()

        logger.debug(f"Constructed MAVSDK server path: {mavsdk_server_path}")

        if not os.path.isfile(mavsdk_server_path):
            logger.error(f"mavsdk_server executable not found at '{mavsdk_server_path}'.")
            sys.exit(1)  # Exit the program as the server is essential

        if not os.access(mavsdk_server_path, os.X_OK):
            logger.info(f"Setting executable permissions for '{mavsdk_server_path}'.")
            os.chmod(mavsdk_server_path, 0o755)

        # Start the MAVSDK server
        mavsdk_server = subprocess.Popen(
            [mavsdk_server_path, "-p", str(Params.DEFAULT_GRPC_PORT), udp_listen_url(udp_port)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE
        )
        logger.info(
            f"MAVSDK server started with gRPC port {Params.DEFAULT_GRPC_PORT} and UDP port {udp_port}."
        )

        # Optionally, you can start logging the MAVSDK server output asynchronously
        asyncio.create_task(log_mavsdk_output(mavsdk_server))

        # Wait until the server is listening on the gRPC port
        if not wait_for_port(Params.DEFAULT_GRPC_PORT, timeout=Params.PRE_FLIGHT_TIMEOUT):
            logger.error(f"MAVSDK server did not start listening on port {Params.DEFAULT_GRPC_PORT} within timeout.")
            mavsdk_server.terminate()
            return None

        logger.info("MAVSDK server is now listening on gRPC port.")
        return mavsdk_server

    except FileNotFoundError:
        logger.error("mavsdk_server executable not found. Ensure it is present in the specified directory.")
        return None
    except Exception:
        logger.exception("Error starting MAVSDK server")
        return None

def check_mavsdk_server_running(port):
    """
    Checks if the MAVSDK server is running on the specified gRPC port.

    Args:
        port (int): The gRPC port to check.

    Returns:
        tuple: (is_running (bool), pid (int or None))
    """
    for proc in psutil.process_iter(['pid', 'name']):
        try:
            for conn in proc.net_connections(kind='inet'):
                if conn.laddr.port == port:
                    return True, proc.info['pid']
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    return False, None

def wait_for_port(port, host='localhost', timeout=Params.PRE_FLIGHT_TIMEOUT):
    """
    Wait until a port starts accepting TCP connections.

    Args:
        port (int): The port to check.
        host (str): The hostname to check.
        timeout (float): The maximum time to wait in seconds.

    Returns:
        bool: True if the port is open, False if the timeout was reached.
    """
    start_time = time.time()
    while True:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except (ConnectionRefusedError, socket.timeout, OSError):
            if time.time() - start_time >= timeout:
                return False
            time.sleep(0.1)

async def log_mavsdk_output(mavsdk_server):
    """Drain both native streams concurrently with their declared severity."""
    from src.mavsdk_server_logging import drain_mavsdk_output
    await drain_mavsdk_output(mavsdk_server, logging.getLogger(__name__))


def stop_mavsdk_server(mavsdk_server, timeout_sec: float = 5.0):
    """
    Stop the MAVSDK server instance.

    Args:
        mavsdk_server (subprocess.Popen): MAVSDK server subprocess.
        timeout_sec: Grace period before the server is force-stopped.
    """
    logger = logging.getLogger(__name__)
    try:
        if mavsdk_server.poll() is None:
            logger.info("Stopping MAVSDK server...")
            mavsdk_server.terminate()
            try:
                mavsdk_server.wait(timeout=max(0.01, float(timeout_sec)))
                logger.info("MAVSDK server terminated gracefully.")
            except subprocess.TimeoutExpired:
                logger.warning("MAVSDK server did not terminate gracefully. Killing it.")
                mavsdk_server.kill()
                mavsdk_server.wait(timeout=max(0.01, float(timeout_sec)))
                logger.info("MAVSDK server killed forcefully.")
        else:
            logger.debug("MAVSDK server has already terminated.")
    except Exception:
        logger.exception("Error stopping MAVSDK server")
        raise


async def update_swarm_config_periodically(drone):
    """
    Watches/reconciles the GCS configuration and serially updates
    global parameters such as role, formation offsets, and leader information.

    If a role change is detected (e.g., switching from follower to leader or vice versa),
    it starts or cancels follower-specific tasks accordingly.

    NOTE: Requires Params.GCS_IP and Params.gcs_api_port to be set.
    """
    global SWARM_CONFIG, IS_LEADER, OFFSETS, FRAME
    global LEADER_HW_ID, LEADER_IP, FOLLOWER_TASKS
    global HW_ID

    logger = logging.getLogger(__name__)

    str_hw_id = str(HW_ID)
    if not DRONE_CONFIG.get(str_hw_id):
        logger.error(f"[Periodic Update] Cannot resolve drone config for HW_ID={HW_ID}")
        return

    subscription = FormationSubscription(
        f"http://{Params.GCS_IP}:{Params.gcs_api_port}{GCS_CONFIG_SWARM_ROUTE}",
        gcs_auth_headers(),
        fallback_sec=Params.SMART_SWARM_CONFIG_REFRESH_INTERVAL_SEC,
        reconcile_sec=Params.SMART_SWARM_CONFIG_RECONCILE_INTERVAL_SEC,
        request_timeout_sec=Params.SMART_SWARM_GCS_CONFIG_TIMEOUT_SEC,
        backoff_max_sec=Params.SMART_SWARM_CONFIG_BACKOFF_MAX_SEC,
    )
    async with subscription.run():
        async for entries in subscription.updates():
            try:
                incoming = parse_swarm_entries(normalize_topology(entries))
                if LEADER_FAILOVER_IN_PROGRESS or RECOVERY_ENTRY_DEADLINE is not None or RUNTIME_PHASE == 'review_required':
                    if _assignment_chain_revision(incoming) != _assignment_chain_revision(SWARM_CONFIG):
                        bump_formation_config_version('assignment changed during Hold')
                    continue
                if RECOVERY_OVERRIDE.assignment is not None and str_hw_id in incoming:
                    incoming[str_hw_id] = RECOVERY_OVERRIDE.resolve(incoming[str_hw_id])
                replace_swarm_config(list(incoming.values()), "GCS formation subscription")

                # Grab this drone's new config
                new_cfg = SWARM_CONFIG.get(str(HW_ID))
                if new_cfg is None:
                    logger.error(f"[Periodic Update] No swarm entry for HW_ID={HW_ID}")
                else:
                    config_changed = False
                    # Determine new role/offsets/frame
                    new_offsets     = {
                        'x':   new_cfg['offset_x'],
                        'y':   new_cfg['offset_y'],
                        'z':   new_cfg['offset_z']
                    }
                    new_frame       = new_cfg['frame']
                    new_leader      = new_cfg['follow']
                    new_is_leader   = (new_leader == 0)

                    # ROLE CHANGE?
                    if new_is_leader != IS_LEADER:
                        logger.info(
                            "[Periodic Update] Role change: %s → %s",
                            "Leader" if IS_LEADER else "Follower",
                            "Leader" if new_is_leader else "Follower"
                        )
                        config_changed = True

                        if new_is_leader:
                            await transition_to_leader_mode(drone, logger, "config update")
                        else:
                            # No follower controller exists yet: install the complete
                            # reference before any new controller task can execute.
                            OFFSETS.update(new_offsets)
                            FRAME = new_frame
                            await transition_to_follower_mode(drone, new_leader, logger, "config update")
                    elif not new_is_leader and _follower_task_missing('control_task'):
                        # A role change can wait behind a leader action. Retry
                        # against the latest assignment, not a stale queued one.
                        OFFSETS.update(new_offsets)
                        FRAME = new_frame
                        await transition_to_follower_mode(drone, new_leader, logger, "pending role change")

                    # Handle leader change if drone is a follower
                    if not new_is_leader:
                        new_leader_hw_id = normalize_hw_id(new_leader)
                        if new_leader_hw_id != LEADER_HW_ID:
                            logger.info(f"[Periodic Update] Leader change detected. Following new leader {new_leader}.")
                            config_changed = True
                            leader_cfg = assign_leader_target(new_leader)
                            if not leader_cfg:
                                logger.error("[Periodic Update] Leader config missing for HW_ID=%s", LEADER_HW_ID)
                            else:
                                logger.info(f"[Periodic Update] Following new leader at {LEADER_IP}")

                    # OFFSET CHANGE?
                    if new_offsets != OFFSETS:
                        logger.info(
                            "[Periodic Update] Offsets changed: %s → %s",
                            OFFSETS, new_offsets
                        )
                        config_changed = True
                        OFFSETS.update(new_offsets)

                    # FRAME CHANGE?
                    if new_frame != FRAME:
                        logger.info(
                            "[Periodic Update] Frame changed: %s → %s",
                            FRAME, new_frame
                        )
                        config_changed = True
                        FRAME = new_frame

                    if config_changed:
                        bump_formation_config_version("swarm config update")
                    # This is effective-state telemetry, never a desired-state receipt.
                    publish_runtime_assignment()

            except Exception as e:
                logger.exception(f"[Periodic Update] Error fetching/updating swarm config: {e}")

            # The subscription owns retries, reconnects and bounded HTTP fallback.



# ----------------------------- #
#    Leader State Update Task   #
# ----------------------------- #

async def update_leader_state():
    """Acquire motion independently of the control loop's unchanged safety policy."""
    supervisor = LeaderStateSupervisor(
        current_leader_stream_target,
        LEADER_STREAM_TARGET_CHANGED,
        apply_leader_state_sample,
        LeaderTransportPolicy(
            port=Params.drone_api_port,
            poll_interval=1.0 / max(1.0, float(Params.SMART_SWARM_HTTP_FALLBACK_RATE_HZ)),
            request_timeout=float(Params.SMART_SWARM_LEADER_STATE_TIMEOUT_SEC),
            connect_timeout=float(Params.SMART_SWARM_STREAM_CONNECT_TIMEOUT_SEC),
            sample_idle_timeout=float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC),
            backoff_initial=float(Params.SMART_SWARM_STREAM_BACKOFF_INITIAL_SEC),
            backoff_max=float(Params.SMART_SWARM_STREAM_BACKOFF_MAX_SEC),
            stream_enabled=bool(Params.SMART_SWARM_USE_REALTIME_STREAM),
            http_enabled=bool(Params.SMART_SWARM_ENABLE_HTTP_FALLBACK),
            quality_probe_enabled=bool(Params.SMART_SWARM_PEER_PATH_QUALITY_ENABLED),
        ),
        observe=LINK_EVIDENCE.transport_event if LINK_EVIDENCE is not None else None,
        follower_id=HW_ID, use_local_ned=should_use_local_ned,
        endpoint_policy=(lambda hw: NATIVE_CONTEXT.peer_endpoint_policy(int(hw))) if NATIVE_CONTEXT is not None else None,
        validate_sample=lambda sample: validate_leader_motion_sample(
            sample, expected_hw_id=LEADER_HW_ID,
            use_local_ned=should_use_local_ned(sample), now_epoch_ms=int(time.time() * 1000),
            max_source_age_sec=float(Params.SMART_SWARM_SOURCE_MAX_AGE_SEC)).valid,
    )
    await supervisor.run()

        
async def elect_new_leader():
    """
    Elect a new leader when the current leader is unreachable.
    The exact failover policy is controlled by Params.SMART_SWARM_LEADER_LOSS_STRATEGY.
    """
    global last_election_time
    global SWARM_CONFIG, LEADER_HW_ID, LEADER_IP
    global IS_LEADER, FOLLOWER_TASKS, DRONE_INSTANCE

    now = time.time()
    # Cooldown guard
    if now - last_election_time < Params.SMART_SWARM_LEADER_ELECTION_COOLDOWN_SEC:
        logging.getLogger(__name__).debug(
            f"Election skipped; only {now-last_election_time:.1f}s since last "
            f"(<{Params.SMART_SWARM_LEADER_ELECTION_COOLDOWN_SEC}s cooldown)."
        )
        return
    last_election_time = now

    logger = logging.getLogger(__name__)
    old_leader = LEADER_HW_ID
    strategy = getattr(Params, "SMART_SWARM_LEADER_LOSS_STRATEGY", "upstream_or_hold")
    failover = choose_leader_loss_response(
        self_hw_id=HW_ID,
        current_leader_hw_id=old_leader,
        swarm_config=SWARM_CONFIG,
        strategy=strategy,
    )
    logger.warning(
        "Leader-loss failover resolved using strategy '%s': %s",
        failover["strategy"],
        failover["reason"],
    )

    original = dict(SWARM_CONFIG[str(HW_ID)])
    if failover["action"] == "self_hold":
        SWARM_CONFIG[str(HW_ID)]['follow'] = 0
        bump_formation_config_version("leader loss self-hold")
        try:
            await notify_gcs_of_leader_change(0)
        except Exception:
            logger.warning("GCS notify failed for self-promotion during failover.")
        RECOVERY_OVERRIDE.remember(original, SWARM_CONFIG[str(HW_ID)])
        await transition_to_leader_mode(DRONE_INSTANCE, logger, "leader loss failover")
        return

    new_leader = failover["leader_hw_id"]
    if new_leader is None:
        logger.warning("Failover did not resolve a leader candidate; entering HOLD mode.")
        SWARM_CONFIG[str(HW_ID)]['follow'] = 0
        bump_formation_config_version("leader loss no safe candidate")
        RECOVERY_OVERRIDE.remember(original, SWARM_CONFIG[str(HW_ID)])
        await transition_to_leader_mode(DRONE_INSTANCE, logger, "leader loss failover")
        return

    logger.info("Attempting failover to Drone %s.", new_leader)
    try:
        projected = recovery_assignment(HW_ID, new_leader, SWARM_CONFIG, strategy=strategy)
        accepted = await notify_gcs_of_leader_change(new_leader)
    except ValueError as exc:
        logger.warning("%s", exc)
        accepted = False
    if accepted and assign_leader_target(new_leader) is not None:
        SWARM_CONFIG[str(HW_ID)] = projected
        OFFSETS.update({axis: projected[f'offset_{axis}'] for axis in ('x', 'y', 'z')})
        bump_formation_config_version(f"leader failover to {new_leader}")
        RECOVERY_OVERRIDE.remember(original, projected)
        publish_runtime_assignment(SWARM_CONFIG.get(str(HW_ID), {}), force_follow=new_leader)
        logger.info("Leader failover committed: now following %s @ %s", new_leader, LEADER_IP)
        return

    logger.warning(
        "Leader failover to %s could not be committed; reverting to self-hold for safety.",
        new_leader,
    )
    SWARM_CONFIG[str(HW_ID)]['follow'] = 0
    bump_formation_config_version("leader failover rejected")
    try:
        await notify_gcs_of_leader_change(0)
    except Exception:
        logger.warning("GCS notify failed while reverting to self-hold after failover rejection.")
    RECOVERY_OVERRIDE.remember(original, SWARM_CONFIG[str(HW_ID)])
    await transition_to_leader_mode(DRONE_INSTANCE, logger, "failover commit rejected")



    
    
async def notify_gcs_of_leader_change(new_leader_hw_id) -> bool:
    """
    Ask the GCS to validate a session-only recovery assignment.
    Returns True if the GCS accepted the change, False otherwise.
    """
    logger = logging.getLogger(__name__)

    if RUNTIME_SESSION and RUNTIME_SESSION.snapshot:
        try:
            # Self-hold callers have already updated the local follow field.
            # Reconstruct the pre-recovery revision for compare-and-save.
            entries = [dict(m) for m in SWARM_CONFIG.values()]
            for entry in entries:
                if str(entry['hw_id']) == str(HW_ID):
                    entry['follow'] = int(LEADER_HW_ID or 0)
            await RUNTIME_SESSION.commit_recovery(HW_ID, new_leader_hw_id, topology_revision(entries))
            return True
        except Exception as exc:
            logger.warning("Session recovery write not accepted (%s); retaining local Hold if needed", type(exc).__name__)
            return False

    gcs_ip = Params.GCS_IP
    notify_url = (
        f"http://{gcs_ip}:{Params.gcs_api_port}"
        f"{GCS_CONFIG_SWARM_ASSIGNMENT_ROUTE_TEMPLATE.format(hw_id=int(HW_ID))}"
    )
    payload = {
        'follow': int(new_leader_hw_id),
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.patch(
                notify_url,
                json=payload,
                headers=gcs_auth_headers(),
                timeout=aiohttp.ClientTimeout(
                    total=float(Params.SMART_SWARM_GCS_NOTIFY_TIMEOUT_SEC)
                ),
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                if data.get('status') == 'success':
                    logger.info(f"GCS accepted leader change for HW_ID={HW_ID}")
                    return True
                else:
                    logger.warning(f"GCS rejected leader change: {data}")
                    return False
    except Exception as e:
        logger.error(f"Error notifying GCS of leader change for HW_ID={HW_ID}: {e}")
        return False




# ----------------------------- #
#    Own State Update Task      #
# ----------------------------- #

async def update_own_state(drone: System):
    """
    Keep the follower's own NED motion stream alive and timestamped.
    """
    logger = logging.getLogger(__name__)
    global OWN_STATE
    last_failure = None
    backoff_sec = 0.25
    while True:
        try:
            await drone.telemetry.set_rate_position_velocity_ned(float(Params.SMART_SWARM_CONTROL_RATE_HZ))
        except Exception as exc:
            logger.debug("Could not raise own-state telemetry rate for Smart Swarm: %s", exc)

        try:
            async for position_velocity in drone.telemetry.position_velocity_ned():
                if last_failure is not None:
                    logger.info("Own NED telemetry stream recovered.")
                    last_failure = None
                backoff_sec = 0.25
                position = position_velocity.position
                velocity = position_velocity.velocity
                OWN_STATE['pos_n'] = position.north_m
                OWN_STATE['pos_e'] = position.east_m
                OWN_STATE['pos_d'] = position.down_m
                OWN_STATE['vel_n'] = velocity.north_m_s
                OWN_STATE['vel_e'] = velocity.east_m_s
                OWN_STATE['vel_d'] = velocity.down_m_s
                OWN_STATE['timestamp'] = time.time()
                OWN_STATE['updated_monotonic'] = time.monotonic()
            raise RuntimeError("own NED telemetry stream ended")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
            log = logger.warning if failure != last_failure else logger.debug
            log("Own NED telemetry stream unavailable; retrying: %s", failure)
            last_failure = failure
            await asyncio.sleep(backoff_sec)
            backoff_sec = min(2.0, backoff_sec * 2.0)


async def update_own_attitude(drone: System):
    """Keep a fresh yaw seed so Smart Swarm never steps to leader yaw."""
    logger = logging.getLogger(__name__)
    last_failure = None
    backoff_sec = 0.25
    while True:
        try:
            await drone.telemetry.set_rate_attitude_euler(
                float(Params.SMART_SWARM_CONTROL_RATE_HZ)
            )
        except Exception as exc:
            logger.debug("Could not raise own-yaw telemetry rate for Smart Swarm: %s", exc)

        try:
            async for attitude in drone.telemetry.attitude_euler():
                if last_failure is not None:
                    logger.info("Own yaw telemetry stream recovered.")
                    last_failure = None
                backoff_sec = 0.25
                yaw_deg = float(attitude.yaw_deg)
                if not np.isfinite(yaw_deg):
                    logger.warning("Ignoring non-finite own yaw from PX4 telemetry.")
                    continue
                OWN_STATE['yaw_deg'] = yaw_deg
                OWN_STATE['yaw_updated_monotonic'] = time.monotonic()
            raise RuntimeError("own yaw telemetry stream ended")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
            log = logger.warning if failure != last_failure else logger.debug
            log("Own yaw telemetry stream unavailable; retrying: %s", failure)
            last_failure = failure
            await asyncio.sleep(backoff_sec)
            backoff_sec = min(2.0, backoff_sec * 2.0)

# ----------------------------- #
#          Control Loop         #
# ----------------------------- #


def _build_follower_motion_controller(seed_yaw_deg: float) -> FollowerMotionController:
    """Build one controller from the centralized Smart Swarm policy."""
    max_dt = float(Params.SMART_SWARM_MAX_COMMAND_DT_SEC)
    return FollowerMotionController(
        position_gain=float(Params.SMART_SWARM_POSITION_GAIN),
        velocity_gain=float(Params.SMART_SWARM_KV),
        leader_velocity_feedforward=float(Params.SMART_SWARM_LEADER_VELOCITY_FEEDFORWARD),
        max_yaw_rate_deg_s=float(Params.SMART_SWARM_MAX_YAW_RATE_DEG_S),
        max_dt_s=max_dt,
        seed_yaw_deg=seed_yaw_deg,
        formation_guard=FormationGuard(
            capture_horizontal_m=float(Params.SMART_SWARM_CAPTURE_HORIZONTAL_M),
            capture_vertical_m=float(Params.SMART_SWARM_CAPTURE_VERTICAL_M),
            capture_stable_sec=float(Params.SMART_SWARM_CAPTURE_STABLE_SEC),
            tracking_horizontal_m=float(Params.SMART_SWARM_TRACKING_HORIZONTAL_M),
            tracking_vertical_m=float(Params.SMART_SWARM_TRACKING_VERTICAL_M),
        ),
        velocity_shaper=NedVelocityCommandShaper(
            max_horizontal_speed_m_s=float(Params.SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S),
            max_vertical_speed_m_s=float(Params.SMART_SWARM_MAX_VERTICAL_SPEED_M_S),
            max_acceleration_m_s2=float(Params.SMART_SWARM_MAX_ACCELERATION_M_S2),
            max_jerk_m_s3=float(Params.SMART_SWARM_MAX_JERK_M_S3),
            max_dt_s=max_dt,
        ),
        position_deadband_m=float(Params.SMART_SWARM_POSITION_DEADBAND_M),
        vertical_deadband_m=float(Params.SMART_SWARM_VERTICAL_DEADBAND_M),
        position_filter_time_constant_s=float(
            Params.SMART_SWARM_POSITION_FILTER_TIME_CONSTANT_SEC
        ),
        position_softening_m=float(Params.SMART_SWARM_POSITION_SOFTENING_M),
        vertical_softening_m=float(Params.SMART_SWARM_VERTICAL_SOFTENING_M),
    )


def _leader_motion_confidence(leader_age_sec: float) -> float:
    """Ramp the complete follower request to zero by the hard-stale deadline."""
    full_sec = max(float(Params.SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC), 0.0)
    hard_sec = max(float(Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC), full_sec + 1e-3)
    if leader_age_sec <= full_sec:
        return 1.0
    if leader_age_sec >= hard_sec:
        return 0.0
    return max(0.0, 1.0 - ((leader_age_sec - full_sec) / (hard_sec - full_sec)))


def _fresh_own_yaw(snapshot: dict, current_time: float) -> float | None:
    """Return a finite, fresh yaw seed from the follower's own PX4 stream."""
    try:
        yaw = float(snapshot.get('yaw_deg'))
        updated = float(snapshot.get('yaw_updated_monotonic'))
    except (TypeError, ValueError):
        return None
    age = current_time - updated
    if (
        not np.isfinite(yaw)
        or not np.isfinite(updated)
        or updated <= 0
        or age < 0
        or age > float(Params.SMART_SWARM_OWN_STATE_MAX_AGE_SEC)
    ):
        return None
    return yaw


async def control_loop(drone: System):
    """
    Control loop that sends offboard setpoints to the drone based on the leader state.

    Args:
        drone (System): MAVSDK drone system instance.
    """
    logger = logging.getLogger(__name__)
    global RUNTIME_PHASE, RUNTIME_DETAIL, RECOVERY_ENTRY_DEADLINE
    loop_interval = 1 / float(Params.SMART_SWARM_CONTROL_RATE_HZ)
    led_controller = LEDController.get_instance()
    led_controller.set_color(0, 255, 0)  # Green to indicate control loop started

    previous_time = None
    state_gate_status = None
    motion_status = None
    applied_config_version = FORMATION_CONFIG_VERSION
    controller = None
    own_invalid_since = None
    leader_missing_since = None
    offboard_active = True
    reset_controller_after_entry = False
    next_tick = time.monotonic()

    async def wait_tick():
        nonlocal next_tick
        now = time.monotonic()
        next_tick += loop_interval
        if next_tick <= now:
            next_tick = now + loop_interval
        await asyncio.sleep(max(0.0, next_tick - now))

    async def send_decision(decision, *, context=None):
        authority = CONTROL_AUTHORITY
        if authority is None:
            return False
        async with authority.setpoint_lock:
            if (authority is not CONTROL_AUTHORITY or authority.releasing
                    or not authority.owns_fresh_offboard()):
                return False
            if context is not None:
                expected_authority, expected_target, expected_version, leader, own = context
                now = time.monotonic()
                if (authority is not expected_authority or IS_LEADER
                        or current_leader_stream_target() != expected_target
                        or FORMATION_CONFIG_VERSION != expected_version
                        or now - min(leader['update_time'], leader['attitude_update_time'])
                           >= float(Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC)
                        or not validate_own_motion_state(own,
                            updated_monotonic=own.get('updated_monotonic'), now_monotonic=now,
                            max_age_sec=float(Params.SMART_SWARM_OWN_STATE_MAX_AGE_SEC)).valid
                        or _fresh_own_yaw(own, now) is None):
                    return False
            started = time.monotonic()
            await asyncio.wait_for(drone.offboard.set_velocity_ned(VelocityNedYaw(
                float(decision.velocity_ned[0]),
                float(decision.velocity_ned[1]),
                float(decision.velocity_ned[2]),
                float(decision.yaw_deg),
            )), timeout=MODE_OBSERVATION_TIMEOUT_SEC)
        if LINK_EVIDENCE is not None:
            LINK_EVIDENCE.setpoint_sent(time.monotonic() - started)
        return True

    try:
        while True:
            if CONTROL_AUTHORITY is not None and CONTROL_AUTHORITY.takeover_reason:
                return
            current_time = time.monotonic()
            if (RECOVERY_ENTRY_DEADLINE is not None
                    and FORMATION_CONFIG_VERSION != RECOVERY_ENTRY_VERSION):
                await execute_failsafe(drone, reason='assignment changed during rejoin')
                RUNTIME_PHASE, RUNTIME_DETAIL = 'review_required', 'Formation changed — review before rejoining'
                return
            if RECOVERY_ENTRY_DEADLINE is not None and current_time >= RECOVERY_ENTRY_DEADLINE:
                await execute_failsafe(drone, reason='automatic rejoin deadline expired')
                RUNTIME_PHASE, RUNTIME_DETAIL = 'review_required', 'Rejoin required — automatic recovery window ended'
                return
            dt = max(1e-3, current_time - previous_time) if previous_time else loop_interval
            previous_time = current_time

            own_snapshot = dict(OWN_STATE)
            own_validity = validate_own_motion_state(
                own_snapshot,
                updated_monotonic=own_snapshot.get('updated_monotonic'),
                now_monotonic=current_time,
                max_age_sec=float(Params.SMART_SWARM_OWN_STATE_MAX_AGE_SEC),
            )
            own_yaw = _fresh_own_yaw(own_snapshot, current_time)
            own_state_ready = own_validity.valid and own_yaw is not None
            leader_state_ready = 'update_time' in LEADER_STATE

            if not own_state_ready:
                RUNTIME_PHASE, RUNTIME_DETAIL = "holding", "Waiting for fresh vehicle position"
                if state_gate_status != 'own':
                    logger.warning(
                        "Follower motion suspended while own-state evidence is unavailable: %s",
                        own_validity.reason if not own_validity.valid else "own yaw is unavailable or stale",
                    )
                    state_gate_status = 'own'
                if own_invalid_since is None:
                    own_invalid_since = current_time
                if controller is not None and offboard_active:
                    decision = controller.suspend(dt_s=dt, reason="own motion state unavailable")
                    await send_decision(decision)
                if (
                    offboard_active
                    and own_invalid_since is not None
                    and current_time - own_invalid_since > float(
                        Params.SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC)
                ):
                    _record_link_event(
                        "hold_decision", reason="own motion state remained stale",
                        validation=own_validity.code if not own_validity.valid else "own_yaw_unavailable",
                        trigger_age_ms=round((current_time - own_invalid_since) * 1000),
                        threshold_ms=round(Params.SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC * 1000),
                    )
                    await execute_failsafe(drone, reason="own motion state remained stale")
                    offboard_active = False
                await wait_tick()
                continue

            own_invalid_since = None
            if controller is None:
                controller = _build_follower_motion_controller(own_yaw)

            if not leader_state_ready:
                RUNTIME_PHASE, RUNTIME_DETAIL = "tracking_degraded", "Waiting for fresh leader position"
                if state_gate_status != 'leader':
                    logger.info("Follower holding zero while waiting for a valid leader-state lock.")
                    state_gate_status = 'leader'
                if offboard_active:
                    await send_decision(
                        controller.suspend(dt_s=dt, reason="leader motion state unavailable")
                    )
                if leader_missing_since is None:
                    leader_missing_since = current_time
                elif (
                    current_time - leader_missing_since
                    >= float(Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC)
                ):
                    logger.warning(
                        "No valid leader motion lock for %.3fs; leaving Offboard and starting failover.",
                        current_time - leader_missing_since,
                    )
                    _record_link_event(
                        "hold_decision", reason="initial leader motion unavailable",
                        trigger_age_ms=round((current_time - leader_missing_since) * 1000),
                        threshold_ms=round(Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000),
                    )
                    recovered = await handle_leader_unavailability(
                        drone,
                        logger,
                        "initial leader motion unavailable",
                    )
                    if IS_LEADER:
                        return
                    if not recovered:
                        if RUNTIME_PHASE == 'review_required':
                            return
                        await asyncio.Event().wait()
                    leader_missing_since = current_time
                    offboard_active = False
                await wait_tick()
                continue

            leader_age = current_time - min(
                float(LEADER_STATE['update_time']),
                float(LEADER_STATE.get('attitude_update_time', float('-inf'))))
            if leader_age >= float(Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC):
                logger.warning(
                    "Leader motion stale for %.3fs; leaving Offboard and starting failover.",
                    leader_age,
                )
                _record_link_event(
                    "hold_decision", reason="control-loop stale leader motion",
                    trigger_age_ms=round(leader_age * 1000) if math.isfinite(leader_age) else None,
                    threshold_ms=round(Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000),
                )
                recovered = await handle_leader_unavailability(drone, logger, "control-loop stale leader motion")
                if IS_LEADER:
                    return
                if not recovered:
                    if RUNTIME_PHASE == 'review_required':
                        return
                    await asyncio.Event().wait()
                offboard_active = False
                await wait_tick()
                continue

            leader_missing_since = None
            source_activity = validate_recovery_source_activity(LEADER_STATE,
                now_monotonic=current_time, max_age_sec=MODE_OBSERVATION_TIMEOUT_SEC)
            if source_activity.code == 'source_inactive':
                await execute_failsafe(drone, reason='leader ended ordinary following')
                RUNTIME_PHASE, RUNTIME_DETAIL = 'review_required', source_activity.reason
                return
            if not offboard_active:
                if not await ensure_offboard_active_for_follower(
                    drone,
                    logger,
                    "fresh motion evidence recovered",
                ):
                    await wait_tick()
                    continue
                offboard_active = True
                reset_controller_after_entry = True
                # Entry awaits SDK/mode observations. Re-read all motion and
                # authority evidence on the next turn before computing motion.
                continue

            if reset_controller_after_entry:
                controller.reset_after_offboard_hold(seed_yaw_deg=own_yaw)
                reset_controller_after_entry = False

            leader_snapshot = dict(LEADER_STATE)
            decision_context = (CONTROL_AUTHORITY, current_leader_stream_target(),
                                FORMATION_CONFIG_VERSION, leader_snapshot, own_snapshot)

            if state_gate_status is not None:
                logger.info("Follower state lock acquired; beginning bounded formation capture.")
                state_gate_status = None

            if applied_config_version != FORMATION_CONFIG_VERSION:
                applied_config_version = FORMATION_CONFIG_VERSION
                controller.require_new_capture()
                logger.info(
                    "Follower smoothly acquiring updated formation (version=%s).",
                    applied_config_version,
                )

            predicted_state = project_leader_motion(
                leader_snapshot, now_s=current_time,
                max_prediction_s=float(Params.SMART_SWARM_STREAM_PREDICT_GRACE_SEC))
            leader_n = predicted_state[0]
            leader_e = predicted_state[1]
            leader_d = predicted_state[2]
            leader_vel_n = predicted_state[3]
            leader_vel_e = predicted_state[4]
            leader_vel_d = predicted_state[5]
            leader_yaw = project_leader_heading(
                leader_snapshot, now_s=current_time,
                max_prediction_s=float(Params.SMART_SWARM_STREAM_PREDICT_GRACE_SEC))
            leader_yaw_rate_deg_s = leader_snapshot.get('yaw_rate_deg_s', 0.0)

            if FRAME == "body":
                offset_x_ned, offset_y_ned = transform_body_to_nea(OFFSETS['x'], OFFSETS['y'], leader_yaw)
                yaw_rate_rad_s = np.deg2rad(leader_yaw_rate_deg_s)
                offset_velocity_n = -offset_y_ned * yaw_rate_rad_s
                offset_velocity_e = offset_x_ned * yaw_rate_rad_s
            else:
                offset_x_ned, offset_y_ned = OFFSETS['x'], OFFSETS['y']
                offset_velocity_n = 0.0
                offset_velocity_e = 0.0

            desired_n = leader_n + offset_x_ned
            desired_e = leader_e + offset_y_ned
            desired_d = leader_d - OFFSETS['z']

            target_velocity = np.array([
                leader_vel_n + offset_velocity_n,
                leader_vel_e + offset_velocity_e,
                leader_vel_d,
            ])

            own_position = np.array([
                own_snapshot['pos_n'],
                own_snapshot['pos_e'],
                own_snapshot['pos_d'],
            ])
            own_velocity = np.array([
                own_snapshot['vel_n'],
                own_snapshot['vel_e'],
                own_snapshot['vel_d'],
            ])
            desired_position = np.array([desired_n, desired_e, desired_d])

            decision = controller.compute(
                desired_position_ned=desired_position,
                own_position_ned=own_position,
                leader_velocity_ned=target_velocity,
                own_velocity_ned=own_velocity,
                target_yaw_deg=leader_yaw,
                confidence=_leader_motion_confidence(leader_age),
                dt_s=dt,
                now_s=current_time,
            )
            send_started = time.monotonic()
            if RECOVERY_ENTRY_DEADLINE is not None and not _recovery_entry_current(send_started):
                recovered = await handle_leader_unavailability(drone, logger, 'leader changed during rejoin')
                if not recovered:
                    return
                offboard_active = False
                continue
            if not await send_decision(decision, context=decision_context):
                await wait_tick()
                continue
            send_duration = time.monotonic() - send_started
            RECOVERY_ENTRY_DEADLINE = None
            RUNTIME_PHASE = ("tracking_degraded" if decision.confidence < 1.0 else decision.status) if decision.tracking_allowed else "holding"
            RUNTIME_DETAIL = ("Leader data delayed; slowing smoothly"
                              if RUNTIME_PHASE == "tracking_degraded" else decision.detail)
            if decision.status != motion_status:
                log = (
                    logger.warning
                    if decision.status in {'unsafe_geometry', 'invalid'}
                    else logger.info
                )
                log("Follower motion state: %s — %s", decision.status, decision.detail)
                motion_status = decision.status
            logger.debug(
                "Velocity command sent: vel=%s yaw=%.2f leader_age=%.3fs confidence=%.2f requested=%s own_pos=%s own_vel=%s target_pos=%s error_xy=%.3f error_z=%.3f own_age=%.3fs heading_age=%.3fs receipt_age=%.3fs loop_dt=%.3fs send_duration=%.3fs limits=%s transport=%s seq=%s source_boot_ms=%s",
                decision.velocity_ned,
                decision.yaw_deg,
                leader_age,
                decision.confidence,
                decision.requested_velocity_ned,
                own_position,
                own_velocity,
                desired_position,
                decision.horizontal_error_m,
                decision.vertical_error_m,
                own_validity.age_sec,
                max(0.0, current_time - leader_snapshot.get('attitude_update_time', current_time)),
                max(0.0, current_time - leader_snapshot.get('received_monotonic', current_time)),
                dt,
                send_duration,
                ','.join(decision.limiting_factors) or 'none',
                leader_snapshot.get('transport', 'unknown'),
                leader_snapshot.get('stream_seq', 0),
                leader_snapshot.get('source_time_boot_ms', 0),
            )
            await wait_tick()
    except asyncio.CancelledError:
        logger.info("Control loop cancelled.")
    except OffboardError as e:
        logger.error(f"Offboard error in control loop: {e}")
        RUNTIME_PHASE, RUNTIME_DETAIL = "failed", "Offboard command failed — review before restarting"
        await execute_failsafe(drone, reason="offboard error in control loop")
        return
    except (ValueError, VelocityCommandShapeError) as exc:
        logger.error("Smart Swarm motion policy rejected a command: %s", exc)
        RUNTIME_PHASE, RUNTIME_DETAIL = "failed", f"Motion controller error ({exc}) — review before restarting"
        await execute_failsafe(drone, reason="motion policy rejection")
        return
    except Exception:
        logger.exception("Unexpected error in control loop")
        RUNTIME_PHASE, RUNTIME_DETAIL = "failed", "Controller error — review before restarting"
        await execute_failsafe(drone, reason="unexpected control-loop error")
        return

# ----------------------------- #
#         Failsafe Function     #
# ----------------------------- #

async def execute_failsafe(
    drone: System,
    reason: str = "",
    *,
    operation_timeout_sec: Optional[float] = None,
) -> VehicleHandoffResult:
    """Release owned Offboard with one native Hold request, preserving pilot takeover."""
    logger = logging.getLogger(__name__)
    authority = CONTROL_AUTHORITY
    if authority is None:
        return VehicleHandoffResult(False, False)

    def preserved():
        mode = authority.mode if authority.has_fresh_mode() and not authority.handoff_unconfirmed else None
        return VehicleHandoffResult(False, False, observed_mode=mode, control_preserved=(
            not authority.handoff_unconfirmed and mode is not None and mode != "OFFBOARD"))

    # Recovery already handed control to a freshly observed native Hold.
    # Teardown must not wait for another heartbeat or request the mode again.
    if (authority.takeover_reason or authority.never_requested_follower_control()
            or (authority.internal_hold and authority.has_fresh_mode() and authority.mode == "HOLD")):
        return preserved()
    if authority.releasing:
        return VehicleHandoffResult(False, False)
    authority.releasing = True
    # The SDK repeats its last velocity independently of Python. Replace an
    # owned setpoint before waiting for telemetry, without requesting a mode.
    if authority.follower_owned and authority.mode == "OFFBOARD" and not authority.internal_hold:
        async def replace_repeating_setpoint():
            async with authority.setpoint_lock:
                if not authority.takeover_reason:
                    await drone.offboard.set_velocity_body(VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0))

        try:
            await asyncio.wait_for(replace_repeating_setpoint(),
                                   timeout=min(0.25, operation_timeout_sec or 0.25))
        except asyncio.CancelledError:
            authority.relinquish_unconfirmed("PX4 neutral setpoint was interrupted")
            raise
        except Exception:
            authority.relinquish_unconfirmed("PX4 neutral setpoint was not confirmed")
            return preserved()
    # A still-recent heartbeat may predate a pilot's Return/Land. The existing
    # watcher must observe native mode again, after this handoff decision.
    timeout = min(MODE_OBSERVATION_TIMEOUT_SEC, operation_timeout_sec or MODE_OBSERVATION_TIMEOUT_SEC)
    try:
        confirmed = await authority.next_mode(timeout)
    except asyncio.CancelledError:
        authority.relinquish_unconfirmed("PX4 authority check was interrupted")
        raise
    if not confirmed or not authority.owns_fresh_offboard():
        authority.releasing = False
        return preserved()

    authority.expect("HOLD")
    try:
        LEDController.get_instance().set_color(255, 0, 0)
    except Exception:
        logger.warning("Could not set the failsafe indicator", exc_info=True)
    try:
        # MAVSDK Offboard.stop clears the repeating setpoint and requests Hold.
        # A second Action.hold could undo a pilot input that followed that RPC.
        operation = drone.offboard.stop()
        if operation_timeout_sec is not None:
            operation = asyncio.wait_for(operation, timeout=max(0.01, operation_timeout_sec))
        await _observe_mode_request("offboard_stop", reason, operation)
    except asyncio.CancelledError:
        authority.relinquish_unconfirmed("PX4 Offboard release was interrupted")
        raise
    except Exception as exc:
        authority.relinquish_unconfirmed("PX4 Offboard release was not confirmed")
        logger.warning("Offboard release unconfirmed (%s): %s", reason, type(exc).__name__)
        return preserved()
    mode = authority.mode if authority.has_fresh_mode() else None
    authority.releasing = False
    logger.info("PX4 accepted Offboard release to Hold (%s).", reason)
    return VehicleHandoffResult(True, True, observed_mode=mode,
                                control_preserved=bool(authority.takeover_reason and not authority.handoff_unconfirmed))


# ----------------------------- #
#       Drone Initialization    #
# ----------------------------- #

async def require_authoritative_airborne_state(drone: System):
    """Repeat Smart Swarm's airborne gate from fresh MAVSDK streams."""
    try:
        admission_state = await observe_authoritative_vehicle_state(drone)
    except Exception as exc:
        raise RuntimeError(
            "Smart Swarm was blocked because fresh armed and landed-state "
            "telemetry could not be sampled immediately before runtime start."
        ) from exc
    if admission_state.airborne:
        return admission_state

    evidence = admission_state.as_dict()
    raise RuntimeError(
        "Smart Swarm requires fresh authoritative telemetry showing an armed IN_AIR "
        "vehicle; "
        f"observed armed={evidence.get('armed')}, "
        f"landed_state={evidence.get('landed_state')}, "
        f"relative_altitude_m={evidence.get('relative_altitude_m')}."
    )


async def initialize_drone(start_offboard: bool = False):
    """
    Connect to the aircraft and confirm current airborne state.

    Returns:
        drone (System): MAVSDK drone system instance.
    """
    logger = logging.getLogger(__name__)
    try:
        # Initialize LEDController
        led_controller = LEDController.get_instance()
        led_controller.set_color(0, 0, 255)  # Blue to indicate initialization


        # MAVSDK server is assumed to be running on localhost
        mavsdk_server_address = "127.0.0.1"

        # Create the drone system
        drone = System(mavsdk_server_address=mavsdk_server_address, port=Params.DEFAULT_GRPC_PORT)
        timeout = Params.LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC
        deadline = monotonic_deadline(timeout)
        await asyncio.wait_for(drone.connect(system_address=udp_listen_url(Params.mavsdk_port)), timeout)
        async with managed_async_stream(drone.core.connection_state) as stream:
            while True:
                state = await next_stream_sample(stream, deadline=deadline, description="PX4 connection")
                if state.is_connected:
                    break
        logger.info("Connected to PX4 via MAVSDK on gRPC port %s.", Params.DEFAULT_GRPC_PORT)

        await require_authoritative_airborne_state(drone)

        if start_offboard:
            logger.info("Starting offboard mode during initialization.")
            await drone.offboard.set_velocity_body(VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0))
            await _observe_mode_request("offboard_start", "initialization", drone.offboard.start())
        led_controller.set_color(0, 255, 0)  # Green to indicate ready

        return drone
    except Exception:
        logger.exception("Error during drone initialization")
        raise

# ----------------------------- #
#         Main Runner           #
# ----------------------------- #

def navigation_origin(latitude, longitude, altitude):
    coords = (latitude, longitude, altitude)
    if (any(type(value) not in (int, float) or not math.isfinite(value) for value in coords)
            or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
        raise ValueError("Invalid local navigation origin")
    return dict(latitude=latitude, longitude=longitude, altitude=altitude)


async def run_smart_swarm(lifecycle: SmartSwarmRuntimeLifecycle):
    """
    Main function to run the smart swarm mode with dynamic configuration updates.
    """
    logger = logging.getLogger(__name__)
    global HW_ID, DRONE_CONFIG, SWARM_CONFIG, IS_LEADER, OFFSETS, FRAME, LEADER_HW_ID, LEADER_IP
    global REFERENCE_POS, RUNTIME_PHASE, RUNTIME_DETAIL
    global CONTROL_AUTHORITY

    # --------------------------- #
    #      Initialization         #
    # --------------------------- #

    # Read hardware ID from the canonical runtime identity model
    HW_ID = NATIVE_CONTEXT.hw_id if NATIVE_CONTEXT is not None else ConfigLoader.get_hw_id()
    from src.settings.env_registry import load_env_registry
    from src.project_data.contracts import content_digest
    policy = {entry.name: getattr(Params, entry.params_attribute, None)
              for entry in load_env_registry().entries.values()
              if entry.domain == 'smart_swarm' and entry.params_attribute}
    _record_link_event("session_start", effective_policy=policy,
                       effective_policy_digest=content_digest(policy, ()))
    if HW_ID is None:
        logger.error("Hardware ID not found.")
        sys.exit(1)

    # Read configuration JSON files
    config_filename = Params.config_file_name
    swarm_filename = Params.swarm_file_name
    read_config(config_filename)
    if RUNTIME_SESSION and RUNTIME_SESSION.snapshot:
        # Command-carried, hash-verified snapshot is the startup authority. A
        # temporary GCS outage never silently substitutes a stale disk file.
        replace_swarm_config([m.model_dump() for m in RUNTIME_SESSION.snapshot.assignments], "confirmed command")
    else:
        read_swarm(swarm_filename)
        await refresh_swarm_config_from_gcs(logger, source_label="startup")

    # Get own drone configuration
    hw_id_str = str(HW_ID)
    drone_config = DRONE_CONFIG.get(hw_id_str)
    if drone_config is None:
        logger.error(f"Configuration for HW_ID {HW_ID} not found.")
        sys.exit(1)

    # Get swarm configuration for own drone
    swarm_config = SWARM_CONFIG.get(hw_id_str)
    if swarm_config is None:
        logger.error(f"Swarm configuration for HW_ID {HW_ID} not found.")
        sys.exit(1)

    # Determine drone role and set formation parameters
    IS_LEADER = swarm_config['follow'] == 0
    OFFSETS['x'] = swarm_config['offset_x']
    OFFSETS['y'] = swarm_config['offset_y']
    OFFSETS['z'] = swarm_config['offset_z']
    FRAME = swarm_config['frame']
    logger.info(f"Drone HW_ID {HW_ID} - Initial Role: {'Leader' if IS_LEADER else 'Follower'}, Offsets: {OFFSETS}, Frame: {FRAME}")
    publish_runtime_assignment(swarm_config, active=False)

    # Followers consume the leader's authoritative PX4 estimate.
    if not IS_LEADER:
        LEADER_HW_ID = normalize_hw_id(swarm_config['follow'])
        leader_config = get_drone_config_for_hw_id(LEADER_HW_ID)
        if leader_config is None:
            logger.error(f"Leader configuration for HW_ID {LEADER_HW_ID} not found.")
            sys.exit(1)
        LEADER_IP = leader_config['ip']
    else:
        logger.info("Operating in Leader mode.")

    # --------------------------- #
    #     Start MAVSDK Server     #
    # --------------------------- #

    mavsdk_server = start_mavsdk_server(Params.mavsdk_port)
    if mavsdk_server is None:
        logger.error("Failed to start MAVSDK server.")
        sys.exit(1)
    lifecycle.mavsdk_server = mavsdk_server

    await asyncio.sleep(2)  # Allow server to initialize

    # --------------------------- #
    #      Drone Initialization   #
    # --------------------------- #

    try:
        drone = await initialize_drone(start_offboard=False)
        lifecycle.drone = drone
        global DRONE_INSTANCE
        DRONE_INSTANCE = drone
        CONTROL_AUTHORITY = ControlAuthority(
            publish_owned_mode=publish_owned_follower_mode,
            stop_setpoint_sender=lambda: stop_mavsdk_server(mavsdk_server, timeout_sec=0.1))
        lifecycle.authority_task = asyncio.create_task(watch_control_authority(drone))
    except Exception:
        logger.error("Failed to initialize drone.")
        sys.exit(1)

    # Global leader measurements use this aircraft's estimator datum.
    try:
        origin = await asyncio.wait_for(
            drone.telemetry.get_gps_global_origin(), Params.LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC,
        )
        REFERENCE_POS = navigation_origin(origin.latitude_deg, origin.longitude_deg, origin.altitude_m)
    except Exception as exc:
        logger.warning("Telemetry GPS origin unavailable: %s", exc)
        try:
            local_origin = await asyncio.wait_for(asyncio.to_thread(
                fetch_home_position, '127.0.0.1', Params.drone_api_port, Params.get_drone_gps_origin_URI,
            ), Params.LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC)
            REFERENCE_POS = navigation_origin(local_origin['latitude'], local_origin['longitude'], local_origin['altitude'])
        except (KeyError, TypeError, ValueError, TimeoutError):
            logger.error("Valid local GPS origin unavailable from telemetry and the companion API.")
            sys.exit(1)

    logger.info("Using local navigation origin: %s", REFERENCE_POS)

    # --------------------------- #
    #      Start Async Tasks      #
    # --------------------------- #

    # For followers, start the corresponding tasks and store them in FOLLOWER_TASKS
    if RUNTIME_SESSION:
        await RUNTIME_SESSION.wait_for_cluster(
            HW_ID, swarm_config['follow'], topology_revision(list(SWARM_CONFIG.values())),
            authority=CONTROL_AUTHORITY,
        )
    if CONTROL_AUTHORITY is not None and CONTROL_AUTHORITY.takeover_reason:
        raise RuntimeError(f"Smart Swarm start cancelled: {CONTROL_AUTHORITY.takeover_reason}")
    if not IS_LEADER:
        if not await ensure_follower_runtime(drone, logger, "startup"):
            logger.error("Failed to start follower runtime.")
            sys.exit(1)
    else:
        logger.info("No follower tasks started as drone is in Leader mode.")
        RUNTIME_PHASE = "active"

    # Launch the periodic swarm configuration update task (applies to both roles)
    swarm_update_task = asyncio.create_task(update_swarm_config_periodically(drone))
    lifecycle.swarm_update_task = swarm_update_task
    logger.info(f"[Main] Scheduled swarm_update_task: {swarm_update_task!r}")

    # --------------------------- #
    #         Main Loop         #
    # --------------------------- #

    while True:
        if RUNTIME_PHASE == 'review_required':
            break
        if CONTROL_AUTHORITY is not None and CONTROL_AUTHORITY.takeover_reason:
            RUNTIME_PHASE = "failed" if CONTROL_AUTHORITY.handoff_unconfirmed else "takeover"
            RUNTIME_DETAIL = CONTROL_AUTHORITY.takeover_reason
            break
        for task_name, task in list(FOLLOWER_TASKS.items()):
            if task.done() and not IS_LEADER and not LEADER_FAILOVER_IN_PROGRESS:
                raise RuntimeError(RUNTIME_DETAIL if RUNTIME_PHASE == 'failed'
                                   else f"Follower task ended unexpectedly: {task_name}")
        await asyncio.to_thread(publish_runtime_assignment)
        if RUNTIME_SESSION:
            RUNTIME_SESSION.phase = "active" if IS_LEADER else RUNTIME_PHASE
            RUNTIME_SESSION.detail = RUNTIME_DETAIL
            follow = 0 if IS_LEADER else LEADER_HW_ID
            assignments = list(SWARM_CONFIG.values())
            applied_revision = effective_revision(
                assignments, HW_ID, is_leader=IS_LEADER, follow=follow,
                offsets=OFFSETS, frame=FRAME,
                controller_running=not _follower_task_missing('control_task'),
                takeover=bool(LEADER_FAILOVER_IN_PROGRESS or (CONTROL_AUTHORITY and CONTROL_AUTHORITY.takeover_reason)),
            )
            await RUNTIME_SESSION.report(HW_ID, follow, topology_revision(assignments), applied_revision=applied_revision)
        await asyncio.sleep(1)


async def watch_control_authority(drone):
    """Independent of follower tasks so elections cannot remove the watcher."""
    async def consume(factory, update):
        while True:
            try:
                async for value in factory():
                    update(value)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger(__name__).debug("PX4 authority stream unavailable", exc_info=True)
            await asyncio.sleep(0.25)
    def observe_mode(value):
        expired = not CONTROL_AUTHORITY.has_fresh_mode()
        previous_mode = CONTROL_AUTHORITY.mode
        CONTROL_AUTHORITY.update_mode(value, leader=IS_LEADER)
        if expired or CONTROL_AUTHORITY.mode != previous_mode:
            _record_link_event("mode_observed", mode=CONTROL_AUTHORITY.mode, armed=CONTROL_AUTHORITY.armed)

    tasks = [asyncio.create_task(CONTROL_AUTHORITY.watch_owned_mode()),
             asyncio.create_task(consume(drone.telemetry.flight_mode, observe_mode)),
             asyncio.create_task(consume(drone.telemetry.armed, CONTROL_AUTHORITY.update_armed)),
             asyncio.create_task(consume(drone.telemetry.landed_state, CONTROL_AUTHORITY.update_landed))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


# ----------------------------- #
#             Main              #
# ----------------------------- #


async def run_smart_swarm_process(logger) -> bool:
    """Run Smart Swarm and return whether its final vehicle handoff completed."""
    global RUNTIME_SESSION, CONTROL_AUTHORITY, RUNTIME_PHASE, RUNTIME_DETAIL
    global LINK_EVIDENCE
    RUNTIME_SESSION = SwarmSessionRuntime(Params, logger)
    try:
        LINK_EVIDENCE = LinkEvidence(RUNTIME_SESSION.command_id)
    except RuntimeError:
        logger.warning("Smart Swarm link diagnostics worker unavailable", exc_info=True)
        LINK_EVIDENCE = None
    CONTROL_AUTHORITY = None
    RUNTIME_PHASE = "ready"
    lifecycle = SmartSwarmRuntimeLifecycle(
        logger,
        cancel_follower_tasks=cancel_follower_tasks,
        vehicle_handoff=execute_failsafe,
        stop_mavsdk_server=stop_mavsdk_server,
        # Release control inside the existing recovery deadline even when a
        # normal stop allows longer helper/network/interpreter teardown.
        manager_grace_sec=min(Params.MISSION_PROCESS_STOP_GRACE_SEC,
                              Params.RECOVERY_PROCESS_STOP_GRACE_SEC),
        report_control_release=lambda **facts: emit_control_release(
            hw_id=str(HW_ID), **facts),
    )
    loop = asyncio.get_running_loop()
    process_task = asyncio.current_task()
    signal_state, installed_signals = install_shutdown_signal_handlers(
        loop,
        process_task,
        logger,
    )

    shutdown_completed = False
    try:
        try:
            await run_smart_swarm(lifecycle)
        except asyncio.CancelledError:
            if signal_state.received_signal is None:
                raise
            logger.warning(
                "Smart Swarm runtime accepted %s and is handing control back to PX4.",
                signal_state.received_signal,
            )
        except Exception as exc:
            RUNTIME_PHASE, RUNTIME_DETAIL = "failed", str(exc)[:500]
            raise
    finally:
        reason = signal_state.received_signal or "runtime exit"
        # A planned Return Hold or formation Land requests cooperative release with
        # SIGINT. Give the authority watcher time for a post-decision mode.
        # SIGTERM from direct recovery retains the short release deadline.
        if reason == "SIGINT" and CONTROL_RELEASE_FD_ENV in os.environ:
            lifecycle.shutdown_budget_sec = resolve_shutdown_budget_sec(Params.MISSION_PROCESS_STOP_GRACE_SEC)
        shutdown_completed = await lifecycle.shutdown(reason)
        if CONTROL_AUTHORITY is not None and CONTROL_AUTHORITY.takeover_reason:
            RUNTIME_PHASE = "failed" if CONTROL_AUTHORITY.handoff_unconfirmed else "takeover"
        elif RUNTIME_PHASE not in {"failed", 'review_required'}:
            RUNTIME_PHASE = "stopped"
        if LINK_EVIDENCE is not None:
            _record_link_event("session_end", reason=reason, outcome=RUNTIME_PHASE)
            LINK_EVIDENCE.close()
            LINK_EVIDENCE = None
        RUNTIME_SESSION.close_reentry_context()
        clear_runtime_swarm_assignment(session_id=RUNTIME_SESSION.command_id, phase=RUNTIME_PHASE,
                                       detail=RUNTIME_DETAIL)
        RUNTIME_SESSION.phase = RUNTIME_PHASE
        RUNTIME_SESSION.detail = (CONTROL_AUTHORITY.takeover_reason if CONTROL_AUTHORITY else None) or (RUNTIME_DETAIL if RUNTIME_PHASE in {"failed", 'review_required'} else reason)
        if HW_ID is not None and SWARM_CONFIG:
            await RUNTIME_SESSION.report(HW_ID, 0 if IS_LEADER else (LEADER_HW_ID or 0),
                                         topology_revision(list(SWARM_CONFIG.values())))
        authority_task = getattr(lifecycle, "authority_task", None)
        if authority_task is not None:
            authority_task.cancel()
            await asyncio.gather(authority_task, return_exceptions=True)
        for handled_signal in installed_signals:
            loop.remove_signal_handler(handled_signal)
        CONTROL_AUTHORITY = None
    return shutdown_completed


def main():
    """
    Main function to run the smart swarm mode.
    """
    # Parse command-line arguments
    parser = argparse.ArgumentParser(description='Smart Swarm Mode')
    add_log_arguments(parser)
    args = parser.parse_args()

    # Initialize unified logging
    apply_log_args(args)
    register_component("smart_swarm", "drone", "Smart swarm following mode")
    register_component("smart_swarm.link", "drone", "Smart Swarm link and mode observations")
    init_drone_logging()
    _logger = get_logger("smart_swarm")

    try:
        shutdown_completed = asyncio.run(run_smart_swarm_process(_logger))
        if not shutdown_completed:
            _logger.critical(
                "Smart Swarm exited without a confirmed PX4 safety handoff."
            )
            sys.exit(2)
    except Exception:
        _logger.exception("Unhandled exception in main")
        sys.exit(1)

if __name__ == "__main__":
    main()
