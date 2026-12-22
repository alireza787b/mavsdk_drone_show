"""Bounded formation translation and own-pad transfer checks for one cluster."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import time

from command_timeout_policy import estimate_command_tracking_timeout_ms
from swarm_return_scope import observed_control_commands, omitted_followers
from telemetry_observation_order import observation_age_ms

from src.command_execution_contract import mission_is_recovery, mission_requires_launch_armability_probe
from src.enums import Mission
from src.smart_swarm_contract import resolve_clusters, topology_revision
from src.swarm_return_guard import check_airborne_observation, horizontal_offset, mode_name, speed


def position(row, origin):
    return horizontal_offset(row["position_lat"], row["position_long"], *origin)


def distance_to_leg(point, start, end):
    direction = (end[0] - start[0], end[1] - start[1])
    length2 = sum(v * v for v in direction)
    if not length2:
        return math.dist(point, start)
    t = sum((p - s) * d for p, s, d in zip(point, start, direction)) / length2
    return math.dist(point, tuple(s + max(0.0, min(t, 1.0)) * d for s, d in zip(start, direction)))


def clear_leg(hw, points, destination, margin):
    return all(
        other == hw or distance_to_leg(point, points[hw], destination) >= margin
        for other, point in points.items()
    )


def pick_order(points, pads, clearance, radius):
    """At most four aircraft. Check every straight leg against all occupied Holds."""
    transfers = [hw for hw in pads if math.dist(points[hw], pads[hw]) > radius]
    for order in itertools.permutations(transfers):
        waiting = points.copy()
        for hw in order:
            if not clear_leg(hw, waiting, pads[hw], clearance):
                break
            waiting[hw] = pads[hw]
        else:
            return list(order)
    raise ValueError("Approach blocked by a waiting aircraft. Review the formation.")


def motion_budget(plan, rows, params, remaining, *, before_hold=False):
    """Keep the tracker allowance for descent and disarm out of the route budget."""
    height = 0.0
    for pad in plan["pads"]:
        row = rows[pad["hw_id"]]
        height = max(
            height, row["position_alt"] - pad["altitude_msl_m"], row.get("relative_altitude_m") or 0.0
        )
    remaining -= (
        estimate_command_tracking_timeout_ms(Mission.LAND, max_relative_altitude_m=height, params=params)
        / 1000
    )
    if before_hold:
        remaining -= estimate_command_tracking_timeout_ms(Mission.HOLD, params=params) / 1000
        remaining -= params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC
    if remaining <= 0:
        raise ValueError("Return time budget cannot cover Hold and landing")
    return remaining


def leg_overhead(params):
    """Estimate each new action process, acceleration, braking and both dwells."""
    # Each leg starts a separate native action. One SDK startup allowance
    # covers the observed extra lifecycle cost without changing child timeouts.
    return params.ACTION_MAVSDK_SERVER_START_TIMEOUT_SEC + 2 * (
        params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC
        + params.SWARM_RETURN_SPEED_M_S / params.PRECISION_MOVE_MAX_ACCELERATION_MPS2
        + params.PRECISION_MOVE_MAX_ACCELERATION_MPS2 / params.PRECISION_MOVE_MAX_JERK_MPS3
    )


def _arc_paths(start, end, limit):
    """Chords about the leader pad (origin), shortest sweep first at each resolution.

    Interpolate measured radii to accommodate pad offsets without adding an
    outer staging ring. Always use the exact assigned pad as the final target.
    """
    r0, r1 = math.hypot(*start), math.hypot(*end)
    if not min(r0, r1):
        return
    initial = math.atan2(start[1], start[0])
    sweep = (math.atan2(end[1], end[0]) - initial) % math.tau
    if not sweep:
        return
    directions = sorted((sweep, sweep - math.tau), key=abs)
    for count in range(2, limit + 1):
        for turn in directions:
            path = []
            for i in range(1, count):
                angle = initial + turn * i / count
                radius = r0 + (r1 - r0) * i / count
                path.append((radius * math.cos(angle), radius * math.sin(angle)))
            yield path + [end]


def _transfer_path(hw, waiting, pad, margin, params, budget):
    start = waiting[hw]
    speed = params.SWARM_RETURN_SPEED_M_S
    overhead = leg_overhead(params)
    length = math.dist(start, pad)
    if length > params.PRECISION_MOVE_MAX_TRANSLATION_M:
        return None
    if clear_leg(hw, waiting, pad, margin):
        return [pad], length / speed + overhead
    if any(other != hw and math.dist(spot, pad) < margin for other, spot in waiting.items()):
        return None
    # The direct distance is a lower bound for either sweep. Never search
    # beyond the shared deadline or issue sub-resolution waypoint movements.
    tolerance = params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M
    limit = int((budget - length / speed) / overhead)
    # A full sweep plus the radial change bounds the length of any
    # discretization. More segments would be below the movement resolution.
    r0, r1 = math.hypot(*start), math.hypot(*pad)
    limit = min(limit, int((math.tau * max(r0, r1) + abs(r0 - r1)) / tolerance))
    for path in _arc_paths(start, pad, limit):
        occupied = waiting.copy()
        cost = 0.0
        for target in path:
            distance = math.dist(occupied[hw], target)
            cost += distance / speed + overhead
            if (
                cost > budget
                or not tolerance < distance <= params.PRECISION_MOVE_MAX_TRANSLATION_M
                or not clear_leg(hw, occupied, target, margin)
            ):
                break
            occupied[hw] = target
        else:
            return path, cost
    return None


def transfer_paths(points, pads, params, budget):
    """Prefer a completely straight order, then permit bounded follower arcs."""
    radius = params.SWARM_RETURN_PAD_RADIUS_M
    margin = params.SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M + 2 * radius
    budget -= params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC
    try:
        orders = [pick_order(points, pads, margin, radius)]
    except ValueError:
        transfers = [hw for hw in pads if math.dist(points[hw], pads[hw]) > radius]
        orders = itertools.permutations(transfers)
    best = None
    remaining = 0.0
    for order in orders:
        waiting, routes, available = points.copy(), {}, budget
        for hw in order:
            route = _transfer_path(hw, waiting, pads[hw], margin, params, available)
            if route is None:
                break
            routes[hw], cost = route
            available -= cost
            waiting[hw] = pads[hw]
        else:
            if available > remaining:
                best, remaining = routes, available
    if best is None:
        raise ValueError("Approach blocked by a waiting aircraft or exceeds the motion budget")
    return best, remaining


def fleet_snapshot(deps):
    with deps.telemetry_lock:
        return {str(k): dict(v) for k, v in deps.telemetry_data_all_drones.items()}


def return_observations(deps, ids, commands, *, reviewed_outside=(), rows=None):
    """Keep selected aircraft, known obstacles and active flight targets in scope."""
    rows = fleet_snapshot(deps) if rows is None else rows
    required = set(ids).union(reviewed_outside)
    for command in commands:
        mission = command["mission_type"]
        if (
            mission in {Mission.SMART_SWARM.value, Mission.PRECISION_MOVE.value}
            or mission_requires_launch_armability_probe(mission)
            or mission_is_recovery(mission)
        ):
            required.update(command["target_drones"])
    # The poller sets a receipt timestamp and is_armed=False before any native sample.
    native_fields = (
        "update_time",
        "global_position_timestamp_ms",
        "local_position_timestamp_ms",
        "gps_raw_timestamp_ms",
        "baro_timestamp_ms",
        "attitude_timestamp_ms",
        "heartbeat_timestamp_ms",
        "landed_state_timestamp_ms",
        "landed_state",
        "launch_reference",
    )
    required.update(
        hw
        for hw, row in rows.items()
        if (
            (row and row.get("telemetry_available") is not False)
            or row.get("is_armed") is True
            or row.get("global_position_valid") is True
            or any(row.get(field) for field in native_fields)
        )
    )
    return {hw: rows.get(hw, {}) for hw in required}


class ObservationGap(ValueError):
    """Only a station observation gap can defer a decision. Never use stale positions."""

    def __init__(self, hw, remaining):
        super().__init__(f"H{hw} · flight data stale")
        self.deadline = time.monotonic() + remaining


def check_station_airborne(row, hw, flight_id, params):
    return check_airborne_observation(row, hw, flight_id, params, age_ms=observation_age_ms)


def observation_gaps(rows, params, *, attitude_hw=None):
    """Age from the source clock, including the poller's unavailable placeholder."""
    gaps = {}
    for hw, row in rows.items():
        unavailable = not row or row.get("telemetry_available") is False
        fields = ["global_position_timestamp_ms"]
        if hw == attitude_hw and not unavailable:
            fields.append("attitude_timestamp_ms")
        ages = [
            0 if unavailable and not row.get(field) else observation_age_ms(row, field) / 1000
            for field in fields
        ]
        if not all(0 <= age < params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC for age in ages):
            raise ValueError(f"H{hw} · flight data stale")
        if unavailable or max(ages) > params.SMART_SWARM_SOURCE_MAX_AGE_SEC:
            gaps[hw] = ObservationGap(hw, params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC - max(ages))
    return gaps


def require_observations(gaps):
    if gaps:
        raise min(gaps.values(), key=lambda gap: gap.deadline)


def other_aircraft(rows, ids, origin, params, gaps):
    obstacles = {}
    for hw, row in rows.items():
        if hw in ids or hw in gaps:
            continue
        if row.get("global_position_valid") is not True:
            raise ValueError(f"H{hw} · outside aircraft position unknown")
        if not speed(row) <= params.PRECISION_MOVE_SETTLE_SPEED_MPS:
            raise ValueError(f"H{hw} · outside aircraft moving")
        obstacles[hw] = position(row, origin)
    return obstacles


def require_spacing(points, clearance):
    for (a, pa), (b, pb) in itertools.combinations(points.items(), 2):
        if not math.dist(pa, pb) >= clearance:
            raise ValueError(f"H{a} and H{b} · insufficient horizontal separation")


class SessionMismatch(ValueError):
    """Bounded ownership diagnostics without coordinates or callback secrets."""

    def __init__(self, hw, reason, command, report, revision):
        super().__init__(f"H{hw} · wait for the saved formation to be tracking")
        self.evidence = dict(hw_id=hw, reason=reason, command_id=command['command_id'],
            phase=report.get('phase'), report_revision=report.get('revision'),
            applied_revision=report.get('applied_revision'), expected_revision=revision,
            received_at_ms=report.get('received_at_ms'))


def session_evidence(commands, ids, revision, members, rows):
    """Called only after native flight observations have passed their age checks."""
    sessions = {}
    leader_jogs = {hw for command in commands
        if command['mission_type'] == Mission.PRECISION_MOVE.value
        for hw in set(command['target_drones']).intersection(ids)
        if members[hw]['follow'] == '0'
        and rows[hw].get('last_control_command_id') == command['command_id']}
    for command in commands:
        targets = set(command["target_drones"]).intersection(ids)
        if not targets:
            continue
        if command["mission_type"] == Mission.PRECISION_MOVE.value and all(
            members[hw]["follow"] == "0"
            and rows.get(hw, {}).get("last_control_command_id") == command["command_id"]
            for hw in targets
        ):
            continue
        if command["mission_type"] != Mission.SMART_SWARM.value:
            raise ValueError("Another flight command is active. Wait for it to finish.")
        params = command.get('params') or {}
        snapshot = params.get('smart_swarm') or {}
        reports = (command.get("swarm_runtime") or {}).get("nodes") or {}
        for hw in targets:
            report = reports.get(hw, {})
            leader = members[hw]["follow"] == "0"
            # Match the shared runtime view: receiving a new layout is not
            # proof it was installed; legacy reports may use the pinned Start.
            report_revision = report.get("applied_revision") or snapshot.get("revision")
            if hw in sessions:
                raise SessionMismatch(hw, 'conflicting_commands', command, report, revision)
            if rows[hw].get('last_control_command_id') != command['command_id'] and hw not in leader_jogs:
                raise SessionMismatch(hw, 'owner_changed', command, report, revision)
            phases = {'active', 'holding', 'tracking_degraded'} if leader else {'tracking', 'tracking_degraded', 'holding'}
            if report and report.get('phase') not in phases:
                raise SessionMismatch(hw, 'session_not_tracking', command, report, revision)
            if report and (str(report.get('follow')) != members[hw]['follow']
                           or report.get('revision') != revision or report_revision != revision):
                raise SessionMismatch(hw, 'configuration_changed', command, report, revision)
            if not report or not 0 <= time.time() * 1000 - (report.get('received_at_ms') or 0) <= 15000:
                # Missing callbacks can use the engaged, pinned Start plus fresh
                # native ownership. Never replace explicit takeover/end evidence.
                if (params.get('_swarm_engaged') is not True
                        or snapshot.get('revision') != revision
                        or topology_revision(snapshot.get('assignments', [])) != revision
                        or rows[hw].get('smart_swarm_active') is not True
                        or str(rows[hw].get('follow_mode')) != members[hw]['follow']):
                    raise SessionMismatch(hw, 'report_unconfirmed', command, report, revision)
            sessions[hw] = command["command_id"]
    for hw in ids:
        if hw not in sessions:
            raise ValueError(f"H{hw} · active formation session not confirmed")
    return sessions


def transit_envelope(params):
    """Testable corridor allowance at each settled release, separate from pad size.

    This is an operating limit to verify in flight data. Do not infer the
    braking performance of a particular airframe from its command limits.
    """
    residual = params.PRECISION_MOVE_SETTLE_SPEED_MPS
    accel = min(params.SMART_SWARM_MAX_ACCELERATION_M_S2, params.PRECISION_MOVE_MAX_ACCELERATION_MPS2)
    jerk = min(params.SMART_SWARM_MAX_JERK_M_S3, params.PRECISION_MOVE_MAX_JERK_MPS3)
    return (
        params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M
        + params.SMART_SWARM_POSITION_DEADBAND_M
        + residual * (params.SMART_SWARM_SOURCE_MAX_AGE_SEC + accel / jerk)
        + residual**2 / (2 * accel)
    )


def translated(arrival, offset):
    return {hw: (x + offset[0], y + offset[1]) for hw, (x, y) in arrival.items()}


def transit_legs(params, arrival, start, outside, allowance, budget):
    """Check all parallel swept segments even if any member stops anywhere.

    Parallel segments attain minimum separation at an endpoint projection.
    Checking both orders covers both start and end for the equal translations.
    """
    distance = math.hypot(*start)
    margin = params.SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M + 2 * allowance
    if distance <= params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M:
        return []
    # Each child has its own watchdog. Admission estimates travel, ramp and
    # both the native and station dwell. Execution uses one monotonic deadline.
    speed = params.SWARM_RETURN_SPEED_M_S
    overhead = leg_overhead(params)
    leg_limit = min(
        math.ceil(distance / params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M),
        int((budget - distance / speed) / overhead),
    )
    if distance > params.PRECISION_MOVE_MAX_TRANSLATION_M:
        raise ValueError("Formation transit exceeds the qualified motion limit")
    for count in range(1, leg_limit + 1):
        if distance / count <= params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M:
            break
        first = translated(arrival, (start[0] / count, start[1] / count))
        if any(
            distance_to_leg(point, first[hw], target) < margin
            for hw, target in arrival.items()
            for other, point in arrival.items()
            if hw != other
        ):
            continue
        initial = translated(arrival, start)
        if any(
            distance_to_leg(point, initial[hw], target) < margin
            for hw, target in arrival.items()
            for point in outside.values()
        ):
            break
        return [(start[0] * i / count, start[1] * i / count) for i in reversed(range(count))]
    raise ValueError("Return corridor blocked or exceeds the bounded approach time budget")


async def build_plan(deps, ids, *, reviewed_outside=()):
    params = deps.Params
    assignments = deps.load_swarm() or []
    revision = topology_revision(assignments)
    selected = set(ids)
    cluster = next(
        (c for c in resolve_clusters(assignments)
         if c["cluster_id"] in selected and selected <= {m["hw_id"] for m in c["members"]}), None
    )
    if not cluster or len(selected) < 2 or not selected <= {str(d["hw_id"]) for d in deps.load_config()}:
        raise ValueError("Select the leader and its returning followers in To")
    leader = cluster["cluster_id"]
    members = {m["hw_id"]: m for m in cluster["members"] if m["hw_id"] in selected}
    followers = [m for m in members.values() if m["hw_id"] != leader]
    if len({m["frame"] for m in followers}) != 1 or any(
        m["follow"] != leader or m["offset_z"] != 0 for m in followers
    ):
        raise ValueError("Choose a level formation with one leader and a single offset frame")
    rows = fleet_snapshot(deps)
    commands = await deps.get_command_tracker().get_control_relevant_commands(
        native_owner_ids={row.get('last_control_command_id') for row in rows.values()})
    commands = observed_control_commands(commands, rows, params)
    if omitted_followers(commands, ids):
        raise ValueError("Include active followers in To")
    rows = return_observations(deps, ids, commands, reviewed_outside=reviewed_outside, rows=rows)
    attitude_hw = leader if followers[0]["frame"] == "body" else None
    gaps = observation_gaps(rows, params, attitude_hw=attitude_hw)
    moving_leader = any(
        c["mission_type"] == Mission.PRECISION_MOVE.value and c.get('phase') != 'terminal'
        and leader in c["target_drones"] for c in commands
    )
    completed_move = next((c for c in commands
        if c['command_id'] == rows.get(leader, {}).get('last_control_command_id')
        and c['mission_type'] == Mission.PRECISION_MOVE.value
        and c.get('status') == 'completed' and c.get('completed_at')), None)
    if completed_move and not math.isfinite(observation_age_ms(
            rows[leader], 'heartbeat_timestamp_ms', since_ms=completed_move['completed_at'])):
        # A completion receipt can precede the heartbeat observing its Hold.
        remaining = params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC - max(
            0, time.time() * 1000 - completed_move['completed_at']) / 1000
        if remaining <= 0:
            raise ValueError(f'H{leader} · flight data stale')
        raise ObservationGap(leader, remaining)
    radius = params.SWARM_RETURN_PAD_RADIUS_M
    velocity = params.SWARM_RETURN_SPEED_M_S
    clearance = params.SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M
    if (
        not 0 < 2 * radius < clearance
        or not 0 < velocity < params.SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S
        or velocity > params.PRECISION_MOVE_MAX_SPEED_MPS
    ):
        raise ValueError("Review return speed, pad radius and separation settings")
    envelope = transit_envelope(params)
    margin = clearance + 2 * radius
    pads, owners, modes = {}, {}, {}
    for hw in ids:
        row = rows.get(hw, {})
        if not row or row.get("telemetry_available") is False:
            continue
        if (
            row.get("smart_swarm_active") is not True
            or str(row.get("follow_mode")) != members[hw]["follow"]
            or not row.get("last_control_command_id")
            or mode_name(row)
            not in ({"HOLD", "POSITION"} if hw == leader and not moving_leader else {"OFFBOARD"})
        ):
            raise ValueError(f"H{hw} · wait for stable formation flight and fresh control")
        if hw in gaps:
            continue
        ref = check_station_airborne(row, hw, (row.get("launch_reference") or {}).get("flight_id"), params)
        if (
            ref.get("source") != "GLOBAL_POSITION_INT"
            or ref.get("datum") != "MSL"
            or not ref.get("boot_epoch")
            or not 0 < ref["observed_at_ms"] <= ref["airborne_at_ms"]
            or not math.isfinite(ref["altitude_msl_m"])
            or not -90 <= ref["latitude"] <= 90
            or not -180 <= ref["longitude"] <= 180
        ):
            raise ValueError(f"H{hw} · launch record incomplete")
        if not (
            row["position_alt"] - ref["altitude_msl_m"] > params.PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M
            and (leader in gaps or abs(row["position_alt"] - rows[leader]["position_alt"]) <= radius)
        ):
            raise ValueError(f"H{hw} · approach height not level or too low")
        if not math.isfinite(speed(row)):
            raise ValueError(f"H{hw} · wait for stable formation flight and fresh control")
        pads[hw] = {
            key: ref[key]
            for key in (
                "latitude",
                "longitude",
                "altitude_msl_m",
                "flight_id",
                "boot_epoch",
                "system_id",
                "component_id",
            )
        }
        pads[hw]["hw_id"] = hw
        owners[hw] = row["last_control_command_id"]
        modes[hw] = mode_name(row)
    require_observations(gaps)
    sessions = session_evidence(commands, ids, revision, members, rows)
    origin = (pads[leader]["latitude"], pads[leader]["longitude"])
    here = {hw: position(rows[hw], origin) for hw in ids}
    outside = other_aircraft(rows, ids, origin, params, gaps)
    locations = {hw: horizontal_offset(p["latitude"], p["longitude"], *origin) for hw, p in pads.items()}
    require_spacing({**here, **outside}, clearance)
    require_spacing({**locations, **outside}, margin)
    plan = dict(
        target_drone_ids=ids,
        leader_hw_id=leader,
        cluster_id=leader,
        revision=revision,
        destination="original_launch_spots",
        pads=list(pads.values()),
        phases=["returning", "approaching", "landing"],
        sessions=sessions,
        owners=owners,
        modes=modes,
        radius_m=radius,
        clearance_m=clearance,
        speed_m_s=velocity,
        transit_radius_m=envelope,
        max_duration_sec=params.SWARM_RETURN_MAX_DURATION_SEC,
    )
    # Review freezes intent, custody and exact destinations. GPS drift and the
    # distance needed to stop must never act as an implicit destination change.
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True, allow_nan=False).encode()).hexdigest()
    plan.update(
        plan_id=digest,
        origin=origin,
        locations=locations,
        outside=outside,
        followers=followers,
        attitude_hw=attitude_hw,
        leg_count=0,
        transfer_order=[],
    )
    budget = motion_budget(plan, rows, params, plan["max_duration_sec"], before_hold=True)
    if all(speed(rows[hw]) <= params.PRECISION_MOVE_SETTLE_SPEED_MPS for hw in ids):
        plan_route(plan, rows, params, budget)
    return plan


def plan_route(plan, rows, params, budget):
    leader, ids = plan["leader_hw_id"], plan["target_drone_ids"]
    outside, locations, followers = plan["outside"], plan["locations"], plan["followers"]
    radius, envelope = plan["radius_m"], plan["transit_radius_m"]
    here = {hw: position(rows[hw], plan["origin"]) for hw in ids}
    for hw in ids:
        if not abs(rows[hw]["position_alt"] - rows[leader]["position_alt"]) <= radius:
            raise ValueError(f"H{hw} · approach height unconfirmed")
    arrival = {leader: (0.0, 0.0)}
    for member in followers:
        hw = member["hw_id"]
        angle = math.radians(rows[leader]["yaw"]) if member["frame"] == "body" else 0.0
        x, y = member["offset_x"], member["offset_y"]
        arrival[hw] = (x * math.cos(angle) - y * math.sin(angle), x * math.sin(angle) + y * math.cos(angle))
        target = tuple(a + b for a, b in zip(here[leader], arrival[hw]))
        if not math.dist(here[hw], target) <= envelope:
            raise ValueError(f"H{hw} · wait for formation alignment")
    routes, budget = transfer_paths({**arrival, **outside}, locations, params, budget)
    legs = transit_legs(params, arrival, here[leader], outside, envelope, budget)
    plan.update(legs=legs, arrival=arrival, start=here, leg_count=len(legs), transfer_order=list(routes))
