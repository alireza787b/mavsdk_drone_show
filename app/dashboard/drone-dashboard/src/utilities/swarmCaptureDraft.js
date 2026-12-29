import { swarmReferenceIds } from './swarmCommandScope';
import { relativeToWorld, worldToRelative } from './swarmFormationGeometry';

const finite = (value, field, id) => {
  if (value === null || value === undefined || value === '' || !Number.isFinite(Number(value))) {
    throw new Error(`H${id}: ${field} unavailable. Refresh capture.`);
  }
  return Number(value);
};

export function createSwarmCaptureRequest(model, assignments, revision, clusterId = null, targetHwIds) {
  const targets = targetHwIds === undefined ? null : new Set(targetHwIds.map(String));
  const clusters = model.clusters.filter(item => item.drones.length > 1).map(item => {
    const clusterHwIds = item.drones.map(drone => String(drone.hw_id));
    const selected = targets ? clusterHwIds.filter(id => targets.has(id)) : clusterHwIds;
    const references = swarmReferenceIds(assignments, selected);
    const required = new Set([...selected, ...references]);
    return { clusterId: item.id,
      hwIds: clusterHwIds.filter(id => required.has(id)), clusterHwIds,
      ...(targets ? { targetHwIds: selected } : {}),
      unchangedHwIds: clusterHwIds.filter(id => !selected.includes(id)),
      frame: item.drones.filter(drone => drone.follow !== '0').every(drone => drone.frame === 'body') ? 'body' : 'ned' };
  });
  if (!clusters.length) return null;
  const selected = clusters.find(item => item.clusterId === String(clusterId));
  const knownIds = new Set(assignments.map(row => String(row.hw_id)));
  const missing = targets ? [...targets].filter(id => !knownIds.has(id)) : [];
  return { assignments: assignments.map(row => ({ ...row })), revision, clusters,
    ...(missing.length ? { error: `Selected aircraft ${missing.join(', ')} unavailable. Review To before Capture.` } : {}),
    clusterId: selected?.clusterId || (clusters.length === 1 ? clusters[0].clusterId : null) };
}

/** A leader change can reverse a link. Its endpoints still identify the same spacing. */
export const captureLink = row => [String(row.hw_id), String(row.follow)].sort().join('/');

function applyCaptureEdit(row, edit, headings) {
  if (!edit) return row;
  const direction = String(edit.follow) === String(row.follow) ? 1 : -1;
  const next = { ...row };
  if (edit.offset_x !== undefined) {
    delete next.ground_capture;
    if (direction === 1 && edit.frame === row.frame) {
      next.offset_x = edit.offset_x;
      next.offset_y = edit.offset_y;
    } else {
      const world = relativeToWorld(edit, headings[edit.follow]);
      const rotated = worldToRelative(world, row.frame, headings[row.follow]);
      next.offset_x = direction * rotated.offset_x;
      next.offset_y = direction * rotated.offset_y;
    }
  }
  if (edit.offset_z !== undefined) next.offset_z = direction * edit.offset_z;
  return next;
}

export function applyCaptureEdits(baseline, edits) {
  if (!baseline?.assignments || !edits.length) return baseline;
  const scope = new Set(baseline.hwIds);
  const byLink = new Map(edits.map(edit => [captureLink(edit), edit]));
  return { ...baseline, assignments: baseline.assignments.map(row =>
    scope.has(String(row.hw_id)) && String(row.follow) !== '0'
      ? applyCaptureEdit(row, byLink.get(captureLink(row)), baseline.headings) : row) };
}

export function updateCaptureEdits(edits, row, original, patch) {
  const others = edits.filter(edit => captureLink(edit) !== captureLink(row));
  const next = { ...row, ...patch };
  const horizontal = next.offset_x !== original.offset_x || next.offset_y !== original.offset_y;
  const vertical = next.offset_z !== original.offset_z;
  if (!horizontal && !vertical) return others;
  return [...others, { hw_id: row.hw_id, follow: row.follow, frame: row.frame,
    ...(horizontal && { offset_x: next.offset_x, offset_y: next.offset_y }),
    ...(vertical && { offset_z: next.offset_z }) }];
}

/** Reinterpret one frozen observation bundle. Never fetch telemetry or flatten relay links. */
export function deriveSwarmCaptureDraft(assignments, snapshot, { leaderId, frame, heightMode }) {
  if (!['ned', 'body'].includes(frame) || !['keep', 'level', 'current'].includes(heightMode)) {
    throw new Error('Choose a reference and height option.');
  }
  const observations = snapshot?.observations || {};
  if (heightMode === 'current' && snapshot?.current_heights_available !== true) {
    throw new Error(snapshot?.current_heights_reason || 'Current heights require a settled airborne capture. Refresh capture.');
  }
  const observationIds = Object.keys(observations);
  const ids = snapshot?.captured_hw_ids?.map(String) || observationIds;
  const scope = new Set(ids);
  const leader = String(leaderId);
  if (!observations[leader] || !ids.length || observationIds.length < 2) throw new Error('Choose a captured formation leader.');
  const byId = new Map(assignments.map((entry) => [String(entry.hw_id), entry]));
  const parents = new Map(observationIds.map((id) => [id, String(byId.get(id)?.follow)]));
  // Reverse only the old root-to-new-root path. All other relay branches survive.
  let child = leader;
  let parent = parents.get(child);
  if (parent !== '0' && !scope.has(child)) throw new Error('Changing leader would edit an unselected aircraft.');
  parents.set(child, '0');
  const visited = new Set([child]);
  while (parent !== '0') {
    if (!scope.has(parent)) throw new Error('Changing leader would edit an unselected aircraft.');
    if (visited.has(parent)) throw new Error('Review the complete follow chain before capture.');
    visited.add(parent);
    const next = parents.get(parent);
    parents.set(parent, child);
    child = parent;
    parent = next;
  }
  const headings = Object.fromEntries(observationIds.filter(id => Number.isFinite(observations[id]?.heading_deg))
    .map(id => [id, observations[id].heading_deg]));
  const candidate = assignments.map((entry) => {
    const id = String(entry.hw_id);
    if (!scope.has(id)) return { ...entry };
    const next = { ...entry };
    delete next.ground_capture;
    const follow = parents.get(id);
    if (follow === '0') {
      // Changing an existing root's unused frame would invalidate every sibling at Apply.
      const leaderFrame = String(entry.follow) === '0' ? entry.frame : frame;
      return { ...next, follow, frame: leaderFrame, offset_x: 0, offset_y: 0, offset_z: 0 };
    }
    const own = observations[id];
    const reference = observations[follow];
    if (!reference) throw new Error(`H${id}: followed aircraft was not captured.`);
    const delta = {
      north: finite(own.north_m, 'North position', id) - finite(reference.north_m, 'North position', follow),
      east: finite(own.east_m, 'East position', id) - finite(reference.east_m, 'East position', follow),
      up: heightMode === 'level' ? 0 : heightMode === 'current'
        ? finite(own.current_up_m, 'current height', id) - finite(reference.current_up_m, 'current height', follow)
        : finite(own.planned_up_m, 'planned height', id) - finite(reference.planned_up_m, 'planned height', follow),
    };
    const heading = frame === 'body' ? finite(reference.heading_deg, 'heading', follow) : 0;
    if (snapshot.flight_state === 'grounded' && snapshot.capture_id) {
      next.ground_capture = { capture_id: snapshot.capture_id, follow, frame,
        north_m: delta.north, east_m: delta.east, heading_deg: heading,
        proof: snapshot.ground_proofs?.[`${id}/${follow}/${frame}`] || '' };
    }
    return { ...next, follow, frame, ...worldToRelative(delta, frame, heading) };
  });
  return { assignments: candidate, clusterId: leader, hwIds: ids, headings };
}

export function swarmCaptureError(error) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  const message = detail?.message || error?.message || 'Current positions could not be captured. Refresh when aircraft are ready.';
  return detail?.hw_id && !message.includes(`H${detail.hw_id}`) ? `H${detail.hw_id}: ${message}` : message;
}
