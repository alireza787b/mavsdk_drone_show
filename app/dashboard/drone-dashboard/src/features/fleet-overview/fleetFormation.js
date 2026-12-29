import { getDroneReferenceNowMs } from '../../utilities/droneRuntimeStatus';
import { normalizeComparableId } from '../../utilities/missionIdentityUtils';
import { TOP_LEADER_FOLLOW_VALUE } from '../../utilities/swarmDesignUtils';
import { spacingObservations } from '../../utilities/swarmSpacing';

export const ALL_CLUSTERS = 'all';

export function getFormationClusters(groups, byHardware) {
  return groups.filter((group) => group.type === 'cluster').map((group) => {
    const childrenById = new Map(group.drones.map((row) => [row.hw_id, []]));
    group.drones.forEach((row) => childrenById.get(row.follow)?.push(row.hw_id));
    const byId = new Map(group.drones.map((row) => [row.hw_id, row]));
    const ordered = [];
    const visited = new Set();
    const visit = (id) => {
      if (visited.has(id) || !byId.has(id)) return;
      visited.add(id);
      ordered.push(byId.get(id));
      childrenById.get(id).forEach(visit);
    };
    visit(group.leaderId);
    return { ...group, label: `${byHardware?.get(group.leaderId)?.label || `H${group.leaderId}`} cluster`, drones: ordered };
  });
}

export function getFleetMenuMembers(aircraft, assignments) {
  const saved = new Map(assignments.map((row) => [normalizeComparableId(row.hw_id), row]));
  return aircraft.map((item) => {
    const assignment = saved.get(item.id);
    return { ...assignment, hw_id: item.id, pos_id: item.identity.posId, follow: assignment?.follow ?? null, callsign: item.identity.alias?.value };
  });
}

export function fleetFormationRole(id, follow, parentName) {
  if (follow == null) return '';
  return String(follow) === TOP_LEADER_FOLLOW_VALUE ? '★ Leader' : `Follows ${parentName || `H${follow}`}`;
}

export function getFleetSpacing(group, assignments, byId, nowMs, receivedAtMs) {
  if (!group || !Number.isFinite(receivedAtMs) || receivedAtMs <= 0) return new Map();
  const scoped = new Set(group.drones.map((row) => row.hw_id));
  const members = assignments.filter((row) => scoped.has(row.hw_id)).map((row) => {
    const item = byId.get(row.hw_id);
    const raw = item?.raw;
    const attitudeTime = Number(raw?.attitude_timestamp_ms);
    return {
      ...row,
      available: item?.current === true && item.position.current,
      position_lat: raw?.position_lat,
      position_alt: item?.altitude?.trustedForMap ? item.altitude.value : null,
      position_long: raw?.position_long,
      global_position_valid: raw?.global_position_valid,
      global_position_age_ms: raw?.global_position_age_ms,
      yaw: raw?.yaw,
      // Put server timestamps on the receipt clock used for cache aging.
      attitude_timestamp_ms: attitudeTime > 0 ? receivedAtMs + attitudeTime - getDroneReferenceNowMs(raw, receivedAtMs) : null,
    };
  });
  return spacingObservations(members, Math.max(nowMs, receivedAtMs), receivedAtMs);
}
