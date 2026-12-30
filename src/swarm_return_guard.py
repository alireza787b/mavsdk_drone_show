"""Flight and command identity checks shared by the station and companion."""

from __future__ import annotations

import math
import time
import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pyproj import Geod

from src.px4_flight_modes import canonical_px4_mode_name, describe_px4_custom_mode
from src.swarm_return_timing import LandTimingHint

_WGS84 = Geod(ellps="WGS84")


class ReturnGuard(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    flight_id: str | None = Field(default=None, min_length=1)
    expected_control_command_id: str = Field(min_length=1)
    expected_mode: Literal["HOLD", "POSITION", "OFFBOARD"]
    expires_at_ms: int = Field(gt=0)
    land_timing: LandTimingHint | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    radius_m: float | None = Field(default=None, gt=0)
    launch_north_m: float = 0.0
    launch_east_m: float = 0.0
    fallback: bool = False
    initial_hold: bool = False
    formation_phase: Literal["leader_home", "land"] | None = None

    @model_validator(mode="after")
    def require_phase_evidence(self):
        if self.land_timing is not None and self.formation_phase != "land":
            raise ValueError("Landing timing requires a formation Land step")
        if self.formation_phase and (self.initial_hold or self.fallback):
            raise ValueError("Formation steps cannot also be hold or fallback steps")
        if self.formation_phase != "land" and any(
            value is None for value in (self.flight_id, self.latitude, self.longitude, self.radius_m)
        ):
            raise ValueError("Return motion requires a launch reference and reviewed position")
        return self


def horizontal_offset(latitude, longitude, origin_lat, origin_lon):
    """North/east displacement in metres for a short aircraft move."""
    bearing, _, length = _WGS84.inv(origin_lon, origin_lat, longitude, latitude)
    if not math.isfinite(length):
        raise ValueError("Invalid launch or aircraft coordinates")
    angle = math.radians(bearing)
    return length * math.cos(angle), length * math.sin(angle)


def horizontal_destination(north, east, origin_lat, origin_lon):
    bearing = math.degrees(math.atan2(east, north))
    lon, lat, _ = _WGS84.fwd(origin_lon, origin_lat, bearing, math.hypot(north, east))
    if not math.isfinite(lat) or not math.isfinite(lon):
        raise ValueError("Invalid landing coordinates")
    return lat, lon


def mode_name(state):
    mode = state.get("flight_mode")
    try:
        return describe_px4_custom_mode(int(mode)).upper()
    except (TypeError, ValueError):
        return canonical_px4_mode_name(mode)


def check_airborne(state, hw_id, flight_id, params):
    now = time.time() * 1000
    return check_airborne_observation(
        state, hw_id, flight_id, params, age_ms=lambda row, field: now - (row.get(field) or 0)
    )


def check_airborne_observation(state, hw_id, flight_id, params, *, age_ms):
    """Apply the same flight evidence requirements in the caller's clock domain."""
    ref = state.get("launch_reference") or {}
    if (
        str(state.get("hw_id")) != hw_id
        or str(ref.get("hw_id")) != hw_id
        or not flight_id
        or ref.get("flight_id") != flight_id
    ):
        raise ValueError(f"H{hw_id} · original launch spot unavailable or flight changed")
    if (
        state.get("system_status") != 4
        or state.get("is_armed") is not True
        or state.get("landed_state") != 2
        or state.get("telemetry_available") is False
        or state.get("global_position_valid") is not True
    ):
        raise ValueError(f"H{hw_id} · airborne position unconfirmed")
    for field in ("global_position_timestamp_ms", "heartbeat_timestamp_ms", "landed_state_timestamp_ms"):
        limit = (
            params.SMART_SWARM_SOURCE_MAX_AGE_SEC
            if field == "global_position_timestamp_ms"
            else params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC
        )
        if not 0 <= age_ms(state, field) <= limit * 1000:
            raise ValueError(f"H{hw_id} · flight data stale")
    return ref


def speed(state):
    return math.hypot(*(float(state.get(f"velocity_{key}", math.nan)) for key in ("north", "east", "down")))


def require_control(state, hw_id, guard, *, command_id=None, modes=None):
    """Check predecessor at admission and the installed command just before actuation."""
    from src.params import Params

    if guard.formation_phase == "land":
        # Automatic landing yields to a newer pilot/command without requiring
        # GNSS, follower position or a cached station readiness verdict.
        if str(state.get("hw_id")) != hw_id or (guard.flight_id and
                (state.get("launch_reference") or {}).get("flight_id") != guard.flight_id):
            raise ValueError(f"H{hw_id} · aircraft or flight changed")
    else:
        check_airborne(state, hw_id, guard.flight_id, Params)
    if time.time() * 1000 > guard.expires_at_ms:
        raise ValueError("Swarm Return step expired")
    if state.get("last_control_command_id") != (command_id or guard.expected_control_command_id) or mode_name(
        state
    ) not in (modes or {guard.expected_mode}):
        raise ValueError(f"H{hw_id} · flight control changed")
    if guard.formation_phase == "land":
        return
    if guard.formation_phase == "leader_home":
        if str(state.get("follow_mode")) != "0":
            raise ValueError(f"H{hw_id} · leader role changed")
        return
    if guard.fallback:
        if guard.expected_mode not in {"HOLD", "OFFBOARD"}:
            raise ValueError(f"H{hw_id} · native control is not available for fallback")
        return
    if guard.initial_hold:
        return
    if (
        state.get("smart_swarm_active") is not False
        or not speed(state) <= Params.PRECISION_MOVE_SETTLE_SPEED_MPS
        or not math.hypot(
            *horizontal_offset(state["position_lat"], state["position_long"], guard.latitude, guard.longitude)
        )
        <= guard.radius_m
    ):
        raise ValueError(f"H{hw_id} · aircraft moved outside its reviewed hold")


def admit_return_guard(state, hw_id, guard, *, records=()):
    """Bind follower Land to its current native controller, not an earlier station mode.

    This returns a local execution guard. The received command and its
    idempotency hash stay unchanged. A leader or legacy step retains its
    original mode check.
    """
    if guard.formation_phase != "land":
        require_control(state, hw_id, guard)
        return guard
    # The station stamps OFFBOARD for follower Land. Leader Land follows the
    # completed home move in Hold, or its reviewed Position/Hold at home.
    if guard.expected_mode != "OFFBOARD":
        if str(state.get("follow_mode")) != "0":
            raise ValueError(f"H{hw_id} · leader role changed")
        require_control(state, hw_id, guard)
        return guard
    from src.swarm_runtime_state import owned_swarm_follower_mode

    if mode_name(state) not in {"OFFBOARD", "HOLD"}:
        raise ValueError(f"H{hw_id} · flight control changed")
    modes = [mode for record in records if (mode := owned_swarm_follower_mode(
        record, command_id=guard.expected_control_command_id,
        hw_id=hw_id, follow=state.get("follow_mode"))) is not None]
    if len(modes) != 1:
        raise ValueError(f"H{hw_id} · current follower control unconfirmed")
    admitted = guard.model_copy(update={"expected_mode": modes[0]})
    # The private controller observation can be newer than the parent's 1 Hz
    # heartbeat during a normal internal Hold/rejoin transition. Foreign modes
    # were rejected above; identity, flight, owner and expiry still apply.
    require_control({**state, "flight_mode": modes[0]}, hw_id, admitted)
    return admitted


async def settle_follower_land_guard(guard, hw_id, read_state, read_records):
    """Allow an in-progress native mode transition before taking the command lock.

    Admission still rechecks the live owner inside the normal transaction.
    No permission is retained from this bounded, read-only wait.
    """
    if guard.formation_phase != "land" or guard.expected_mode != "OFFBOARD":
        return
    from smart_swarm_src.control_authority import MODE_OBSERVATION_TIMEOUT_SEC

    remaining = max(0., guard.expires_at_ms / 1000 - time.time())
    deadline = time.monotonic() + min(MODE_OBSERVATION_TIMEOUT_SEC, remaining)
    while True:
        state = read_state()
        if mode_name(state) not in {"OFFBOARD", "HOLD"}:
            return
        try:
            # Validate stable identity/expiry without assuming the station's
            # mode is still current during the follower's own transition.
            require_control({**state, "flight_mode": guard.expected_mode}, hw_id, guard)
        except (ValueError, KeyError, TypeError):
            return
        records = read_records()
        if not any(getattr(record, "command_id", None) == guard.expected_control_command_id
                   and getattr(record, "superseded", True) is False
                   and getattr(getattr(record, "process", None), "returncode", 0) is None
                   and getattr(record, "swarm_reentry_context", None) is not None
                   and getattr(record, "control_release", None) is None for record in records):
            return
        try:
            admit_return_guard(state, hw_id, guard, records=records)
            return
        except (ValueError, KeyError, TypeError):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(min(.05, remaining))
