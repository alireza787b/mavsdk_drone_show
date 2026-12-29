"""Saved-cluster launch and truthful runtime presentation for Smart Swarm.

Uses the existing command journal/dispatch and callback capabilities.  It does
not own flight control, leader election, or an independent safety policy.
"""
from __future__ import annotations

import time
from fastapi import HTTPException
from src.smart_swarm_contract import (
    SmartSwarmSession, SwarmLinkObservation, dependency_closed_targets, normalize_topology,
    resolve_clusters, topology_revision, required_reference_ids,
)
from swarm_height_advisory import build_height_advisory
from telemetry_observation_order import observation_age_ms


def resolve_start_scope(cluster, request):
    """One cluster, exact command targets, inferred read-only upstream sources."""
    all_ids = [m['hw_id'] for m in cluster['members']]
    if request.target_hw_ids is not None:
        if request.excluded_hw_ids:
            raise ValueError('Use explicit aircraft or legacy exclusions, not both')
        targets = request.target_hw_ids
        if len(set(targets)) != len(targets) or not set(targets) <= set(all_ids):
            raise ValueError('Choose unique aircraft from this formation')
        references = required_reference_ids(cluster['members'], targets)
        return targets, references, [hw for hw in all_ids if hw not in targets and hw not in references]
    excluded = set(request.excluded_hw_ids)
    if not excluded <= set(all_ids):
        raise ValueError('Excluded aircraft are not in this formation')
    return dependency_closed_targets(cluster['members'], list(excluded)), [], sorted(excluded, key=int)


def build_preview(deps):
    assignments = normalize_topology(deps.load_swarm() or [])
    with deps.telemetry_lock:
        telemetry = {str(k): dict(v) for k, v in deps.telemetry_data_all_drones.items()}
    now_ms = int(time.time() * 1000)
    config_loader = getattr(deps, 'load_config', None)
    fleet = {str(item['hw_id']): item for item in (config_loader() or [])} if callable(config_loader) else {}
    clusters = resolve_clusters(assignments)
    for cluster in clusters:
        unavailable = []
        for member in cluster["members"]:
            state = telemetry.get(member["hw_id"], {})
            member['pos_id'] = fleet.get(member['hw_id'], {}).get('pos_id')
            member['callsign'] = fleet.get(member['hw_id'], {}).get('callsign')
            timestamp = state.get("telemetry_timestamp_ms") or state.get("update_time") or 0
            try:
                timestamp = float(timestamp)
                if timestamp < 10_000_000_000:
                    timestamp *= 1000
            except (TypeError, ValueError):
                timestamp = 0
            available = state.get("telemetry_available") is not False and 0 <= now_ms - timestamp <= 5000
            member["available"] = available
            member["link_observation"] = SwarmLinkObservation.current(
                state.get("link_observation"), hw_id=member["hw_id"], follow=member["follow"],
                now_ms=now_ms, session_id=state.get("current_command_id"),
            ) if available else None
            member["armed"] = state.get("is_armed")
            # Advisory presentation only: node-side live admission remains authoritative.
            member['relative_altitude_m'] = state.get('relative_altitude_m')
            member['altitude_report'] = state.get('altitude_report')
            member['flight_mode'] = state.get('flight_mode')
            member['landed_state'] = state.get('landed_state')
            member['landed_state_timestamp_ms'] = state.get('landed_state_timestamp_ms', 0)
            member['landed_state_age_ms'] = state.get('landed_state_age_ms')
            member['readiness_summary'] = state.get('readiness_summary')
            member['readiness_status'] = state.get('readiness_status')
            member['battery_remaining'] = state.get('battery_remaining_percent', state.get('battery_remaining'))
            for field in ('battery_voltage', 'battery_charge_state', 'battery_fault_bitmask', 'battery_age_ms'):
                member[field] = state.get(field)
            member['smart_swarm_active'] = state.get('smart_swarm_active')
            member['last_control_command_id'] = state.get('last_control_command_id')
            member['yaw'] = state.get('yaw')
            member['attitude_timestamp_ms'] = state.get('attitude_timestamp_ms')
            age = observation_age_ms(state, 'global_position_timestamp_ms')
            member['global_position_age_ms'] = age if 0 <= age < 5000 else None
            member['position_lat'] = state.get('position_lat')
            member['position_long'] = state.get('position_long')
            member['position_alt'] = state.get('position_alt')
            member['global_position_valid'] = state.get('global_position_valid')
            launch = state.get('launch_reference') or {}
            if (isinstance(launch, dict) and launch.get('source') in ('GLOBAL_POSITION_INT', 'HOME_POSITION')
                    and launch.get('flight_id') and launch.get('boot_epoch') and available and member['armed']):
                member['flight_id'] = launch['flight_id']
                member['launch_position'] = {key: launch.get(key) for key in ('latitude', 'longitude')}
            if not available:
                unavailable.append(member["hw_id"])
        cluster["unavailable_hw_ids"] = unavailable
        cluster["available_hw_ids"] = dependency_closed_targets(cluster["members"], unavailable)
        cluster["partial_exclusion_hw_ids"] = sorted(
            set(m["hw_id"] for m in cluster["members"]) - set(cluster["available_hw_ids"]),
            key=int,
        )
        cluster["altitude_warning"] = build_height_advisory(cluster["members"], telemetry, now_ms)
    return {"revision": topology_revision(assignments), "clusters": clusters,
            "runtime_mode": 'SITL' if getattr(getattr(deps, 'Params', None), 'sim_mode', False) else 'REAL'}


async def start_cluster(deps, request):
    from command_submission import submit_tracked_command, build_replay_receipt
    from schemas import SubmitCommandRequest

    # A lost HTTP response must recover the same command even if the operator
    # edited the layout or a node reconnected since the original acceptance.
    existing = await deps.get_command_tracker().lookup_command_by_idempotency_key(request.idempotency_key)
    if existing:
        snapshot = existing.get("params", {}).get("smart_swarm") or {}
        clusters = resolve_clusters(snapshot.get("assignments", []))
        requested_cluster = request.cluster_id
        if requested_cluster is None and len(clusters) == 1:
            requested_cluster = clusters[0]["cluster_id"]
        original_cluster = next((c for c in clusters if c["cluster_id"] == requested_cluster), None)
        try:
            expected, references, excluded = resolve_start_scope(original_cluster, request) if original_cluster else ([], [], [])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if (existing.get("mission_type") != 2 or snapshot.get("revision") != request.revision
            or (existing.get("params", {}).get("accept_swarm_readiness_advisories") is True)
               != (request.accept_swarm_readiness_advisories is True)
            or set(snapshot.get("excluded_hw_ids", [])) != set(excluded)
            or set(snapshot.get("reference_hw_ids", [])) != set(references)
            or set(existing.get("target_drones", [])) != set(expected)):
            raise HTTPException(409, "Idempotency key already belongs to a different command")
        return build_replay_receipt(existing)

    preview = build_preview(deps)
    if request.revision != preview["revision"]:
        raise HTTPException(409, "Swarm layout changed; review the updated formation")
    clusters = preview["clusters"]
    cluster = next((c for c in clusters if c["cluster_id"] == request.cluster_id), None)
    if cluster is None and request.cluster_id is None and len(clusters) == 1:
        cluster = clusters[0]
    if cluster is None:
        raise HTTPException(409, "Choose the saved swarm cluster to start")
    try:
        targets, references, excluded = resolve_start_scope(cluster, request)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not targets:
        raise HTTPException(409, "No available leader and follow chain to start")
    # A stale GCS cache is advisory. With no explicit exclusions, send the
    # complete reviewed cluster and let each node check fresh flight evidence.
    assignments = normalize_topology([member for c in preview["clusters"] for member in c["members"]])
    session = SmartSwarmSession(
        revision=preview["revision"], assignments=assignments,
        expected_hw_ids=targets, excluded_hw_ids=sorted(excluded), reference_hw_ids=references,
    )
    return await submit_tracked_command(deps, SubmitCommandRequest(
        mission_type=2, trigger_time=0, target_drone_ids=targets,
        idempotency_key=request.idempotency_key, smart_swarm=session,
        accept_swarm_readiness_advisories=request.accept_swarm_readiness_advisories,
        operator_label="Start Smart Swarm" if not excluded else "Start partial Smart Swarm",
    ))


def runtime_summary(params, targets, *, now_ms=None, terminal=False):
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    snapshot = params.get("smart_swarm")
    if not snapshot:
        return None
    reports = params.get("_swarm_runtime", {})
    live_phases = {"active", "acquiring", "settling", "tracking", "tracking_degraded", "holding"}
    active = [i for i in targets if reports.get(i, {}).get("phase") in live_phases
              and now_ms - reports[i]["received_at_ms"] <= 15000]
    takeover = [i for i in targets if reports.get(i, {}).get("phase") == "takeover"]
    leader_session_active = any(
        str(reports.get(i, {}).get("role", "")).lower() == "leader"
        and reports.get(i, {}).get("phase") in live_phases
        and now_ms - reports[i]["received_at_ms"] <= 15000
        for i in targets
    )
    if terminal:
        confirmed_stop = all(reports.get(i, {}).get("phase") in {"takeover", "stopped", "failed"} for i in targets)
        state = ("pilot_takeover" if takeover else "stopped") if confirmed_stop else "unconfirmed"
    elif len(active) == len(targets):
        phases = {reports[i]["phase"] for i in targets}
        state = ("holding" if "holding" in phases else
                 "tracking_degraded" if "tracking_degraded" in phases else
                 "acquiring" if "acquiring" in phases else
                 "settling" if "settling" in phases else
                 "partial" if snapshot.get("excluded_hw_ids") else "active")
    elif any(reports.get(i, {}).get('phase') == 'review_required' for i in targets):
        state = 'review_required'
    elif takeover:
        state = "pilot_takeover"
    elif active or any(r.get("phase") in {"active", "holding", "stopped", "failed"} for r in reports.values()):
        state = "degraded"
    else:
        state = "starting"
    return {"state": state, "active_hw_ids": active, "targets": targets,
            "leader_session_active": leader_session_active,
            "excluded_hw_ids": snapshot.get("excluded_hw_ids", []),
            "reference_hw_ids": snapshot.get("reference_hw_ids", []), "nodes": reports}
