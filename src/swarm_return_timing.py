"""Optional clock hint for one already-authorized Swarm Return Land command."""
from __future__ import annotations

import asyncio
import time

from pydantic import BaseModel, ConfigDict, Field

CLOCK_TOLERANCE_MS = 200
FINAL_CHECK_MARGIN_MS = 1000
MAX_LEAD_MS = 10_000
MAX_WAIT_MS = 3000


class LandTimingHint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    issued_at_ms: int = Field(gt=0)
    target_at_ms: int = Field(gt=0)
    max_wait_ms: int = Field(ge=0, le=MAX_WAIT_MS)


def landing_hint(job, rows, guards, now_ms, *, source_max_age_sec):
    """Choose one target without polling or changing native command recipients."""
    if job["land_reason"] != "settled":
        return None, job["land_reason"]
    if set(guards) != set(job["target_drone_ids"]):
        return None, "missing_session"
    lead, wait = job["land_lead_ms"], job["land_max_wait_ms"]
    if not (0 < lead <= MAX_LEAD_MS and 0 < wait <= MAX_WAIT_MS):
        return None, "outside_window"
    target = now_ms + lead
    for hw, guard in guards.items():
        row = rows.get(hw, {})
        if not guard.get("flight_id") or row.get("telemetry_available") is False:
            return None, "missing_flight"
        if row.get("swarm_land_timing_supported") is not True:
            return None, "unsupported"
        # The reverse check at admission bounds skew in the other direction.
        sent = row.get("server_time")
        if type(sent) is not int or not -CLOCK_TOLERANCE_MS <= now_ms - sent <= source_max_age_sec * 1000:
            return None, "clock_unconfirmed"
        if target + FINAL_CHECK_MARGIN_MS >= guard["expires_at_ms"]:
            return None, "short_budget"
    return LandTimingHint(issued_at_ms=now_ms, target_at_ms=target, max_wait_ms=wait), None


def local_land_deadline(hint):
    """Anchor to request receipt. Only the original command installation can use it."""
    now = time.time_ns() // 1_000_000
    if (abs(now - hint.issued_at_ms) > CLOCK_TOLERANCE_MS
            or not 0 < hint.target_at_ms - hint.issued_at_ms <= MAX_LEAD_MS):
        return None
    return time.monotonic_ns() // 1_000_000 + hint.target_at_ms - now


async def time_native_land(step, state):
    """Wait only in a stable native mode. The normal guard always wins."""
    from smart_swarm_src.control_authority import MODE_OBSERVATION_TIMEOUT_SEC
    from src.action_runners.precision_move import verify_return_step
    from src.swarm_return_guard import mode_name

    hint = step["guard"]["land_timing"]
    target = hint["target_at_ms"]
    deadline = step.get("land_deadline_monotonic_ms")
    reason = None
    ready = now = time.time_ns() // 1_000_000
    while True:
        remaining = deadline - time.monotonic_ns() // 1_000_000 if type(deadline) is int else None
        if remaining is None or abs(target - now - remaining) > CLOCK_TOLERANCE_MS:
            reason = "clock_unconfirmed"
            break
        if remaining <= 0:
            break
        if remaining > hint["max_wait_ms"] or target + FINAL_CHECK_MARGIN_MS >= step["guard"]["expires_at_ms"]:
            reason = "outside_window"
            break
        if (mode_name(state) not in {"HOLD", "POSITION"} or state.get("is_armed") is not True
                or state.get("telemetry_available") is False
                or state.get("landed_state") != 2 or state.get("system_status") != 4):
            reason = "native_state"
            break
        await asyncio.sleep(remaining / 1000)
        # The companion already streams PX4 HEARTBEAT. Reopening the SDK
        # subscription here adds up to a full heartbeat period per aircraft.
        initial_mode = mode_name(state)
        state = await verify_return_step(step, releasing=True)
        now = time.time_ns() // 1_000_000
        heartbeat = state.get("heartbeat_timestamp_ms")
        if (mode_name(state) != initial_mode or state.get("telemetry_available") is False
                or type(heartbeat) is not int or not 0 <= now - heartbeat <= MODE_OBSERVATION_TIMEOUT_SEC * 1000):
            raise ValueError("Swarm Return native mode changed or stale before Land")
    status = "independent" if reason else "late" if now - target > CLOCK_TOLERANCE_MS else "on_time"
    return dict(status=status, reason=reason, target_at_ms=target, ready_at_ms=ready, invoked_at_ms=now)
