"""Review a leader move to its recorded launch point and a group landing in place."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import time

from command_timeout_policy import estimate_command_tracking_timeout_ms
from swarm_return_alignment import current_offsets, landing_slots
from swarm_capture_service import verified_ground_edge
from swarm_return_scope import observed_control_commands, omitted_followers
from telemetry_observation_order import observation_age_ms

from src.enums import Mission
from src.smart_swarm_contract import captured_layout, resolve_clusters, topology_revision
from src.swarm_return_guard import check_airborne_observation, horizontal_offset, mode_name, speed


def position(row, origin):
    return horizontal_offset(row["position_lat"], row["position_long"], *origin)


def fleet_snapshot(deps):
    with deps.telemetry_lock:
        return {str(k): dict(v) for k, v in deps.telemetry_data_all_drones.items()}


def return_observations(deps, ids, *, rows=None):
    """Require the selected aircraft. Only fresh outside fixes can add obstacles."""
    rows = fleet_snapshot(deps) if rows is None else rows
    observed = {hw: rows.get(hw, {}) for hw in ids}
    max_age_ms = deps.Params.SMART_SWARM_SOURCE_MAX_AGE_SEC * 1000
    for hw, row in rows.items():
        if hw in observed or row.get("telemetry_available") is False:
            continue
        lat, lon = row.get("position_lat"), row.get("position_long")
        if (row.get("global_position_valid") is True
                and type(lat) in (float, int) and -90 <= lat <= 90
                and type(lon) in (float, int) and -180 <= lon <= 180
                and 0 <= observation_age_ms(row, "global_position_timestamp_ms") <= max_age_ms):
            observed[hw] = row
    return observed


REJOIN_SECONDS = 20.0
SETTLE_SECONDS = 2.0
SETTLE_WARNING_SECONDS = 5.0


class ReturnProblem(ValueError):
    """A failed plan has no command receipt. Suggested actions require separate review."""

    def __init__(self, code, message, hw=None):
        super().__init__(f"H{hw} · {message}" if hw else message)
        self.code = code
        self.message = message
        self.hw_ids = [hw] if hw else []


class ObservationGap(ReturnProblem):
    """Only a station observation gap can defer a decision. Never use stale positions."""

    def __init__(self, hw, remaining):
        super().__init__("telemetry_delayed", "flight data stale", hw)
        self.deadline = time.monotonic() + remaining


def check_station_airborne(row, hw, flight_id, params):
    return check_airborne_observation(row, hw, flight_id, params, age_ms=observation_age_ms)


def observation_gaps(rows, params, *, attitude_hw=None, required=None):
    """Age from the source clock, including the poller's unavailable placeholder."""
    gaps = {}
    for hw in rows if required is None else required:
        row = rows.get(hw, {})
        unavailable = not row or row.get("telemetry_available") is False
        fields = ["global_position_timestamp_ms"]
        if hw == attitude_hw and not unavailable:
            fields.append("attitude_timestamp_ms")
        ages = [
            0 if unavailable and not row.get(field) else observation_age_ms(row, field) / 1000
            for field in fields
        ]
        if not all(0 <= age < params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC for age in ages):
            raise ReturnProblem("telemetry_delayed", "flight data stale", hw)
        if unavailable or max(ages) > params.SMART_SWARM_SOURCE_MAX_AGE_SEC:
            gaps[hw] = ObservationGap(hw, params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC - max(ages))
    return gaps


def require_observations(gaps):
    if gaps:
        raise min(gaps.values(), key=lambda gap: gap.deadline)


def other_aircraft(rows, ids, origin):
    """Reserve each fresh bystander fix from return_observations for geometry checks."""
    return {hw: position(row, origin) for hw, row in rows.items() if hw not in ids}


class SessionMismatch(ReturnProblem):
    """Bounded ownership diagnostics without coordinates or callback secrets."""

    def __init__(self, hw, reason, command, report, revision):
        messages = {
            "owner_changed": "Control changed since the saved formation started.",
            "conflicting_commands": "Multiple Swarm sessions reported. Check control.",
            "session_not_tracking": "Swarm tracking unconfirmed.",
            "configuration_changed": "Applied formation changed. Review formation.",
            "report_unconfirmed": "Waiting for a current Swarm report.",
        }
        super().__init__(reason, messages[reason], hw)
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
            members[hw]["follow"] == "0" for hw in targets
        ):
            # A Jog can reach the tracker before its first ownership heartbeat.
            if any(rows.get(hw, {}).get("last_control_command_id") != command["command_id"] for hw in targets):
                raise ReturnProblem("leader_moving", "Checking movement.", min(targets, key=int))
            continue
        if command["mission_type"] != Mission.SMART_SWARM.value:
            raise ReturnProblem("command_active", "Another flight command is active.", min(targets, key=int))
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
            raise ReturnProblem("session_unknown", "active formation session not confirmed", hw)
    return sessions


def leader_motion(plan, row, params, remaining):
    """Use one launch-frame action within its normal motion and time limits."""
    distance = math.hypot(*position(row, plan["origin"]))
    if distance <= plan["radius_m"]:
        return None
    if distance > params.PRECISION_MOVE_MAX_TRANSLATION_M:
        raise ReturnProblem("motion_limit", "Leader launch point exceeds the precision move limit")
    travel = distance / plan["speed_m_s"]
    timeout = max(60.0, params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC) + travel
    if timeout > params.PRECISION_MOVE_MAX_TIMEOUT_SEC:
        raise ReturnProblem("motion_limit", "Leader launch point exceeds the precision move timeout")
    altitude = row.get("position_alt")
    if not isinstance(altitude, (int, float)) or isinstance(altitude, bool) or not math.isfinite(altitude):
        raise ReturnProblem("airborne_unconfirmed", "Leader altitude unavailable")
    height = max(altitude - plan["launch"]["altitude_msl_m"], row.get("relative_altitude_m") or 0)
    landing = estimate_command_tracking_timeout_ms(Mission.LAND, max_relative_altitude_m=height, params=params)
    if timeout + SETTLE_WARNING_SECONDS + plan.get("recovery_sec", REJOIN_SECONDS) + landing / 1000 > remaining:
        raise ReturnProblem("motion_limit", "Return time budget cannot cover the leader move and landing")
    return dict(frame="launch", translation_m={}, speed_m_s=plan["speed_m_s"],
                position_tolerance_m=plan["radius_m"], timeout_sec=timeout)


def follower_override(row, hw, plan, params):
    """Missing telemetry cannot prove a takeover. Positive control changes win."""
    if (row.get("telemetry_available") is False
            or not 0 <= observation_age_ms(row, "heartbeat_timestamp_ms")
            <= params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000):
        return False
    owner = row.get("last_control_command_id")
    flight = (row.get("launch_reference") or {}).get("flight_id")
    return (
        mode_name(row) in {"POSITION", "MANUAL", "STABILIZED", "ALTITUDE", "RETURN", "LAND", "DESCEND", "MISSION"}
        or row.get("is_armed") is False
        or bool(owner and plan["sessions"].get(hw) and owner != plan["sessions"][hw])
        or bool(flight and plan["flight_ids"].get(hw) and flight != plan["flight_ids"][hw])
    )


def observed_follower_owner(row, follow, params):
    """The live follower can supply an owner even if the station missed Start."""
    if (row.get("telemetry_available") is not False and row.get("smart_swarm_active") is True
            and str(row.get("follow_mode")) == follow and mode_name(row) == "OFFBOARD"
            and 0 <= observation_age_ms(row, "heartbeat_timestamp_ms")
            <= params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000):
        return row.get("last_control_command_id")
    return None


def unguided_followers(plan, commands):
    """Retained flight ownership permits reviewed Land, but cannot grant a new slot."""
    if not plan["captured_available"]:
        return []
    sessions = plan.get("reviewed_sessions", plan["sessions"])
    active = {c["command_id"]: (c.get("swarm_runtime") or {}).get("nodes", {})
              for c in commands if c["mission_type"] == Mission.SMART_SWARM.value and c.get("phase") != "terminal"}
    unavailable = []
    for hw in plan["target_drone_ids"]:
        if hw == plan["leader_hw_id"]:
            continue
        report = active.get(sessions.get(hw), {}).get(hw) or {}
        if not report.get("runtime_id") or report.get("applied_revision") != plan["revision"]:
            unavailable.append(hw)
    return unavailable


def formation_advisories(plan, rows, params, nontracking, commands):
    """Advisories never change the selected recipients or create extra steps."""
    advisories = []

    def advise(code, ids, message):
        if ids:
            labels = ", ".join("H" + hw for hw in ids)
            advisories.append(dict(code=code, hw_ids=ids, message=f"{labels} · {message}"))

    advise("omitted_followers", plan["omitted_follower_ids"], "Outside To. Check any remaining followers.")
    advise("guidance_unavailable", unguided_followers(plan, commands),
           "Fixed landing guidance unavailable. May land in place away from the displayed target.")
    selected = plan["target_drone_ids"]
    live = {}
    missing = []
    for hw in selected:
        row = rows.get(hw, {})
        try:
            check_station_airborne(row, hw, plan["flight_ids"].get(hw), params)
            live[hw] = position(row, plan["origin"])
        except (ValueError, KeyError, TypeError):
            missing.append(hw)
            continue
        if hw in nontracking or row.get("smart_swarm_active") is not True or not plan["sessions"].get(hw):
            missing.append(hw)
    advise("follower_data", missing, "Following unconfirmed. Check control before landing.")
    points = {**live, **plan["outside"]}
    close = set()
    for a, b in itertools.combinations(points, 2):
        if (a in live or b in live) and math.dist(points[a], points[b]) < plan["clearance_m"]:
            close.update((a, b))
    advise("separation", sorted(close), "Check landing space. Aircraft are close together.")
    return advisories


async def build_plan(deps, ids, *, reviewed=None, layout=None, landing_timing="independent"):
    params = deps.Params
    assignments = deps.load_swarm() or []
    revision = topology_revision(assignments)
    selected = set(ids)
    cluster = next(
        (c for c in resolve_clusters(assignments)
         if c["cluster_id"] in selected and selected <= {m["hw_id"] for m in c["members"]}), None
    )
    if not cluster or len(selected) < 2 or not selected <= {str(d["hw_id"]) for d in deps.load_config()}:
        raise ReturnProblem("invalid_scope", "Select the leader and its returning followers in To")
    leader = cluster["cluster_id"]
    members = {m["hw_id"]: m for m in cluster["members"]}
    rows = fleet_snapshot(deps)
    commands = await deps.get_command_tracker().get_control_relevant_commands(
        native_owner_ids={row.get("last_control_command_id") for row in rows.values()})
    commands = observed_control_commands(commands, rows, params)
    snapshot = rows
    rows = return_observations(deps, ids, rows=rows)
    row = rows[leader]
    require_observations(observation_gaps(rows, params, required=[leader]))
    owner = row.get("last_control_command_id")
    completed_move = next((c for c in commands
        if c["command_id"] == owner and c["mission_type"] == Mission.PRECISION_MOVE.value
        and c.get("status") == "completed" and c.get("completed_at")), None)
    if completed_move and not math.isfinite(observation_age_ms(
            row, "heartbeat_timestamp_ms", since_ms=completed_move["completed_at"])):
        remaining = params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC - max(
            0, time.time() * 1000 - completed_move["completed_at"]) / 1000
        if remaining <= 0:
            raise ReturnProblem("telemetry_delayed", "flight data stale", leader)
        raise ObservationGap(leader, remaining)
    if not 0 <= observation_age_ms(row, "heartbeat_timestamp_ms") <= params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000:
        raise ReturnProblem("telemetry_delayed", "flight data stale", leader)
    # Jog ownership can arrive while the heartbeat still reports pre-move Hold.
    if any(c["mission_type"] == Mission.PRECISION_MOVE.value and c["command_id"] == owner
           and c.get("phase") != "terminal" and c.get("status") != "completed" for c in commands):
        raise ReturnProblem("leader_moving", "Finishing movement.", leader)
    if mode_name(row) not in {"HOLD", "POSITION"}:
        raise ReturnProblem("mode_changed", "Check flight mode.", leader)
    if row.get("smart_swarm_active") is False:
        raise ReturnProblem("swarm_inactive", "Swarm is off.", leader)
    if row.get("smart_swarm_active") is not True or not owner:
        raise ReturnProblem("session_unknown", "Swarm control unconfirmed.", leader)
    if str(row.get("follow_mode")) != "0":
        raise ReturnProblem("configuration_changed", "Leader assignment changed.", leader)
    try:
        measured_speed = speed(row)
    except (TypeError, ValueError):
        measured_speed = math.nan
    if not math.isfinite(measured_speed):
        raise ReturnProblem("telemetry_delayed", "Velocity unavailable.", leader)
    reference = row.get("launch_reference") or {}
    if not reference.get("flight_id") or str(reference.get("hw_id")) != leader:
        raise ReturnProblem("launch_unavailable", "Launch position unavailable.", leader)
    try:
        launch = check_station_airborne(row, leader, reference["flight_id"], params)
    except ValueError as exc:
        raise ReturnProblem("airborne_unconfirmed", "Airborne position unconfirmed.", leader) from exc
    launch_fields = ("observed_at_ms", "airborne_at_ms", "altitude_msl_m", "latitude", "longitude")
    if (launch.get("source") not in ("GLOBAL_POSITION_INT", "HOME_POSITION") or launch.get("datum") != "MSL"
            or not all(type(launch.get(key)) in (int, float) and math.isfinite(launch[key]) for key in launch_fields)
            or not launch.get("boot_epoch") or not 0 < launch["observed_at_ms"] <= launch["airborne_at_ms"]
            or not -90 <= launch["latitude"] <= 90
            or not -180 <= launch["longitude"] <= 180):
        raise ReturnProblem("launch_unavailable", "launch record incomplete", leader)
    altitude = row.get("position_alt")
    if not isinstance(altitude, (int, float)) or isinstance(altitude, bool) or not math.isfinite(altitude):
        raise ReturnProblem("airborne_unconfirmed", "leader airborne height unconfirmed", leader)
    if not altitude - launch["altitude_msl_m"] > params.PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M:
        raise ReturnProblem("airborne_unconfirmed", "leader airborne height unconfirmed", leader)
    radius = params.SWARM_RETURN_PAD_RADIUS_M
    velocity = params.SWARM_RETURN_SPEED_M_S
    clearance = params.SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M
    if (not 0 < radius or not 0 < clearance or not 0 < velocity < params.SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S
            or velocity > params.PRECISION_MOVE_MAX_SPEED_MPS):
        raise ReturnProblem("invalid_settings", "Review return speed, arrival radius and separation settings")
    sessions = session_evidence(commands, [leader], revision, members, rows)
    origin = (launch["latitude"], launch["longitude"])
    plan = dict(
        target_drone_ids=list(ids), leader_hw_id=leader, cluster_id=leader, revision=revision,
        destination="formation_at_leader_launch",
        landing_timing=(reviewed or {}).get("landing_timing", landing_timing),
        land_lead_ms=getattr(params, "SWARM_RETURN_LAND_LEAD_MS", 0),
        land_max_wait_ms=getattr(params, "SWARM_RETURN_LAND_MAX_WAIT_MS", 0),
        leader_destination=dict(latitude=origin[0], longitude=origin[1], source="launch_reference"),
        phases=["returning", "landing"], radius_m=radius, clearance_m=clearance, speed_m_s=velocity,
        max_duration_sec=params.SWARM_RETURN_MAX_DURATION_SEC,
        recovery_sec=getattr(params, "SWARM_RETURN_RECOVERY_SEC", REJOIN_SECONDS),
        origin=origin, launch=dict(launch), owner=owner, mode=mode_name(row), sessions=sessions,
        flight_ids={leader: launch["flight_id"]}, follows={hw: members[hw]["follow"] for hw in ids},
    )
    nontracking = set()
    for hw in selected - {leader}:
        follower = rows[hw]
        relevant = [c for c in commands if hw in c["target_drones"]]
        if any(c["mission_type"] != Mission.SMART_SWARM.value and c.get("phase") != "terminal"
               for c in relevant):
            raise ReturnProblem("command_active", "another flight command is active", hw)
        session = next((c for c in reversed(relevant) if c["mission_type"] == Mission.SMART_SWARM.value
                        and c["command_id"] == follower.get("last_control_command_id")), None)
        if session is None:
            session = next((c for c in relevant if c["command_id"] == sessions[leader]), None)
        seen = observed_follower_owner(follower, plan["follows"][hw], params)
        previous_owner = (reviewed or {}).get("sessions", {}).get(hw)
        current_owner = session["command_id"] if session else seen
        if previous_owner and current_owner and previous_owner != current_owner:
            raise ReturnProblem("control_changed", "flight control changed", hw)
        if current_owner or previous_owner:
            sessions[hw] = current_owner or previous_owner
        report = (((session or {}).get("swarm_runtime") or {}).get("nodes") or {}).get(hw) or {}
        if mode_name(follower) != "OFFBOARD" or (report and report.get("phase") not in {"tracking", "tracking_degraded"}):
            nontracking.add(hw)
        previous = (reviewed or {}).get("flight_ids", {}).get(hw)
        if previous:
            plan["flight_ids"][hw] = previous
        if report.get("phase") == "takeover" or follower_override(follower, hw, plan, params):
            raise ReturnProblem("control_changed", "flight control changed", hw)
        flight_id = (follower.get("launch_reference") or {}).get("flight_id")
        if not previous and flight_id and sessions.get(hw) and follower.get("last_control_command_id") == sessions[hw]:
            plan["flight_ids"][hw] = flight_id
    # Project imports can reach station storage without the interactive Apply route.
    layout_rows = []
    for assignment in assignments:
        if assignment.get("ground_capture") and not verified_ground_edge(assignment):
            assignment = {k: v for k, v in assignment.items() if k != "ground_capture"}
        layout_rows.append(assignment)
    capture = captured_layout(layout_rows, leader, ids)
    layout = (reviewed or {}).get("layout") or layout or ("captured" if capture else "current")
    if layout == "captured" and not capture:
        raise ReturnProblem("configuration_changed", "Captured layout unavailable. Review Current formation.")
    plan.update(layout=layout, captured_available=bool(capture))
    if reviewed and layout == "current":
        # Heading changes after review must never rotate a confirmed footprint.
        plan["slots"] = reviewed["slots"]
    else:
        offsets = capture if layout == "captured" else current_offsets(members, snapshot, ids, leader, params)
        plan["slots"] = landing_slots(plan, offsets, rows)
    # Stronger evidence for a previously missing follower can arrive after review.
    # Its optional identity may narrow the native guard, never expand the recipients.
    frozen = {key: value for key, value in plan.items() if key not in {"flight_ids", "sessions", "slots"}}
    # Missing optional launch marks can sharpen the guard but never change a slot.
    frozen["slots"] = [{k: v for k, v in slot.items() if k != "launch_delta_m"} for slot in plan["slots"]]
    frozen["leader_session"] = sessions[leader]
    plan["plan_id"] = hashlib.sha256(json.dumps(frozen, sort_keys=True, allow_nan=False).encode()).hexdigest()
    plan["omitted_follower_ids"] = omitted_followers(commands, ids)
    plan["outside"] = other_aircraft(rows, ids, origin)
    plan["advisories"] = formation_advisories(plan, rows, params, nontracking, commands)
    leader_motion(plan, row, params, plan["max_duration_sec"])
    return plan
