import { aircraftLabels } from './aircraftName';
import { normalizeComparableId } from './missionIdentityUtils';

// Human labels are separate from the stable ned/body storage/API contract.
export const formationReferenceLabel = (frame) => frame === 'body' ? 'Leader-relative' : 'Geographic';

const nameOf = (aircraft) => String(aircraft.callsign || '').trim() || String(aircraft.alias || '').trim();

export function aircraftIdentity(aircraft) {
  const hw = normalizeComparableId(aircraft.hw_id);
  const pos = normalizeComparableId(aircraft.pos_id);
  return [hw && `H${hw}`, pos && `P${pos}`].filter(Boolean).join(' · ');
}

export function buildAircraftLabels(aircraft, showIds = false) {
  const labels = showIds ? [] : aircraftLabels(aircraft);
  return Object.fromEntries(aircraft.map((entry, index) => [
    String(entry.hw_id), showIds ? [nameOf(entry), aircraftIdentity(entry)].filter(Boolean).join(' · ')
      : labels[index],
  ]));
}

/** Presentation only: never quantize the underlying draft or API payload. */
export function formatFormationDistance(value) {
  if (value === '' || value == null || !Number.isFinite(Number(value))) return value ?? '';
  const n = Number(value), magnitude = Math.abs(n);
  const digits = magnitude < 10 ? 2 : magnitude < 1000 ? 1 : 0;
  return String(Number(n.toFixed(digits)) || 0);
}
