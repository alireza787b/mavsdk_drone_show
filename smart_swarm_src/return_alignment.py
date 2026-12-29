"""A short-lived horizontal reference for the existing follower controller."""

from dataclasses import dataclass
import math
import time

from pydantic import BaseModel, ConfigDict, Field

from src.swarm_return_guard import check_airborne, horizontal_offset, mode_name


# A fresh global fix and a fresh local fix can still describe different instants.
MAX_FIX_SKEW_MS = 200


class ReturnSlot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    hw_id: str
    follow: str
    flight_id: str = Field(min_length=1)
    revision: str
    runtime_id: str
    sequence: int
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    valid_ms: int = Field(gt=0)


@dataclass
class LocalSlot:
    target: tuple[float, float]
    observed: tuple[float, float]
    expires: float
    version: int
    follow: str
    return_id: str
    observed_at: float

    @classmethod
    def from_report(cls, reply, payload, state, sent, version, params):
        slot = ReturnSlot.model_validate(reply["return_slot"])
        now = time.monotonic()
        local_ms = state["local_position_timestamp_ms"]
        global_ms = state["global_position_timestamp_ms"]
        wall_ms = time.time() * 1000
        observed_at = now - (wall_ms - local_ms) / 1000
        oldest = now - (wall_ms - min(global_ms, local_ms)) / 1000
        expires = min(sent + slot.valid_ms / 1000, min(sent, oldest) + params.SMART_SWARM_SOURCE_MAX_AGE_SEC)
        if (now >= expires or not reply.get("return_id")
                or reply.get("engage") is not True or reply.get("abort") is not False
                or payload.get("role") != "follower" or payload.get("phase") not in {"tracking", "acquiring", "settling"}
                or any(getattr(slot, k) != payload.get(k) for k in ("hw_id", "follow", "revision", "runtime_id", "sequence"))
                or slot.revision != payload.get("applied_revision")
                or state.get("last_control_command_id") != payload["command_id"]
                or str(state.get("follow_mode")) != slot.follow or state.get("smart_swarm_active") is not True
                or mode_name(state) != "OFFBOARD" or state.get("local_position_ok") is not True
                or not observed_at <= now or not abs(local_ms - global_ms) <= MAX_FIX_SKEW_MS):
            raise ValueError("Return slot expired or controller changed")
        check_airborne(state, slot.hw_id, slot.flight_id, params)
        # Re-project from paired native global/local fixes on each receipt. A reset
        # of the local datum cannot move the geographic destination.
        delta = horizontal_offset(slot.latitude, slot.longitude, state["position_lat"], state["position_long"])
        observed = state["local_position_north"], state["local_position_east"]
        if (not all(math.isfinite(v) for v in observed)
                or math.hypot(*delta) > params.PRECISION_MOVE_MAX_TRANSLATION_M):
            raise ValueError("Invalid local slot")
        target = observed[0] + delta[0], observed[1] + delta[1]
        return cls(target, observed, expires, version, slot.follow, reply["return_id"], observed_at)

    def current(self, own, now, version, follow, params):
        if now >= self.expires or self.version != version or self.follow != str(follow):
            return False
        # Bound each NED step, including resets late in the lease. The first
        # SDK receipt can slightly predate the companion's local fix.
        stamp = own.get("updated_monotonic")
        if stamp is None or not 0 <= now - stamp <= params.SMART_SWARM_SOURCE_MAX_AGE_SEC:
            return False
        position = own["pos_n"], own["pos_e"]
        bound = params.SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S * abs(stamp - self.observed_at)
        if not math.dist(self.observed, position) <= bound + params.SMART_SWARM_POSITION_DEADBAND_M:
            return False
        self.observed, self.observed_at = position, stamp
        return True
