"""Read-only comparison of native PX4 height samples on the same MSL datum."""
import math

from src.enums import Mission
from src.telemetry_display import ALTITUDE_STALE_AFTER_MS

HEIGHT_REVIEW_THRESHOLD_M = 1.0


def _timestamp(record, key):
    value = record.get(key)
    return int(value) if type(value) in (int, float) and math.isfinite(value) and value > 0 else None


def _current(timestamp, now_ms):
    return timestamp is not None and 0 <= now_ms - timestamp <= ALTITUDE_STALE_AFTER_MS


def update_observed_rtk_fix(record, previous, now_ms):
    """Count only an uninterrupted series of advancing, observed fixed samples."""
    stamp = _timestamp(record, "gps_raw_timestamp_ms")
    record["rtk_fixed_observed_since_ms"] = None
    record.pop("_rtk_first_observed_ms", None)
    if (not record.get("telemetry_available") or record.get("gps_fix_type") != 6
            or not _current(stamp, now_ms)):
        return
    prior = _timestamp(previous, "gps_raw_timestamp_ms")
    first = _timestamp(previous, "_rtk_first_observed_ms")
    if (first and prior and first <= prior and previous.get("ip") == record.get("ip")
            and 0 <= stamp - prior <= ALTITUDE_STALE_AFTER_MS):
        record["_rtk_first_observed_ms"] = first
        if stamp > first:
            record["rtk_fixed_observed_since_ms"] = first
    else:
        record["_rtk_first_observed_ms"] = stamp


def build_height_advisory(members, telemetry, now_ms):
    """Compare heights only in a common, observed flight phase."""
    by_id = {row["hw_id"]: row for row in members}
    planned = {"0": 0.0}
    samples = []
    valid = []
    for hw_id, member in by_id.items():
        # Memoize ancestors, including those listed after their followers.
        path = []
        parent = hw_id
        while parent not in planned:
            path.append(parent)
            parent = by_id[parent]["follow"]
        for child in reversed(path):
            link = by_id[child]
            planned[child] = planned[link["follow"]] + (link["offset_z"] if link["follow"] != "0" else 0.0)

        row = telemetry.get(hw_id, {})
        height = row.get("position_alt")
        if (row.get("global_position_valid") is not True or type(height) not in (int, float)
                or not math.isfinite(height) or not member["available"]):
            height = None
        gps_fix = row.get("gps_fix_type") if member["available"] else None
        absolute = ((row.get("altitude_report") or {}).get("sources") or {}).get("absolute_msl") or {}
        running_swarm = row.get("smart_swarm_active") is True or (
            row.get("mission") == Mission.SMART_SWARM.value and row.get("state") != 0
        )
        activity_known = type(row.get("smart_swarm_active")) is bool or type(row.get("mission")) is int
        formation_phase = "unknown"
        if member["available"] and activity_known:
            formation_phase = "joining" if running_swarm else "idle"
        sample = {
            "hw_id": hw_id, "planned_height_m": planned[hw_id],
            "follow": member["follow"], "formation_phase": formation_phase,
            "altitude_m": height, "altitude_timestamp_ms": None if absolute.get("timing_status") == "future" else _timestamp(row, "global_position_timestamp_ms"),
            "gps_fix_type": gps_fix, "gps_timestamp_ms": _timestamp(row, "gps_raw_timestamp_ms"),
            "rtk_fixed_observed_since_ms": row.get("rtk_fixed_observed_since_ms") if gps_fix == 6 else None,
            "landed_state": row.get("landed_state") if member["available"] else None,
            "landed_timestamp_ms": _timestamp(row, "landed_state_timestamp_ms"),
        }
        samples.append(sample)
        if height is not None and _current(sample["altitude_timestamp_ms"], now_ms):
            valid.append(sample)

    heights = [s["altitude_m"] for s in valid]
    advisory = {
        "spread_m": round(max(heights) - min(heights), 2) if len(heights) >= 2 else None,
        "threshold_m": HEIGHT_REVIEW_THRESHOLD_M, "max_age_ms": ALTITUDE_STALE_AFTER_MS,
        "leader_id": next((row["hw_id"] for row in members if row["follow"] == "0"), None),
        "reference": "fused_global_msl", "observed_at_ms": now_ms,
        "valid_count": len(valid), "expected_count": len(samples), "samples": samples,
        "members": [{"hw_id": s["hw_id"], "altitude_m": round(s["altitude_m"], 2)} for s in valid],
    }
    apply_formation_evidence(advisory, {})
    return advisory


def apply_formation_evidence(advisory, runtime_nodes):
    """Use planned spacing only once the followers report tracking this formation."""
    now_ms = advisory["observed_at_ms"]
    samples = advisory["samples"]
    followers = {sample["hw_id"]: sample for sample in samples if sample["follow"] != "0"}
    for hw_id, sample in followers.items():
        evidence = runtime_nodes.get(hw_id) or {}
        phase = (evidence.get("report") or {}).get("phase")
        if not evidence.get("stale", True) and phase:
            if phase in {"tracking", "tracking_degraded"}:
                sample["formation_phase"] = "tracking"
            elif phase in {"ready", "active", "acquiring", "settling", "holding"}:
                sample["formation_phase"] = "joining"
        elif evidence.get("report") and sample["formation_phase"] == "joining":
            sample["formation_phase"] = "unknown"

    phases = {sample["landed_state"] if _current(sample["landed_timestamp_ms"], now_ms) else None for sample in samples}
    formation = {sample["formation_phase"] for sample in followers.values()}
    comparison = None
    if phases == {1} or (phases == {2} and formation <= {"idle"}):
        comparison = "readings"
    elif phases == {2} and formation == {"tracking"}:
        comparison = "planned"
    values = [sample["altitude_m"] - (sample["planned_height_m"] if comparison == "planned" else 0)
              for sample in samples if sample["altitude_m"] is not None and _current(sample["altitude_timestamp_ms"], now_ms)]
    spread = max(values) - min(values) if comparison and len(values) >= 2 else None
    advisory.update(active=spread is not None and spread > advisory["threshold_m"], comparison=comparison,
                    comparison_spread_m=round(spread, 2) if spread is not None else None)
