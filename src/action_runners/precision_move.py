"""Precision Move action runner using local-frame MAVSDK offboard control."""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from typing import Any

import requests

from src.action_runners.base import ActionExecutionContext, ActionInvocation
from src.async_stream_utils import (
    managed_async_stream,
    monotonic_deadline,
    next_stream_sample,
)
from src.command_contract import (
    PrecisionMoveFrame,
    PrecisionMoveHoldMode,
    PrecisionMoveRequest,
    PrecisionMoveYawMode,
)
from src.drone_api_routes import DRONE_LOCAL_POSITION_ROUTE, DRONE_NAVIGATION_HOME_ROUTE, DRONE_STATE_ROUTE
from src.params import Params
from src.swarm_return_guard import ReturnGuard, check_airborne, horizontal_offset, mode_name, require_control


LOCAL_API_TIMEOUT_SEC = 1.0


@dataclass(frozen=True)
class LocalMoveSnapshot:
    north_m: float
    east_m: float
    down_m: float
    yaw_deg: float
    is_armed: bool
    telemetry_available: bool
    flight_mode: str | None
    north_velocity_m_s: float = 0.0
    east_velocity_m_s: float = 0.0
    down_velocity_m_s: float = 0.0
    altitude_msl_m: float | None = None


@dataclass(frozen=True)
class PrecisionMoveTarget:
    north_m: float
    east_m: float
    down_m: float
    yaw_deg: float


def _normalize_heading_deg(value: float) -> float:
    return float(value) % 360.0


def _signed_heading_error_deg(target_deg: float, current_deg: float) -> float:
    return ((target_deg - current_deg + 180.0) % 360.0) - 180.0


def _body_to_ned_translation(forward_m: float, right_m: float, heading_deg: float) -> tuple[float, float]:
    heading_rad = math.radians(_normalize_heading_deg(heading_deg))
    north_m = (forward_m * math.cos(heading_rad)) - (right_m * math.sin(heading_rad))
    east_m = (forward_m * math.sin(heading_rad)) + (right_m * math.cos(heading_rad))
    return north_m, east_m


def normalize_heading_deg(value: float) -> float:
    return _normalize_heading_deg(value)


def shortest_heading_error_deg(current_deg: float, target_deg: float) -> float:
    return _signed_heading_error_deg(target_deg, current_deg)


def body_translation_to_ned(*, forward_m: float, right_m: float, up_m: float, yaw_deg: float) -> tuple[float, float, float]:
    north_m, east_m = _body_to_ned_translation(forward_m, right_m, yaw_deg)
    return north_m, east_m, up_m


def _local_get_json(route: str, timeout: float = LOCAL_API_TIMEOUT_SEC) -> dict[str, Any]:
    response = requests.get(f"http://127.0.0.1:{Params.drone_api_port}{route}", timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"Local API route {route} did not return an object payload")
    return payload


def _read_local_move_snapshot(timeout: float = LOCAL_API_TIMEOUT_SEC) -> LocalMoveSnapshot:
    drone_state = _local_get_json(DRONE_STATE_ROUTE, timeout=timeout)
    local_position = _local_get_json(DRONE_LOCAL_POSITION_ROUTE, timeout=timeout)

    time_boot_ms = int(local_position.get("time_boot_ms", 0) or 0)
    if time_boot_ms <= 0:
        raise ValueError("LOCAL_POSITION_NED is unavailable")

    return LocalMoveSnapshot(
        north_m=float(local_position["x"]),
        east_m=float(local_position["y"]),
        down_m=float(local_position["z"]),
        yaw_deg=_normalize_heading_deg(float(drone_state.get("yaw", 0.0))),
        is_armed=bool(drone_state.get("is_armed")),
        telemetry_available=bool(drone_state.get("telemetry_available", True)),
        flight_mode=str(drone_state.get("flight_mode")) if drone_state.get("flight_mode") is not None else None,
        north_velocity_m_s=float(local_position["vx"]),
        east_velocity_m_s=float(local_position["vy"]),
        down_velocity_m_s=float(local_position["vz"]),
    )


def _read_local_relative_altitude(timeout: float = LOCAL_API_TIMEOUT_SEC) -> float | None:
    try:
        drone_state = _local_get_json(DRONE_STATE_ROUTE, timeout=timeout)
        home_position = _local_get_json(DRONE_NAVIGATION_HOME_ROUTE, timeout=timeout)
        current_altitude = float(drone_state["position_alt"])
        home_altitude = float(home_position["altitude"])
    except (KeyError, TypeError, ValueError, requests.RequestException):
        return None

    return current_altitude - home_altitude


def _resolve_request(invocation: ActionInvocation) -> PrecisionMoveRequest:
    if not invocation.request_payload:
        raise ValueError("precision_move action requires --request-json or --request-file")
    return PrecisionMoveRequest.from_action_payload(invocation.request_payload)


def _resolve_target_translation(request: PrecisionMoveRequest, heading_deg: float) -> tuple[float, float, float]:
    translation = request.translation_m
    if request.frame == PrecisionMoveFrame.BODY:
        north_m, east_m = _body_to_ned_translation(
            float(translation.get("forward", 0.0)),
            float(translation.get("right", 0.0)),
            heading_deg,
        )
        up_m = float(translation.get("up", 0.0))
        return north_m, east_m, up_m

    return (
        float(translation.get("north", 0.0)),
        float(translation.get("east", 0.0)),
        float(translation.get("up", 0.0)),
    )


def _resolve_target_yaw_deg(request: PrecisionMoveRequest, current_yaw_deg: float) -> float:
    if request.yaw.mode == PrecisionMoveYawMode.HOLD_CURRENT:
        return _normalize_heading_deg(current_yaw_deg)
    if request.yaw.mode == PrecisionMoveYawMode.RELATIVE_DELTA:
        return _normalize_heading_deg(current_yaw_deg + float(request.yaw.degrees or 0.0))
    return _normalize_heading_deg(float(request.yaw.degrees or 0.0))


def _build_target(
    request: PrecisionMoveRequest,
    *,
    current_north_m: float,
    current_east_m: float,
    current_down_m: float,
    current_yaw_deg: float,
) -> PrecisionMoveTarget:
    translation_north_m, translation_east_m, translation_up_m = _resolve_target_translation(request, current_yaw_deg)
    target_yaw_deg = _resolve_target_yaw_deg(request, current_yaw_deg)
    return PrecisionMoveTarget(
        north_m=current_north_m + translation_north_m,
        east_m=current_east_m + translation_east_m,
        down_m=current_down_m - translation_up_m,
        yaw_deg=target_yaw_deg,
    )


def _build_velocity_vector(
    north_error_m: float,
    east_error_m: float,
    down_error_m: float,
    max_speed_m_s: float,
    own_velocity_ned: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> tuple[float, float, float]:
    # A damped outer position loop must account for existing motion before
    # the jerk shaper/aircraft can brake. Pure unit-gain distance feedback
    # begins braking too late at speed; a floor also defeats hover settling.
    raw = tuple(Params.PRECISION_MOVE_POSITION_GAIN * error -
                Params.PRECISION_MOVE_VELOCITY_DAMPING_GAIN * velocity
                for error, velocity in zip((north_error_m, east_error_m, down_error_m), own_velocity_ned))
    if not all(math.isfinite(v) for v in raw):
        raise ValueError("precision_move requires finite local position and velocity")
    magnitude = math.sqrt(sum(v*v for v in raw))
    if magnitude <= 1e-9:
        return 0.0, 0.0, 0.0
    scale = min(1.0, max_speed_m_s / magnitude)
    return tuple(v * scale for v in raw)


def _load_offboard_types():
    from mavsdk_grpc.offboard import OffboardError, PositionNedYaw, VelocityNedYaw

    return OffboardError, PositionNedYaw, VelocityNedYaw


async def _start_offboard_with_retry(
    drone: Any,
    *,
    north_m: float,
    east_m: float,
    down_m: float,
    yaw_deg: float,
    logger: Any,
) -> None:
    offboard_error_cls, position_cls, velocity_cls = _load_offboard_types()
    max_attempts = max(1, int(getattr(Params, "OFFBOARD_START_MAX_ATTEMPTS", 3)))
    retry_delay_sec = max(0.1, float(getattr(Params, "OFFBOARD_START_RETRY_DELAY_SEC", 1.0)))

    initial_position = position_cls(north_m, east_m, down_m, yaw_deg)
    initial_velocity = velocity_cls(0.0, 0.0, 0.0, yaw_deg)
    await drone.offboard.set_position_velocity_ned(initial_position, initial_velocity)

    for attempt in range(1, max_attempts + 1):
        try:
            await drone.offboard.start()
            return
        except offboard_error_cls as exc:
            logger.warning("Offboard start attempt %s/%s failed: %s", attempt, max_attempts, exc)
            if attempt >= max_attempts:
                raise
            await drone.offboard.set_position_velocity_ned(initial_position, initial_velocity)
            await asyncio.sleep(retry_delay_sec)


async def _wait_until_hold_mode(drone: Any, timeout_sec: float = 10.0) -> None:
    deadline = monotonic_deadline(timeout_sec)
    async with managed_async_stream(drone.telemetry.flight_mode) as stream:
        while True:
            mode = await next_stream_sample(
                stream,
                deadline=deadline,
                description="PX4 Hold mode after precision move completion",
            )
            mode_name = getattr(mode, "name", str(mode))
            if str(mode_name).upper() == "HOLD":
                return


async def _safe_stop_offboard(drone: Any, logger: Any) -> None:
    try:
        await drone.offboard.stop()
    except Exception as exc:
        logger.warning("Offboard stop after precision move did not succeed cleanly: %s", exc)


async def verify_return_step(step, *, releasing=False, drone=None):
    """Recheck the installed command after process startup and follower shutdown."""
    guard = ReturnGuard.model_validate(step["guard"])
    observed = None
    if releasing and guard.formation_phase == "land" and drone is not None:
        observed = await _observed_mode(drone)
    # Read the command owner after awaiting PX4. A newer command must not be
    # hidden by a snapshot captured before the telemetry read.
    state = await asyncio.to_thread(_local_get_json, DRONE_STATE_ROUTE)
    if observed is not None:
        current = mode_name(state)
        if (guard.expected_mode == "POSITION" and current == "POSITION"
                or guard.expected_mode != "POSITION" and current in {"HOLD", "OFFBOARD"}):
            state = {**state, "flight_mode": observed}
    modes = {guard.expected_mode, "HOLD"} if releasing and guard.expected_mode in {"HOLD", "OFFBOARD"} else None
    require_control(state, step["hw_id"], guard, command_id=step["command_id"], modes=modes)
    return state


def _launch_snapshot(state, step):
    ref = check_airborne(state, step["hw_id"], step["guard"]["flight_id"], Params)
    preserves_leader = (step["guard"].get("formation_phase") == "leader_home"
                        and str(state.get("follow_mode")) == "0")
    if (state.get("last_control_command_id") != step["command_id"]
            or (not preserves_leader and state.get("smart_swarm_active") is not False)):
        raise ValueError("Swarm Return command superseded")
    for field in ("local_position_timestamp_ms", "attitude_timestamp_ms"):
        if not 0 <= time.time()*1000 - (state.get(field) or 0) <= Params.SMART_SWARM_SOURCE_MAX_AGE_SEC*1000:
            raise ValueError("Swarm Return local position or heading stale")
    snapshot = LocalMoveSnapshot(
        *(float(state["local_position_" + key]) for key in ("north", "east", "down")),
        float(state["yaw"]), True, True, mode_name(state),
        *(float(state["velocity_" + key]) for key in ("north", "east", "down")),
        altitude_msl_m=state.get("position_alt"))
    if not all(math.isfinite(v) for v in (snapshot.north_m, snapshot.east_m, snapshot.down_m,
                                         snapshot.yaw_deg, snapshot.north_velocity_m_s,
                                         snapshot.east_velocity_m_s, snapshot.down_velocity_m_s)):
        raise ValueError("Swarm Return requires finite local motion")
    delta = horizontal_offset(ref["latitude"], ref["longitude"], state["position_lat"], state["position_long"])
    return snapshot, (delta[0]+step["guard"]["launch_north_m"], delta[1]+step["guard"]["launch_east_m"])


async def _observed_mode(drone):
    async with managed_async_stream(drone.telemetry.flight_mode) as stream:
        mode = await next_stream_sample(stream, deadline=monotonic_deadline(3),
                                        description="Swarm Return control authority")
    from src.px4_flight_modes import canonical_px4_mode_name
    return canonical_px4_mode_name(mode)


async def _release_launch_move(drone, step, velocity_cls, yaw):
    # A mode-changing Offboard.stop after pilot takeover would take control back.
    if await _observed_mode(drone) != "OFFBOARD":
        raise ValueError("Swarm Return left Offboard")
    state = await asyncio.to_thread(_local_get_json, DRONE_STATE_ROUTE)
    if (state.get("last_control_command_id") != step["command_id"] or mode_name(state) != "OFFBOARD"
            or state.get("system_status") != 4 or state.get("is_armed") is not True or state.get("landed_state") != 2
            or not 0 <= time.time()*1000 - (state.get("heartbeat_timestamp_ms") or 0)
                   <= Params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC*1000):
        raise ValueError("Swarm Return control changed before Hold")
    await drone.offboard.set_velocity_ned(velocity_cls(0., 0., 0., yaw))
    await drone.offboard.stop()
    await _wait_until_hold_mode(drone)


async def precision_move(context: ActionExecutionContext, invocation: ActionInvocation) -> None:
    """Execute a local relative move and then hand control to PX4 Hold."""
    # Keep NumPy off the startup path of recovery actions using the same guards.
    from smart_swarm_src.velocity_command_shaper import NedVelocityCommandShaper

    request = _resolve_request(invocation)
    logger = context.logger
    drone = context.drone
    if drone is None:
        raise ValueError("precision_move requires an active MAVSDK drone connection")

    step = (invocation.request_payload or {}).get("swarm_return_step")
    if request.frame == PrecisionMoveFrame.LAUNCH:
        if not step or step["hw_id"] != str(context.hw_id):
            raise ValueError("Missing aircraft-specific launch approach")
        start_snapshot, displacement = _launch_snapshot(await verify_return_step(step), step)
    else:
        if step:
            raise ValueError("Swarm Return cannot run a relative move")
        start_snapshot = await asyncio.to_thread(_read_local_move_snapshot)
    if not start_snapshot.telemetry_available:
        raise ValueError("precision_move requires fresh local telemetry")
    if not start_snapshot.is_armed:
        raise ValueError("precision_move requires the drone to be armed and airborne")

    relative_altitude_m = None if step else await asyncio.to_thread(_read_local_relative_altitude)
    if relative_altitude_m is not None and relative_altitude_m <= Params.PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M:
        raise ValueError(
            f"precision_move requires the drone to be airborne (relative altitude={relative_altitude_m:.2f}m)"
        )

    translation_north_m, translation_east_m, translation_up_m = (
        (*displacement, 0.) if step else _resolve_target_translation(request, start_snapshot.yaw_deg)
    )
    total_translation_m = math.sqrt(
        (translation_north_m ** 2) + (translation_east_m ** 2) + (translation_up_m ** 2)
    )
    max_translation_m = float(getattr(Params, "PRECISION_MOVE_MAX_TRANSLATION_M", 100.0))
    if total_translation_m > max_translation_m:
        raise ValueError(
            f"precision_move translation {total_translation_m:.2f}m exceeds configured max {max_translation_m:.2f}m"
        )

    target = PrecisionMoveTarget(
        start_snapshot.north_m + translation_north_m,
        start_snapshot.east_m + translation_east_m,
        start_snapshot.down_m - translation_up_m,
        _resolve_target_yaw_deg(request, start_snapshot.yaw_deg),
    )

    max_speed_m_s = min(
        float(request.speed_m_s or getattr(Params, "PRECISION_MOVE_DEFAULT_SPEED_MPS", 1.0)),
        float(getattr(Params, "PRECISION_MOVE_MAX_SPEED_MPS", 5.0)),
    )
    position_tolerance_m = max(
        float(request.position_tolerance_m or getattr(Params, "PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M", 0.15)),
        float(getattr(Params, "PRECISION_MOVE_MIN_POSITION_TOLERANCE_M", 0.05)),
    )
    yaw_tolerance_deg = float(
        request.yaw_tolerance_deg or getattr(Params, "PRECISION_MOVE_DEFAULT_YAW_TOLERANCE_DEG", 5.0)
    )
    settle_time_sec = float(request.settle_time_sec or getattr(Params, "PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC", 1.0))
    timeout_sec = min(
        float(request.timeout_sec or getattr(Params, "PRECISION_MOVE_DEFAULT_TIMEOUT_SEC", 30.0)),
        float(getattr(Params, "PRECISION_MOVE_MAX_TIMEOUT_SEC", 180.0)),
    )
    control_rate_hz = max(2.0, float(getattr(Params, "PRECISION_MOVE_CONTROL_RATE_HZ", 10.0)))
    control_period_sec = 1.0 / control_rate_hz

    logger.info(
        "Starting precision move: frame=%s translation=(N %.2f, E %.2f, U %.2f) target_yaw=%.1f speed=%.2f",
        request.frame.value,
        translation_north_m,
        translation_east_m,
        translation_up_m,
        target.yaw_deg,
        max_speed_m_s,
    )

    settle_started_at: float | None = None
    deadline = time.monotonic() + timeout_sec
    offboard_started = False
    shaper = NedVelocityCommandShaper(
        max_horizontal_speed_m_s=max_speed_m_s,
        max_vertical_speed_m_s=min(max_speed_m_s, Params.PRECISION_MOVE_MAX_VERTICAL_SPEED_MPS),
        max_total_speed_m_s=max_speed_m_s,
        max_acceleration_m_s2=Params.PRECISION_MOVE_MAX_ACCELERATION_MPS2,
        max_jerk_m_s3=Params.PRECISION_MOVE_MAX_JERK_MPS3,
        max_dt_s=control_period_sec,
    )
    previous_control_time = time.monotonic()

    try:
        _, position_cls, velocity_cls = _load_offboard_types()
        if step:
            # Prime a stationary setpoint once. Never retry a rejected, uncertain or superseded entry.
            await drone.offboard.set_position_velocity_ned(
                position_cls(start_snapshot.north_m, start_snapshot.east_m, start_snapshot.down_m, target.yaw_deg),
                velocity_cls(0., 0., 0., target.yaw_deg))
            await verify_return_step(step)
            await drone.offboard.start()
        else:
            await _start_offboard_with_retry(
                drone, north_m=start_snapshot.north_m, east_m=start_snapshot.east_m,
                down_m=start_snapshot.down_m, yaw_deg=start_snapshot.yaw_deg, logger=logger,
            )
        offboard_started = True

        entered = False
        center_until = None
        while time.monotonic() < deadline:
            if step:
                state = await asyncio.to_thread(_local_get_json, DRONE_STATE_ROUTE)
                snapshot, displacement = _launch_snapshot(state, step)
                if snapshot.flight_mode != "OFFBOARD":
                    if (not entered and snapshot.flight_mode == step["guard"]["expected_mode"]
                            and time.monotonic() - previous_control_time < 3):
                        await asyncio.sleep(control_period_sec)
                        continue
                    raise ValueError("Swarm Return lost Offboard authority")
                entered = True
                if math.hypot(*displacement) > max_translation_m:
                    raise ValueError("Swarm Return launch target outside motion limit")
            else:
                snapshot = await asyncio.to_thread(_read_local_move_snapshot)
            if not snapshot.telemetry_available or not snapshot.is_armed:
                raise ValueError("precision_move lost armed, live local telemetry")
            north_error_m = target.north_m - snapshot.north_m
            east_error_m = target.east_m - snapshot.east_m
            if step:
                north_error_m, east_error_m = displacement
            down_error_m = target.down_m - snapshot.down_m
            if step and start_snapshot.altitude_msl_m is not None:
                # The launch approach is horizontal. A local-origin reset must
                # not command a climb or descent to the old local Down value.
                if snapshot.altitude_msl_m is None:
                    raise ValueError("Swarm Return global altitude unavailable")
                down_error_m = snapshot.altitude_msl_m - start_snapshot.altitude_msl_m
            position_error_m = math.sqrt(
                (north_error_m ** 2) + (east_error_m ** 2) + (down_error_m ** 2)
            )
            yaw_error_deg = abs(_signed_heading_error_deg(target.yaw_deg, snapshot.yaw_deg))

            managed = step and step["guard"].get("formation_phase") == "leader_home"
            horizontal_error = math.hypot(north_error_m, east_error_m)
            inside_pad = managed and horizontal_error <= position_tolerance_m
            # The acceptance radius is not the aiming point. Continue the
            # damped approach briefly, without requiring the inner aim to
            # be reached or restarting the budget after a noisy pad exit.
            if inside_pad and center_until is None:
                center_until = time.monotonic() + settle_time_sec
            brake = inside_pad and (
                horizontal_error <= Params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M
                or time.monotonic() >= center_until
            )
            velocity_vector = (0.0, 0.0, 0.0) if brake else _build_velocity_vector(
                north_error_m,
                east_error_m,
                0.0 if inside_pad else down_error_m,
                max_speed_m_s,
                (snapshot.north_velocity_m_s, snapshot.east_velocity_m_s, snapshot.down_velocity_m_s),
            )
            control_time = time.monotonic()
            command = shaper.shape(velocity_vector, max(1e-6, control_time - previous_control_time))
            previous_control_time = control_time
            # One outer position loop, one bounded velocity command. A distant
            # PX4 position target would add an unbounded position correction
            # to this velocity and invalidate the requested-speed contract.
            await drone.offboard.set_velocity_ned(velocity_cls(*command, target.yaw_deg))

            measured_speed = math.sqrt(snapshot.north_velocity_m_s ** 2 +
                                       snapshot.east_velocity_m_s ** 2 + snapshot.down_velocity_m_s ** 2)
            command_speed = math.sqrt(sum(float(v) ** 2 for v in command))
            # Formation Return holds altitude and yaw throughout travel. The GCS
            # owns its single dwell, including when already inside the launch pad.
            if managed:
                if brake and command_speed <= Params.PRECISION_MOVE_SETTLE_SPEED_MPS:
                    break
                await asyncio.sleep(control_period_sec)
                continue
            if (position_error_m <= position_tolerance_m and yaw_error_deg <= yaw_tolerance_deg
                    and measured_speed <= Params.PRECISION_MOVE_SETTLE_SPEED_MPS
                    and command_speed <= Params.PRECISION_MOVE_SETTLE_SPEED_MPS):
                if settle_started_at is None:
                    settle_started_at = time.monotonic()
                elif (time.monotonic() - settle_started_at) >= settle_time_sec:
                    break
            else:
                settle_started_at = None

            await asyncio.sleep(control_period_sec)
        else:
            raise TimeoutError("precision_move timed out before converging within tolerance")

        await drone.offboard.set_velocity_ned(velocity_cls(0.0, 0.0, 0.0, target.yaw_deg))
        await asyncio.sleep(min(0.25, control_period_sec))

        if request.hold_mode == PrecisionMoveHoldMode.PX4_HOLD:
            offboard_started = False
            if step:
                await _release_launch_move(drone, step, velocity_cls, target.yaw_deg)
            else:
                await _safe_stop_offboard(drone, logger)
                await _wait_until_hold_mode(drone)

        logger.info(
            "Precision move completed: target=(N %.2f, E %.2f, D %.2f) yaw=%.1f",
            target.north_m,
            target.east_m,
            target.down_m,
            target.yaw_deg,
        )
        return
    except BaseException:
        if offboard_started and step:
            try:
                await _release_launch_move(drone, step, velocity_cls, target.yaw_deg)
            except Exception:
                logger.warning("Swarm Return cleanup unconfirmed or control changed", exc_info=True)
        elif offboard_started:
            await _safe_stop_offboard(drone, logger)
        raise
