import asyncio
import contextlib
import logging
import math
import time
import uuid
from collections import deque

from mavsdk_grpc.action import ActionError
from mavsdk_grpc import telemetry

from src.async_stream_utils import managed_async_stream, monotonic_deadline, next_stream_sample
from src.action_result_protocol import emit_terminal_result, make_terminal_result
from src.action_safety import (
    ACTION_STATE_OBSERVATION_TIMEOUT_SEC,
    SAFETY_EVIDENCE_VALIDITY_MS,
    SafetyFieldEvidence,
    SafetyStreamSpec,
    observe_safety_snapshot,
    takeoff_admission,
    observe_authoritative_vehicle_state,
)
from src.command_execution_contract import mission_requires_ground_start
from src.params import Params



def _positive_finite_float(value, default: float) -> float:
    """Return value when it is a finite float > 0; otherwise return default."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    if math.isfinite(parsed) and parsed > 0.0:
        return parsed
    return float(default)


def _non_negative_finite_float(value, default: float) -> float:
    """Return value when it is a finite float >= 0; otherwise return default."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return float(default)
    if math.isfinite(parsed) and parsed >= 0.0:
        return parsed
    return float(default)


_DEFAULT_LAUNCH_BATTERY_MIN_REMAINING_PERCENT = 30.0
_STATUS_TEXT_MAX_ITEMS = 8
_STATUS_TEXT_MAX_CHARS = 240
_STATUS_TEXT_PRE_DENIAL_MS = 2_000


class LaunchPreflightError(RuntimeError):
    """Typed mission-startup failure with bounded, time-correlated evidence."""

    def __init__(self, *, observation: dict | None, evidence: list[dict] | None = None):
        self.code = "ARM_COMMAND_DENIED"
        self.phase = "arming"
        self.source = "px4"
        self.observation = dict(observation or {})
        self.evidence = [dict(item) for item in (evidence or [])]

        message = "PX4 denied the arm command during mission startup."
        if self.evidence:
            evidence_summary = " | ".join(
                f"{item['severity']}: {item['text']}" for item in self.evidence[-3:]
            )
            message += f" Correlated PX4 status text: {evidence_summary}."
        else:
            message += " No correlated PX4 status text was captured."
        message += " The specific failing PX4 health item is unknown."
        super().__init__(message)


class GroundStartRejected(RuntimeError):
    """The ground-start observation does not admit this operation."""

    phase = "precondition"
    source = "mds_observation"

    def __init__(self, *, observation=None):
        self.observation = observation.as_dict() if observation is not None else None
        self.retryable = observation is None or not observation.complete
        if self.retryable:
            self.code = "TAKEOFF_START_STATE_UNAVAILABLE"
            message = "Fresh armed and landed aircraft state is unavailable."
        else:
            self.code = "TAKEOFF_REQUIRES_SAFE_GROUND_STATE"
            message = "Ground start requires a disarmed aircraft on the ground."
        super().__init__(message)


async def require_native_ground_start(drone, *, timeout=ACTION_STATE_OBSERVATION_TIMEOUT_SEC):
    try:
        snapshot = await observe_authoritative_vehicle_state(drone, timeout=timeout)
    except Exception as error:
        raise GroundStartRejected() from error
    admission = takeoff_admission(snapshot)
    if not snapshot.complete or not admission["ready"]:
        raise GroundStartRejected(observation=snapshot)
    return admission


class ArmOutcomeUnknown(TimeoutError):
    """The arm request may have reached PX4. Never replay it automatically."""

    code = "ARM_ACK_UNAVAILABLE"
    phase = "arming"
    source = "mds_observation"

    def __init__(self):
        super().__init__("Arm acknowledgement unavailable. Check the aircraft's armed state.")


async def disarm_after_unknown_arm(drone, logger: logging.Logger) -> None:
    """Reconcile an uncertain arm request before attempting ground recovery."""
    snapshot = await observe_authoritative_vehicle_state(drone)
    if snapshot.complete and snapshot.on_ground and snapshot.armed is True:
        await drone.action.disarm()
    elif not snapshot.safe_ground_disarmed:
        logger.warning("Arm outcome unresolved. Fresh ground recovery evidence is unavailable.")


def report_mission_startup_failure(error: Exception) -> None:
    """Forward typed launch failures through the existing child-result protocol."""
    if isinstance(error, (LaunchPreflightError, ArmOutcomeUnknown, GroundStartRejected, MissionNavigationUnavailable)):
        emit_terminal_result(make_terminal_result(
            success=False, code=error.code, phase=error.phase,
            operator_message=str(error), retryable=getattr(error, "retryable", False),
            evidence={"source": error.source, "diagnostics": getattr(error, "evidence", [])},
        ))


def _wall_clock_ms() -> int:
    return time.time_ns() // 1_000_000


def _finite_float(value) -> float | None:
    try:
        converted = float(value)
    except (TypeError, ValueError):
        return None
    return converted if math.isfinite(converted) else None


def _launch_battery_minimum_percent(logger: logging.Logger) -> float:
    configured = _finite_float(
        getattr(
            Params,
            "LAUNCH_BATTERY_MIN_REMAINING_PERCENT",
            _DEFAULT_LAUNCH_BATTERY_MIN_REMAINING_PERCENT,
        )
    )
    if configured is None or not 0.0 <= configured <= 100.0:
        logger.warning(
            "Invalid launch battery reserve threshold %r; using %.1f%%.",
            configured,
            _DEFAULT_LAUNCH_BATTERY_MIN_REMAINING_PERCENT,
        )
        return _DEFAULT_LAUNCH_BATTERY_MIN_REMAINING_PERCENT
    return configured


def _normalize_remaining_percent(value) -> float | None:
    """Validate MAVSDK Telemetry.Battery percentage points at the SDK boundary.

    MAVSDK reports ``remaining_percent`` in the 0..100 range.
    This boundary is intentionally strict: values outside that range are
    malformed and fraction-looking values are not guessed or rescaled. Internal
    policy and operator evidence use the same 0..100 percentage-point unit.
    """
    remaining_percent = _finite_float(value)
    if remaining_percent is None or not 0.0 <= remaining_percent <= 100.0:
        return None
    return remaining_percent


def _battery_from_evidence(
    evidence: SafetyFieldEvidence | None,
    *,
    minimum_percent: float,
) -> dict:
    """Normalize one typed safety field at the MAVSDK battery boundary."""

    sample = evidence.value if evidence is not None else None
    sample_received = sample is not None
    remaining_percent = _normalize_remaining_percent(
        getattr(sample, "remaining_percent", None) if sample_received else None
    )
    voltage_v = _finite_float(
        getattr(sample, "voltage_v", None) if sample_received else None
    )
    if voltage_v is not None and voltage_v <= 0.0:
        voltage_v = None
    fresh = bool(evidence is not None and evidence.usable)
    reserve_ok = bool(
        remaining_percent is not None and remaining_percent >= minimum_percent
    )

    blockers: list[str] = []
    if not sample_received:
        blockers.append("battery telemetry unavailable")
    elif remaining_percent is None:
        blockers.append("battery remaining estimate unavailable")
    elif not fresh:
        blockers.append("battery telemetry stale or connection continuity unknown")
    elif not reserve_ok:
        blockers.append(
            f"battery reserve {remaining_percent:.1f}% below minimum {minimum_percent:.1f}%"
        )

    received_at_ms = int(evidence.received_at_ms or 0) if evidence is not None else 0
    return {
        "source": "mavsdk.telemetry.battery",
        "sample_received": sample_received,
        "observed_at_ms": received_at_ms,
        "valid_until_ms": (
            received_at_ms + SAFETY_EVIDENCE_VALIDITY_MS if fresh else 0
        ),
        "age_ms": evidence.receipt_age_ms if evidence is not None else None,
        "source_age_ms": evidence.source_age_ms if evidence is not None else None,
        "source_freshness": (
            evidence.source_freshness.value if evidence is not None else "unknown"
        ),
        "fresh": fresh,
        "voltage_v": voltage_v,
        "remaining_percent": remaining_percent,
        "minimum_remaining_percent": minimum_percent,
        "reserve_ok": reserve_ok,
        "ready": bool(sample_received and remaining_percent is not None and fresh and reserve_ok),
        "blockers": blockers,
        "error": evidence.error if evidence is not None else "battery field unavailable",
        "evidence": evidence.as_dict(include_value=False) if evidence is not None else None,
    }


def _sanitize_status_text(value, *, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "\u2026"


def _status_text_evidence(status_text) -> dict | None:
    text = _sanitize_status_text(getattr(status_text, "text", ""), limit=_STATUS_TEXT_MAX_CHARS)
    if not text:
        return None

    raw_severity = getattr(status_text, "type", "UNKNOWN")
    severity = _sanitize_status_text(
        getattr(raw_severity, "name", raw_severity),
        limit=32,
    ).upper() or "UNKNOWN"
    return {
        "observed_at_ms": _wall_clock_ms(),
        "severity": severity,
        "text": text,
    }


async def _capture_status_text(drone, evidence_ring: deque, logger: logging.Logger) -> None:
    """Best-effort per-launch capture; evidence never participates in readiness."""
    try:
        async for status_text in drone.telemetry.status_text():
            evidence = _status_text_evidence(status_text)
            if evidence is not None:
                evidence_ring.append(evidence)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.debug("Mission startup status-text capture unavailable: %s", exc)


def _is_command_denied(exc: Exception) -> bool:
    result = getattr(getattr(exc, "_result", None), "result", None)
    result_name = getattr(result, "name", result)
    return "denied" in f"{result_name or ''} {exc}".lower()


async def load_global_execution_reference(drone, *, timeout: float) -> dict:
    """Read the origin or finite global-position fallback used by mission geometry."""
    deadline = monotonic_deadline(timeout)
    for source in ("gps_global_origin", "fallback_position"):
        try:
            if source == "gps_global_origin":
                sample = await asyncio.wait_for(drone.telemetry.get_gps_global_origin(), timeout / 2)
                altitude = sample.altitude_m
            else:
                async with managed_async_stream(drone.telemetry.position) as stream:
                    sample = await next_stream_sample(stream, deadline=deadline, description="mission global position")
                altitude = sample.absolute_altitude_m
            latitude, longitude, altitude = map(_finite_float, (sample.latitude_deg, sample.longitude_deg, altitude))
            if latitude is not None and longitude is not None and altitude is not None:
                if -90 <= latitude <= 90 and -180 <= longitude <= 180:
                    return {"latitude": latitude, "longitude": longitude, "altitude": altitude, "source": source}
        except (getattr(telemetry, "TelemetryError", ActionError), asyncio.TimeoutError, TimeoutError, StopAsyncIteration):
            continue
    raise MissionNavigationUnavailable("Global mission reference unavailable")


class MissionNavigationUnavailable(RuntimeError):
    code = "MISSION_NAVIGATION_UNAVAILABLE"
    phase = "precondition"
    source = "mds_observation"


_HEALTH_FIELDS = {
    "armable": "is_armable",
    "global_position_ok": "is_global_position_ok",
    "home_position_ok": "is_home_position_ok",
    "local_position_ok": "is_local_position_ok",
    "gyro_ok": "is_gyrometer_calibration_ok",
    "accel_ok": "is_accelerometer_calibration_ok",
    "mag_ok": "is_magnetometer_calibration_ok",
}


async def probe_offboard_armability(
    drone,
    *,
    require_global_position: bool,
    timeout: float | None = None,
    logger: logging.Logger | None = None,
    mission_type: int | None = None,
):
    """Return live operation admission alongside bounded diagnostic observations."""
    logger = logger or logging.getLogger(__name__)
    wait_timeout = _positive_finite_float(
        timeout or getattr(Params, "LIVE_ARMABILITY_PROBE_TIMEOUT_SEC", 6.0),
        6.0,
    )
    started = time.monotonic()
    deadline = started + wait_timeout
    requires_ground = mission_requires_ground_start(mission_type)

    # Sample optional streams first with their own small budget. They cannot
    # consume the acceptance lease or invalidate the separate admission sample.
    diagnostics = await observe_safety_snapshot(
        drone,
        field_specs={
            "health": SafetyStreamSpec("mavsdk.telemetry.health", lambda: drone.telemetry.health()),
            "battery": SafetyStreamSpec("mavsdk.telemetry.battery", lambda: drone.telemetry.battery()),
        },
        timeout=max(0.001, min(0.5, wait_timeout / 4)),
    )
    diagnostics_current = True
    required_fields = ("armed", "landed_state") if requires_ground else ()
    while True:
        snapshot = await observe_authoritative_vehicle_state(
            drone, required_fields=required_fields,
            timeout=max(0.001, min(ACTION_STATE_OBSERVATION_TIMEOUT_SEC, deadline - time.monotonic())),
        )
        remaining = deadline - time.monotonic()
        if snapshot.connection_live is not True or snapshot.connection_interrupted or snapshot.source_boot_reset:
            diagnostics_current = False
        if snapshot.complete or remaining <= 0:
            break
        await asyncio.sleep(min(0.1, remaining))

    if snapshot.observed_at_ms - diagnostics.observed_at_ms >= SAFETY_EVIDENCE_VALIDITY_MS:
        diagnostics_current = False
    health = diagnostics.fields.get("health")
    health_fresh = bool(diagnostics_current and diagnostics.connection_live is True and not diagnostics.connection_interrupted
                        and not diagnostics.source_boot_reset and diagnostics.observation_error is None
                        and health is not None and health.usable)
    health_flags = {
        key: getattr(health.value, name, None) if health_fresh else None
        for key, name in _HEALTH_FIELDS.items()
    }
    battery = _battery_from_evidence(
        diagnostics.fields.get("battery"), minimum_percent=_launch_battery_minimum_percent(logger),
    )
    if not diagnostics_current or diagnostics.connection_interrupted or diagnostics.source_boot_reset or diagnostics.observation_error:
        battery.update(fresh=False, ready=False, valid_until_ms=0,
                       blockers=["Battery observation unavailable after connection change"])
    findings = [
        {"source": "mds_observation", "code": "battery_observation", "detail": detail}
        for detail in battery["blockers"]
    ]
    if health_flags["armable"] is None:
        findings.append({"source": "mds_observation", "code": "health_unavailable",
                         "detail": "MAVSDK health observation unavailable"})
    elif health_flags["armable"] is False:
        findings.append({"source": "mds_observation", "code": "sdk_armability",
                         "detail": "MAVSDK armable indicator is false"})

    ground = takeoff_admission(snapshot) if requires_ground else None
    required_evidence = (snapshot.connection, *snapshot.fields.values())
    valid_until_ms = min(
        (field.received_at_ms + SAFETY_EVIDENCE_VALIDITY_MS for field in required_evidence
         if field.usable and field.received_at_ms is not None),
        default=0,
    ) if snapshot.complete else 0
    current = valid_until_ms > snapshot.observed_at_ms
    ready = current and (ground is None or ground["ready"])
    if ready:
        status, code, summary = "ready", "admitted", "Ready to request arming"
    elif current:
        status, code, summary = "blocked", "ground_state_required", "Requires disarmed and on ground"
    else:
        status, code, summary = "unavailable", "aircraft_state_unavailable", "Fresh aircraft state unavailable"

    decision = {"source": "mds_observation", "status": status, "code": code, "detail": summary}
    observation = {
        "schema_version": 1,
        "observation_id": f"safety-{snapshot.observed_at_ms}-{uuid.uuid4().hex}",
        "source": "mavsdk.connected_safety_snapshot",
        "observed_at_ms": snapshot.observed_at_ms,
        "valid_until_ms": valid_until_ms,
        "require_global_position": require_global_position,
        "ready": ready,
        "blockers": [] if ready else [summary],
        "checks": health_flags,
        "battery": battery,
        "mission_type": mission_type,
        "admission": ground,
        "launch_admission": decision,
        "findings": findings,
        "safety_snapshot": snapshot.as_dict(),
    }
    return {
        **{key: value is True for key, value in health_flags.items()},
        "timed_out": not snapshot.complete and remaining <= 0,
        "elapsed_sec": time.monotonic() - started,
        "require_global_position": require_global_position,
        "health_ready": health_flags["armable"] is True,
        "health_age_ms": health.receipt_age_ms if health is not None else None,
        "ready": ready,
        "summary": summary,
        "blockers": observation["blockers"],
        "battery": battery,
        "observation": observation,
    }


async def arm_with_px4(drone, *, logger: logging.Logger | None = None, ground_start=False, on_arm_attempt=None):
    """Ask PX4 to arm. Retry explicit denials within the existing launch budget."""
    logger = logger or logging.getLogger(__name__)
    try:
        max_attempts = max(1, int(getattr(Params, "OFFBOARD_ARM_MAX_ATTEMPTS", 3)))
    except (TypeError, ValueError, OverflowError):
        max_attempts = 3
    retry_delay = _non_negative_finite_float(
        getattr(Params, "OFFBOARD_ARM_RETRY_DELAY_SEC", 2.0),
        2.0,
    )
    arm_action_timeout = max(
        1.0,
        _positive_finite_float(
            getattr(Params, "OFFBOARD_ARM_ACTION_TIMEOUT_SEC", 15.0),
            15.0,
        ),
    )

    denial_diagnostic_sec = Params.OFFBOARD_ARM_DENIAL_DIAGNOSTIC_SEC
    status_text_ring = deque(maxlen=_STATUS_TEXT_MAX_ITEMS)
    status_text_task = asyncio.create_task(_capture_status_text(drone, status_text_ring, logger))
    try:
        for attempt in range(1, max_attempts + 1):
            if ground_start:
                await require_native_ground_start(drone)
            attempt_started_ms = _wall_clock_ms()
            try:
                logger.info("Requesting PX4 arm (attempt %d/%d).", attempt, max_attempts)
                if on_arm_attempt is not None:
                    on_arm_attempt()
                await asyncio.wait_for(drone.action.arm(), timeout=arm_action_timeout)
                return
            except asyncio.TimeoutError as exc:
                raise ArmOutcomeUnknown() from exc
            except ActionError as exc:
                if not _is_command_denied(exc):
                    if "timeout" in str(exc).lower():
                        raise ArmOutcomeUnknown() from exc
                    raise

                denied_at_ms = _wall_clock_ms()
                logger.warning("PX4 denied arm (attempt %d/%d): %s", attempt, max_attempts, exc)
                await asyncio.sleep(denial_diagnostic_sec)
                if attempt == max_attempts:
                    window_start_ms = attempt_started_ms - _STATUS_TEXT_PRE_DENIAL_MS
                    window_end_ms = denied_at_ms + int(denial_diagnostic_sec * 1_000) + 100
                    evidence = [item for item in status_text_ring
                                if window_start_ms <= item["observed_at_ms"] <= window_end_ms]
                    raise LaunchPreflightError(observation=None, evidence=evidence) from exc
                await asyncio.sleep(retry_delay)
    finally:
        status_text_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await status_text_task
