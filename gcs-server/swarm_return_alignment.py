"""Geometry and motion evidence for the terminal, horizontal part of Swarm Return."""

import itertools
import math
from collections import deque

from shapely.geometry import LineString, Point
from telemetry_observation_order import observation_age_ms

from smart_swarm_src.utils import transform_body_to_nea
from src.swarm_return_guard import horizontal_offset, horizontal_destination


def current_offsets(members, rows, ids, leader, params):
    """Only a body edge consumes a heading, and always its parent's."""
    offsets = {leader: (0., 0.)}

    def resolve(hw):
        if hw not in offsets:
            member = members[hw]
            parent = member["follow"]
            origin = resolve(parent)
            if origin is None:
                return None
            north, east = member["offset_x"], member["offset_y"]
            if member["frame"] == "body":
                row = rows.get(parent, {})
                yaw = row.get("yaw")
                if (row.get("telemetry_available") is False
                        or type(yaw) not in (int, float) or not math.isfinite(yaw)
                        or not 0 <= observation_age_ms(row, "attitude_timestamp_ms")
                        <= params.SMART_SWARM_SOURCE_MAX_AGE_SEC * 1000):
                    return None
                north, east = transform_body_to_nea(north, east, yaw)
            offsets[hw] = origin[0] + north, origin[1] + east
        return offsets[hw]

    return {hw: point for hw in ids if (point := resolve(hw)) is not None}


def landing_slots(plan, offsets, rows):
    slots = []
    for hw in plan["target_drone_ids"]:
        if hw not in offsets:
            continue
        north, east = offsets[hw]
        lat, lon = horizontal_destination(north, east, *plan["origin"])
        ref = rows[hw].get("launch_reference") or {}
        delta = None
        if (str(ref.get("hw_id")) == hw and ref.get("flight_id")
                and ref["flight_id"] == plan["flight_ids"].get(hw)
                and ref.get("source") in {"HOME_POSITION", "GLOBAL_POSITION_INT"}
                and type(ref.get("latitude")) in (float, int) and -90 <= ref["latitude"] <= 90
                and type(ref.get("longitude")) in (float, int) and -180 <= ref["longitude"] <= 180):
            delta = math.hypot(*horizontal_offset(lat, lon, ref["latitude"], ref["longitude"]))
        slots.append(dict(hw_id=hw, north_m=north, east_m=east, latitude=lat, longitude=lon, launch_delta_m=delta))
    return slots


def clear_paths(positions, destinations, clearance):
    """Check entire segments. Independent controllers can move at different times."""
    paths = []
    for hw, start in positions.items():
        end = destinations.get(hw, start)
        paths.append(LineString([start, end]) if start != end else Point(start))
    return all(a.distance(b) >= clearance for a, b in itertools.combinations(paths, 2))


class DriftWindow:
    """Average signed motion over advancing source time. A stale gap breaks the dwell."""

    def __init__(self):
        self.samples = deque()

    def observe(self, row, duration, params):
        stamp = row.get("global_position_timestamp_ms")
        velocity = tuple(row.get("velocity_" + axis) for axis in ("north", "east", "down"))
        if (not 0 <= observation_age_ms(row, "global_position_timestamp_ms") <= params.SMART_SWARM_SOURCE_MAX_AGE_SEC * 1000
                or not all(type(v) in (float, int) and math.isfinite(v) for v in velocity)):
            self.samples.clear()
            return "telemetry"
        samples = self.samples
        if samples and not 0 <= stamp - samples[-1][0] <= params.SMART_SWARM_SOURCE_MAX_AGE_SEC * 1000:
            samples.clear()
        if not samples or stamp > samples[-1][0]:
            samples.append((stamp, velocity))
        cutoff = stamp - duration * 1000
        while len(samples) > 1 and samples[1][0] <= cutoff:
            samples.popleft()
        if samples[0][0] > cutoff:
            return "settling"
        # Time weighting keeps a burst of closely spaced observations from
        # dominating a slower interval. Re-polling a sample adds no evidence.
        drift = [0., 0., 0.]
        for (t0, v0), (t1, v1) in itertools.pairwise(samples):
            weight = (t1 - max(t0, cutoff)) / (duration * 1000)
            for i in range(3):
                drift[i] += (v0[i] + v1[i]) * .5 * weight
        if math.hypot(*drift[:2]) > params.PRECISION_MOVE_SETTLE_SPEED_MPS:
            return "horizontal_drift"
        if abs(drift[2]) > params.PRECISION_MOVE_SETTLE_SPEED_MPS:
            return "vertical_motion"
        return None
