/** Presentation grouping/filtering never owns command membership. */
export function renderedFleetAircraft(aircraft, view) {
  return view === 'map' ? aircraft.filter(item => item.position.current) : aircraft;
}

export function filterFleetAircraft(aircraft, { query = '', filter = 'available', selectedIds = new Set(), matches = () => true } = {}) {
  return aircraft.filter((item) => matches(item.raw, query) && (
    filter === 'all' || (filter === 'available' && item.availability.available)
    || (filter === 'selected' && selectedIds.has(item.id))
    || (filter === 'attention' && item.attention)
    || (filter === 'unavailable' && !item.availability.available)
    || (filter === 'unmapped' && !item.position.current)
    || (filter === 'airborne' && item.flightState === 'Airborne')
  ));
}

export function groupFleetAircraft(aircraft, clusters, enabled) {
  if (!enabled) return [{ id: 'fleet', label: '', aircraft }];
  const remaining = new Map(aircraft.map((item) => [item.id, item]));
  const result = [];
  clusters.forEach((cluster) => {
    const members = [];
    cluster.drones.forEach((row) => {
      const id = String(row.hw_id);
      if (remaining.has(id)) { members.push(remaining.get(id)); remaining.delete(id); }
    });
    if (members.length) result.push({ id: String(cluster.id), label: cluster.label || `Cluster ${cluster.leaderId || cluster.id}`, aircraft: members });
  });
  if (remaining.size) result.push({ id: 'unassigned', label: 'Other aircraft', aircraft: [...remaining.values()] });
  return result;
}

export const DISPLAY_FILTERS = {
  available: 'Available', all: 'All aircraft', selected: 'Command aircraft', attention: 'Needs attention',
  unavailable: 'Unavailable', airborne: 'Airborne', unmapped: 'No current position',
};

// A presentation snapshot for a new tab (including noopener). Never read this
// key when restoring command targets, or subscribe an open map to later edits.
export function displaySnapshotKey(deployment, runtime, operator) {
  return 'mds:fleet-display:v1:' + JSON.stringify([deployment, runtime, operator]);
}

export function publishDisplaySnapshot(key, display) {
  try { localStorage.setItem(key, JSON.stringify(display)); } catch (_) { /* Private storage may be unavailable. */ }
}

export function readDisplaySnapshot(key) {
  const fallback = { filter: 'all', query: '', grouped: false, clusterFocus: 'all', showSpacing: false, showTrajectories: false, selectedIds: [] };
  try {
    const data = JSON.parse(localStorage.getItem(key));
    if (!data || !Object.hasOwn(DISPLAY_FILTERS, data.filter)) return fallback;
    return {
      filter: data.filter, query: typeof data.query === 'string' ? data.query : '',
      grouped: data.grouped === true, clusterFocus: typeof data.clusterFocus === 'string' ? data.clusterFocus : 'all',
      showSpacing: data.showSpacing === true, showTrajectories: data.showTrajectories === true,
      selectedIds: Array.isArray(data.selectedIds) ? data.selectedIds.map(String) : [],
    };
  } catch (_) { return fallback; }
}
