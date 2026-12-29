"""Read-only formation measurements; owns no flight or configuration I/O."""
from __future__ import annotations

import asyncio
import math
import hmac
import time
import uuid

import navpy
from fastapi import HTTPException

from src.security.auth import build_auth_service
from origin_reference import OriginReferenceError, validate_fresh_global_position
from src.smart_swarm_contract import normalize_topology, resolve_clusters, topology_revision
from src.px4_flight_modes import decode_px4_custom_mode, describe_px4_custom_mode
from swarm_configuration_guard import configuration_lock, require_no_pending_swarm
from swarm_design_service import changed_formation_ids
from swarm_capture_policy import CaptureTiming


# Capture confidence limits, not PX4 preflight/arming or flight-controller gates.
CAPTURE_SAMPLE_POLL_SEC = 0.25
CAPTURE_MAX_SPEED_M_S = 0.5
CAPTURE_MAX_DRIFT_M = 0.35
CAPTURE_MAX_YAW_RATE_DEG_S = 5.0
CAPTURE_MAX_YAW_CHANGE_DEG = 3.0


def reject(code, message, hw_id=None):
    detail = {'code': code, 'message': message}
    if hw_id is not None:
        detail['hw_id'] = str(hw_id)
    raise HTTPException(409, detail=detail)


def configured_targets(deps, hw_ids):
    fleet = deps.load_config() or []
    targets = []
    for hw in sorted(set(hw_ids), key=int):
        matches = [d for d in fleet if str(d.get('hw_id')) == hw]
        if len(matches) != 1:
            reject('capture_identity_invalid', 'Every captured aircraft must have one configured hardware identity.', hw)
        targets.append(matches[0])
    return targets


def _finite(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return float(value)


def _source_age(sample, field, hw):
    emitted, timestamp = _finite(sample.get('emitted_at_ms')), _finite(sample.get(field))
    if emitted is None or timestamp is None or timestamp <= 0 or emitted < timestamp:
        reject('capture_timestamp_invalid', 'A required native sample timestamp is missing or inconsistent.', hw)
    return emitted - timestamp


def observation_age_ms(record):
    received = _finite(record.get('received_monotonic'))
    round_trip = _finite(record.get('round_trip_ms'))
    if received is None or round_trip is None or round_trip < 0 or received > time.monotonic():
        return math.inf
    return round_trip + max(0, (time.monotonic() - received) * 1000)


def validate_inactive_sample(record, hw):
    """Trust fresh node activity, never the saved ``follow_mode`` relationship."""
    sample = record.get('sample') or {}
    if str(sample.get('hw_id')) != hw:
        reject('capture_telemetry_unavailable', 'Fresh telemetry with the expected hardware identity is required.', hw)
    activity = sample.get('capture_activity')
    if not isinstance(activity, dict) or activity.get('schema_version') != 1:
        reject('capture_activity_unavailable', 'Update aircraft software to provide native capture activity evidence.', hw)
    elapsed = observation_age_ms(record)
    for field in ('heartbeat_timestamp_ms', 'landed_state_timestamp_ms'):
        _source_age({**sample, **activity}, field, hw)
    remaining = _finite(activity.get('valid_for_ms'))
    # The node owns native activity lifetime (heartbeat/landed evidence may
    # arrive at 1 Hz). Position/heading capture freshness is deliberately
    # separate; subtract transport and collection wait on our monotonic clock.
    if remaining is None or remaining <= elapsed:
        reject('capture_activity_stale', 'Aircraft activity evidence is delayed. Refresh before continuing.', hw)
    if activity.get('swarm_active') is not False:
        reject('capture_swarm_active', 'Stop following and confirm it has stopped before capturing or applying.', hw)
    if activity.get('state') != 0:
        reject('capture_action_active', 'Wait for the current aircraft action to finish before capturing or applying.', hw)
    mode = activity.get('flight_mode')
    try:
        main, sub = decode_px4_custom_mode(mode)
    except (TypeError, ValueError, OverflowError):
        main, sub = 0, 0
    if main == 0:
        reject('capture_flight_state_unavailable', 'Current PX4 mode is unavailable. Refresh before continuing.', hw)
    if (main == 4 and sub in {2, 4, 5, 6, 8, 9, 10, 20}) or main == 10:
        reject('capture_action_active', f'Wait for PX4 {describe_px4_custom_mode(mode)} to finish before capturing or applying.', hw)
    if type(activity.get('is_armed')) is not bool or activity.get('landed_state') not in (1, 2):
        reject('capture_flight_state_unavailable', 'Wait for confirmed grounded or settled airborne aircraft state.', hw)
    return sample


def validate_position_sample(record, hw, *, require_heading, max_age_ms):
    sample = record.get('sample') or {}
    if str(sample.get('hw_id')) != hw:
        reject('capture_telemetry_unavailable', 'Aircraft identity changed.', hw)
    elapsed = observation_age_ms(record)
    position_age = _source_age(sample, 'global_position_timestamp_ms', hw)
    if position_age + elapsed > max_age_ms:
        reject('capture_position_stale', 'Current PX4 global position is delayed. Refresh before capturing.', hw)
    try:
        position = validate_fresh_global_position(
            {**sample, 'hw_id': hw, 'telemetry_available': True}, hw_id=hw,
            now_ms=int(sample['emitted_at_ms']), max_age_ms=max_age_ms,
            require_disarmed=False,
        )
    except OriginReferenceError as exc:
        reject('capture_position_invalid', str(exc), hw)
    velocity = [_finite(sample.get(key)) for key in ('velocity_north', 'velocity_east', 'velocity_down')]
    speed = math.hypot(*velocity) if all(v is not None for v in velocity) else None
    quality = []
    if speed is None or speed > CAPTURE_MAX_SPEED_M_S:
        quality.append("Motion unknown" if speed is None else f"Moving {speed:.1f} m/s")
    heading = _finite(sample.get('yaw_deg'))
    heading_time = _finite(sample.get('attitude_timestamp_ms'))
    emitted = float(sample['emitted_at_ms'])
    heading_fresh = (heading is not None and heading_time is not None and heading_time > 0
                     and 0 <= emitted - heading_time + elapsed <= max_age_ms
                     and emitted >= heading_time)
    if require_heading and not heading_fresh:
        reject('capture_heading_stale', 'Waiting for parent heading.', hw)
    yaw_rate = _finite(sample.get('yaw_rate_deg_s'))
    if require_heading and yaw_rate is not None and abs(yaw_rate) > CAPTURE_MAX_YAW_RATE_DEG_S:
        quality.append("Turning")
    return {**position, 'heading_deg': heading % 360 if heading_fresh else None,
            'attitude_timestamp_ms': int(heading_time) if heading_fresh else None,
            'position_age_ms': position_age + elapsed, 'quality': quality, 'speed_m_s': speed}


def inactive_scope(before, after, required):
    ids = set(required) | changed_formation_ids(before, after)
    members = [*normalize_topology(before), *normalize_topology(after)]
    # Include old/new upstream dependencies when the draft reparents a branch.
    while True:
        expanded = ids | {m['follow'] for m in members if m['hw_id'] in ids and m['follow'] != '0'}
        if expanded == ids:
            return sorted(ids, key=int)
        ids = expanded


async def read_inactive_scope(deps, hw_ids):
    await require_no_pending_swarm(deps, hw_ids)
    records = await deps.get_fleet_rpc_service().read_swarm_samples(configured_targets(deps, hw_ids))
    for hw in hw_ids:
        validate_inactive_sample(records.get(hw, {}), hw)
    return records


async def recheck_inactive_scope(deps, hw_ids, records):
    """Called inside the local Start/write lock; no network wait under that lock."""
    await require_no_pending_swarm(deps, hw_ids)
    for hw in hw_ids:
        validate_inactive_sample(records.get(hw, {}), hw)


def reroot_members(members, leader_hw_id):
    by_id = {str(m['hw_id']): m for m in members}
    if leader_hw_id not in by_id:
        reject('capture_leader_invalid', 'The selected leader must belong to the captured cluster.', leader_hw_id)
    current, previous = leader_hw_id, '0'
    while current != '0':
        parent = str(by_id[current].get('follow', 0))
        by_id[current]['follow'] = int(previous)
        previous, current = current, parent


def capture_scope(members, target_hw_ids, leader_hw_id):
    """Editable recipients and read-only ancestors are separate scopes."""
    by_id = {m['hw_id']: m for m in normalize_topology(members)}
    selected = set(by_id) if target_hw_ids is None else set(target_hw_ids)
    if not selected or not selected <= by_id.keys():
        reject('capture_targets_invalid', 'Select aircraft from this saved formation.')
    if leader_hw_id not in by_id:
        reject('capture_leader_invalid', 'The selected leader must belong to the captured cluster.', leader_hw_id)
    # Changing the root reverses only this path. An omitted row is immutable.
    path, current = [], leader_hw_id
    while current != '0':
        path.append(current)
        current = by_id[current]['follow']
    if len(path) > 1 and not set(path) <= selected:
        reject('capture_leader_invalid', 'Select the current leader and its path before changing the leader.', leader_hw_id)
    required = selected | set(path)
    for hw in selected:
        current = by_id[hw]['follow']
        while current != '0':
            required.add(current)
            current = by_id[current]['follow']
    return sorted(selected, key=int), sorted(required - selected, key=int)


def sample_spread_ms(records, hw_ids):
    earliest, latest = [], []
    for hw in hw_ids:
        record = records[hw]
        received = record['received_monotonic'] * 1000
        source_age = _source_age(record['sample'], 'global_position_timestamp_ms', hw)
        earliest.append(received - source_age - record['round_trip_ms'])
        latest.append(received - source_age)
    return max(latest) - min(earliest)


async def acquire_capture_samples(deps, targets, timing, *, require_heading):
    """Wait for two useful advancing native epochs within one fixed deadline.

    Repeated HTTP reads do not imply a new PX4 sample.
    """
    ids = [str(d['hw_id']) for d in targets]
    deadline = time.monotonic() + timing.acquisition_sec
    first = first_positions = None
    last_error = HTTPException(409, detail={'code': 'capture_telemetry_unavailable',
        'message': 'Aircraft telemetry did not arrive before the capture deadline. Retry capture.'})
    retry_codes = {'capture_position_stale', 'capture_heading_stale', 'capture_activity_stale',
                   'capture_samples_incoherent', 'capture_position_not_advancing', 'capture_heading_not_advancing'}
    while time.monotonic() < deadline:
        try:
            records = await asyncio.wait_for(deps.get_fleet_rpc_service().read_swarm_samples(targets),
                                             timeout=max(0.001, deadline - time.monotonic()))
            for hw in ids:
                if not (records.get(hw) or {}).get('sample'):
                    reject('capture_position_stale', 'Waiting for native aircraft telemetry. Retry if the link remains unavailable.', hw)
            positions = {hw: validate_position_sample(records[hw], hw, require_heading=hw in require_heading,
                         max_age_ms=timing.max_source_age_ms) for hw in ids}
            spread = sample_spread_ms(records, ids)
            for position in positions.values():
                if spread > timing.max_skew_ms:
                    position['quality'].append(f"Sample spread {spread / 1000:.1f} s")
            if first is None:
                first, first_positions = records, positions
            else:
                for hw in ids:
                    before, after = first[hw]['sample'], records[hw]['sample']
                    for field in ('node_uuid', 'process_boot_id', 'runtime_mode'):
                        if before.get(field) != after.get(field):
                            reject('capture_epoch_changed', 'Aircraft identity or runtime changed during capture. Refresh.', hw)
                    if positions[hw]['position_timestamp_ms'] < first_positions[hw]['position_timestamp_ms']:
                        reject('capture_epoch_changed', 'Native position clock restarted during capture. Refresh.', hw)
                    if positions[hw]['position_timestamp_ms'] == first_positions[hw]['position_timestamp_ms']:
                        reject('capture_position_not_advancing', 'Waiting for advancing native position samples.', hw)
                    if (hw in require_heading and positions[hw]['heading_deg'] is not None and first_positions[hw]['heading_deg'] is not None
                            and positions[hw]['attitude_timestamp_ms'] <= first_positions[hw]['attitude_timestamp_ms']):
                        reject('capture_heading_not_advancing', 'Waiting for advancing native heading samples.', hw)
                return first, first_positions, records, positions
        except asyncio.TimeoutError:
            break
        except HTTPException as exc:
            if not isinstance(exc.detail, dict) or exc.detail.get('code') not in retry_codes:
                raise
            last_error = exc
        remaining = deadline - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(min(CAPTURE_SAMPLE_POLL_SEC, remaining))
    raise last_error


def planned_heights(members):
    by_id = {m['hw_id']: m for m in normalize_topology(members)}
    heights = {}

    def height(hw):
        if hw not in heights:
            parent = by_id[hw]['follow']
            heights[hw] = 0.0 if parent == '0' else height(parent) + by_id[hw]['offset_z']
        return heights[hw]

    return {hw: height(hw) for hw in by_id}


def capture_flight_state(first, second, hw_ids):
    """Classify the complete capture across both native sampling epochs.

    Arming alone is not airborne. A ground arm state may legitimately change
    without moving; ON_GROUND evidence still selects level heights. An airborne
    recommendation requires armed/IN_AIR throughout. Disagreement never chooses
    a default on the operator's behalf; keep/level capture is still usable.
    """
    states = []
    for records in (first, second):
        for hw in hw_ids:
            record = records[hw]
            activity = record['sample'].get('capture_activity')
            if (not isinstance(activity, dict) or activity.get('schema_version') != 1
                    or (_finite(activity.get('valid_for_ms')) or 0) <= observation_age_ms(record)):
                return 'mixed'
            if activity.get('landed_state') == 1:
                states.append('grounded')
            elif activity.get('landed_state') == 2 and activity.get('is_armed') is True:
                states.append('airborne')
            else:
                return 'mixed'
    return states[0] if states and len(set(states)) == 1 else 'mixed'


def captured_assignments(draft, observations, cluster_hw_ids, leader_hw_id, frame, height_mode):
    """Derive an editable candidate from one frozen bundle, preserving other clusters."""
    candidate = [dict(member) for member in draft]
    ids = set(cluster_hw_ids)
    selected = [m for m in candidate if str(m['hw_id']) in ids]
    capture_scope(draft, cluster_hw_ids, leader_hw_id)
    reroot = any(str(m['hw_id']) == leader_hw_id and str(m['follow']) != '0' for m in selected)
    if reroot:
        reroot_members(selected, leader_hw_id)
    for member in selected:
        member.pop('ground_capture', None)
        hw, parent = str(member['hw_id']), str(member['follow'])
        # Changing an existing root's unused frame would invalidate every sibling at Apply.
        if parent != '0' or reroot:
            member['frame'] = frame
        if parent == '0':
            member.update(offset_x=0.0, offset_y=0.0, offset_z=0.0)
            continue
        north = observations[hw]['north_m'] - observations[parent]['north_m']
        east = observations[hw]['east_m'] - observations[parent]['east_m']
        if frame == 'body':
            heading = _finite(observations[parent].get('heading_deg'))
            if heading is None:
                reject('capture_heading_stale', 'Body capture requires a fresh captured heading for every parent.', parent)
            yaw = math.radians(heading)
            x, y = math.cos(yaw) * north + math.sin(yaw) * east, -math.sin(yaw) * north + math.cos(yaw) * east
        else:
            x, y = north, east
        height_field = 'current_up_m' if height_mode == 'current' else 'planned_up_m'
        member.update(offset_x=x, offset_y=y, offset_z=(
            observations[hw][height_field] - observations[parent][height_field]
            if height_mode != 'level' else 0.0))
    normalize_topology(candidate)
    return candidate


def edge_proof(hw, edge):
    """Bind the edge to a native capture, independent of JSON float spelling."""
    auth = build_auth_service()
    if not (auth.settings.api_auth_enabled or auth.settings.dashboard_auth_enabled):
        return ""  # The unauthenticated lab trusts its local station operator.
    payload = {key: edge[key] for key in ("capture_id", "follow", "frame")}
    payload["hw_id"] = str(hw)
    for key in ("north_m", "east_m", "heading_deg"):
        payload[key] = float(edge[key] or 0).hex()
    return auth.derive_scoped_secret("ground-capture-v1", payload)


def verified_ground_edge(row):
    edge = row.get("ground_capture")
    return bool(edge and hmac.compare_digest(edge.get("proof", ""), edge_proof(row["hw_id"], edge)))


def new_capture_ids(before, after):
    previous = {str(row["hw_id"]): row.get("ground_capture") for row in before}
    ids = set()
    for row in after:
        hw = str(row["hw_id"])
        edge = row.get("ground_capture")
        if not edge or previous.get(hw) == edge:
            continue
        if not verified_ground_edge(row):
            reject("capture_unverified", "Ground spacing could not be verified. Refresh capture.", hw)
        ids.add(hw)
    return ids


def _ground_edges(candidate, observations, captured_ids, capture_id):
    # The editor may reverse a captured link or change its frame without
    # taking another sample. Only sign those interpretations of this bundle.
    proofs = {}
    for row in candidate:
        hw, parent = str(row["hw_id"]), str(row["follow"])
        if hw not in captured_ids or parent == "0":
            continue
        for child, source in ((hw, parent), (parent, hw)):
            if child not in captured_ids:
                continue
            own, reference = observations[child], observations[source]
            for frame in ("ned", "body"):
                heading = reference.get("heading_deg") if frame == "body" else 0.0
                if heading is None:
                    continue
                edge = dict(capture_id=capture_id, follow=source, frame=frame,
                            north_m=own["north_m"] - reference["north_m"],
                            east_m=own["east_m"] - reference["east_m"], heading_deg=heading)
                edge["proof"] = edge_proof(child, edge)
                proofs[f"{child}/{source}/{frame}"] = edge["proof"]
                if child == hw and frame == row["frame"]:
                    row["ground_capture"] = edge
    return proofs


async def capture_preview(deps, request):
    try:
        draft = [m.model_dump() for m in request.assignments]
        clusters = resolve_clusters(draft)
        saved = normalize_topology(deps.load_swarm() or [])
        current_revision = topology_revision(saved)
    except (ValueError, TypeError, KeyError) as exc:
        reject('capture_topology_invalid', f'The formation is invalid: {exc}')
    if request.revision != current_revision:
        reject('capture_revision_conflict', 'The saved formation changed. Review it before capturing this draft.')
    draft_ids = {str(m['hw_id']) for m in draft}
    if draft_ids != {m['hw_id'] for m in saved}:
        reject('capture_fleet_changed', 'Capture requires the complete current formation. Review and apply fleet membership changes first.')
    configured_targets(deps, draft_ids)
    cluster = next((c for c in clusters if c['cluster_id'] == request.cluster_id), None)
    if cluster is None:
        reject('capture_cluster_invalid', 'Select a complete draft cluster to capture.')
    leader = request.leader_hw_id or request.cluster_id
    captured_ids, reference_ids = capture_scope(cluster['members'], request.target_hw_ids, leader)
    ids = sorted(set(captured_ids) | set(reference_ids), key=int)
    unchanged_ids = sorted({m['hw_id'] for m in cluster['members']} - set(captured_ids), key=int)
    heights = planned_heights(cluster['members'])
    targets = configured_targets(deps, ids)
    timing = CaptureTiming.from_params(deps.Params)
    links = [dict(row) for row in cluster['members']]
    reroot_members(links, leader)
    parents = {str(row['follow']) for row in links if str(row['hw_id']) in captured_ids}
    required_headings = parents - {'0'} if request.frame == 'body' else set()
    first, first_positions, second, positions = await acquire_capture_samples(
        deps, targets, timing, require_heading=required_headings)
    # One immutable tangent reference for the entire snapshot. It is never
    # written to the mission origin, PX4 home, or the assignment resource.
    reference_position = positions[request.cluster_id]
    reference = (reference_position['latitude'], reference_position['longitude'], reference_position['altitude_msl'])
    observations = {}
    current_heights_reason = None
    for hw in ids:
        position, prior = positions[hw], first_positions[hw]
        height_reason = None
        if abs(position['altitude_msl'] - prior['altitude_msl']) > CAPTURE_MAX_DRIFT_M:
            height_reason = f'H{hw}: Height changed during capture. Let the aircraft settle and Refresh.'
        if current_heights_reason is None and height_reason:
            current_heights_reason = height_reason
        north, east, down = navpy.lla2ned(position['latitude'], position['longitude'], position['altitude_msl'],
                                         *reference, latlon_unit='deg', alt_unit='m', model='wgs84')
        drift = navpy.lla2ned(position['latitude'], position['longitude'], position['altitude_msl'],
                            prior['latitude'], prior['longitude'], prior['altitude_msl'],
                            latlon_unit='deg', alt_unit='m', model='wgs84')
        position['drift_m'] = math.hypot(float(drift[0]), float(drift[1]))
        quality = position['quality']
        quality.extend(q for q in prior['quality'] if q not in quality)
        if position['drift_m'] > CAPTURE_MAX_DRIFT_M:
            quality.append(f"Drift {position['drift_m']:.2f} m")
        heading, old_heading = position['heading_deg'], prior['heading_deg']
        if hw in required_headings and heading is not None and old_heading is not None:
            if abs((heading - old_heading + 180) % 360 - 180) > CAPTURE_MAX_YAW_CHANGE_DEG:
                quality.append("Heading changed")
        observations[hw] = {**position, 'altitude_msl_m': position['altitude_msl'],
            'north_m': float(north), 'east_m': float(east), 'planned_up_m': heights[hw],
            'current_up_m': position['altitude_msl'] - reference[2],
            'received_at_ms': second[hw]['received_at_ms'], 'round_trip_ms': second[hw]['round_trip_ms']}
    if request.height_mode == 'current' and current_heights_reason:
        reject('capture_current_heights_unavailable', current_heights_reason)
    flight_state = capture_flight_state(first, second, ids)
    recommended_height_mode = ('level' if flight_state == 'grounded' else
                               'current' if flight_state == 'airborne' and current_heights_reason is None else None)
    candidate = captured_assignments(draft, observations, captured_ids, leader, request.frame, request.height_mode)
    async with configuration_lock(deps):
        if topology_revision(deps.load_swarm() or []) != current_revision:
            reject('capture_revision_conflict', 'The saved formation changed during capture. Review it before retrying.')
    capture_id = str(uuid.uuid4())
    proofs = _ground_edges(candidate, observations, captured_ids, capture_id) if flight_state == 'grounded' else {}
    return {'capture_id': capture_id, 'ground_proofs': proofs, 'captured_at_ms': int(time.time() * 1000),
            'revision': current_revision, 'cluster_id': leader, 'assignments': candidate,
            'captured_hw_ids': captured_ids, 'reference_hw_ids': reference_ids, 'unchanged_hw_ids': unchanged_ids,
            'headings': {hw: p['heading_deg'] for hw, p in positions.items() if p['heading_deg'] is not None},
            'observations': observations, 'height_mode': request.height_mode,
            'current_heights_available': current_heights_reason is None,
            'current_heights_reason': current_heights_reason,
            'flight_state': flight_state,
            'recommended_height_mode': recommended_height_mode,
            'reference': {'latitude': reference[0], 'longitude': reference[1], 'altitude_msl_m': reference[2]},
            'saved': False, 'commands_sent': False}
