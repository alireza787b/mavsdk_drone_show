import { relativeToWorld } from './swarmFormationGeometry';
import { freshSwarmPosition, swarmDisplacement } from './swarmOperationModel';

export function currentHeading(member, now) {
  const stamp = member?.attitude_timestamp_ms;
  return Number.isFinite(now) && Number.isFinite(stamp) && stamp > 0 && now >= stamp
    && now - stamp < 5000 && Number.isFinite(member.yaw) ? member.yaw : null;
}

// A plan-relative observation, never the controller's predicted motion setpoint.
function comparison(child, parent, now, elapsed) {
  const origin = freshSwarmPosition(parent, elapsed);
  if (!origin) return { reason: 'Parent position unavailable' };
  const actual = freshSwarmPosition(child, elapsed);
  if (!actual) return { reason: 'Position unavailable' };
  if (!['body', 'ned'].includes(child.frame)
    || ![child.offset_x, child.offset_y].every(Number.isFinite)) return { reason: 'Spacing unavailable' };
  const heading = currentHeading(parent, now);
  if (child.frame === 'body' && heading == null) return { reason: 'Parent heading unavailable' };
  const { north, east } = relativeToWorld(child, heading);
  const longitudeScale = 111195 * Math.cos(origin.lat * Math.PI / 180);
  const lat = origin.lat + north / 111195;
  if (longitudeScale < 1 || Math.abs(lat) > 90) return { reason: 'Outside map range' };
  const lon = ((origin.lon + east / longitudeScale + 540) % 360) - 180;
  const delta = swarmDisplacement(origin, actual);
  const eastM = delta.x - east, northM = -delta.y - north;
  const alt = Number.isFinite(parent.position_alt) && Number.isFinite(child.offset_z)
    ? parent.position_alt + child.offset_z : null;
  const upM = alt !== null && Number.isFinite(child.position_alt) ? child.position_alt - alt : null;
  const ageMs = Math.max(parent.global_position_age_ms + elapsed, child.global_position_age_ms + elapsed,
    child.frame === 'body' ? now - parent.attitude_timestamp_ms : 0);
  return { lat, lon, alt, eastM, northM, upM, ageMs, distanceM: Math.hypot(eastM, northM) };
}

export function spacingObservations(members, observedAtMs, sampleAtMs) {
  const elapsed = Number.isFinite(observedAtMs) && Number.isFinite(sampleAtMs)
    ? Math.max(0, observedAtMs - sampleAtMs) : NaN;
  const byId = new Map(members.map(m => [String(m.hw_id), m]));
  const result = new Map();
  for (const [id, member] of byId) {
    if (member.follow == null || String(member.follow) === '0') continue;
    result.set(id, comparison(member, byId.get(String(member.follow)), observedAtMs, elapsed));
  }
  return result;
}

// Inspecting a relay reveals its upstream path and its immediate dependents.
export function inspectedBranch(members, inspected) {
  const parents = new Map(members.map(m => [String(m.hw_id), String(m.follow)]));
  const result = new Set();
  if (!parents.has(String(inspected))) return result;
  let id = String(inspected);
  while (parents.has(id) && !result.has(id)) {
    result.add(id);
    id = parents.get(id);
  }
  for (const [child, parent] of parents) if (parent === String(inspected)) result.add(child);
  return result;
}
