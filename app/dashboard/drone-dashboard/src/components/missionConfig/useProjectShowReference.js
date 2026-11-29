import { useEffect, useState } from 'react';
import useComputeOrigin from '../../hooks/useComputeOrigin';
import { fetchGcsResource, GCS_ROUTE_KEYS } from '../../services/gcsApiService';
import { candidateMatchesDrone } from '../../utilities/originReference';

function referenceProblem(candidate, row) {
  if (!candidate) return '';
  if (!row || !candidateMatchesDrone(candidate, row.hw_id)) return 'Aircraft selection changed. Refresh the reference.';
  if (candidate.reference.pos_id !== row.pos_id) {
    return `H${row.hw_id} is assigned to P${candidate.reference.pos_id} on the station and P${row.pos_id} here.`;
  }
  const { lat, lon, alt, source } = candidate.origin;
  const { position_timestamp_ms: timestamp, position_age_ms: age } = candidate.reference;
  const limit = candidate.reference_max_age_ms;
  if (![lat, lon, alt, candidate.intended_offset?.north_m, candidate.intended_offset?.east_m].every(Number.isFinite)
    || Math.abs(lat) > 90 || Math.abs(lon) > 180 || source !== 'drone_global_position_msl'
    || !Number.isSafeInteger(timestamp) || timestamp <= 0 || timestamp > 8640000000000000
    || !Number.isSafeInteger(limit) || limit <= 0 || !Number.isSafeInteger(age) || age < 0 || age > limit) {
    return 'Station reference incomplete. Refresh the reference.';
  }
  return '';
}

export function savedShowOrigin(origin, candidate) {
  const { lat, lon, alt, source } = candidate.origin;
  const { hw_id, pos_id, position_timestamp_ms } = candidate.reference;
  const result = { ...origin, version: 2, lat, lon, alt, alt_source: source,
    reference_hw_id: Number(hw_id), reference_pos_id: pos_id, reference_position_timestamp_ms: position_timestamp_ms };
  delete result.timestamp; // Belongs to the previous origin. The project records its own save time.
  return result;
}

export default function useProjectShowReference({ active, fleet, mode, revision }) {
  const [catalog, setCatalog] = useState(null);
  const [hwId, setHwId] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [notice, setNotice] = useState('');
  const { origin: candidate, computeOrigin, resetOrigin, loading, error } = useComputeOrigin();

  useEffect(() => {
    if (!active) return undefined;
    const request = new AbortController();
    setCatalog(null);
    setNotice('');
    fetchGcsResource(GCS_ROUTE_KEYS.originShowSlots, { signal: request.signal })
      .then(({ data }) => {
        if (request.signal.aborted) return;
        if (!Array.isArray(data?.position_ids)) throw new Error('Invalid station show');
        setCatalog({ ...data, slots: new Set(data.position_ids), revision, refresh });
      })
      .catch(() => {
        if (!request.signal.aborted) setCatalog({ error: 'Station show unavailable.', revision, refresh });
      });
    return () => request.abort();
  }, [active, mode, revision, refresh]);

  const current = active && catalog?.revision === revision && catalog?.refresh === refresh ? catalog : null;
  const rows = current?.slots && current.mode === mode ? fleet.filter(row => current.slots.has(row.pos_id)) : [];
  const selected = rows.find(row => String(row.hw_id) === hwId);
  const slot = selected?.pos_id;
  const hardware = selected && hwId;

  useEffect(() => {
    setNotice('');
    if (hardware) computeOrigin({ hw_id: hardware, station_show_mode: mode });
    else resetOrigin();
    return resetOrigin;
  }, [computeOrigin, resetOrigin, hardware, slot, mode, revision, refresh]);

  const problem = referenceProblem(candidate, selected);
  const preview = selected && !problem ? candidate : null;
  async function verify() {
    if (!preview) return false;
    const started = performance.now();
    const updated = await computeOrigin({ hw_id: hwId, station_show_mode: mode });
    if (!updated || referenceProblem(updated, selected)) return false;
    // Use the station's clock and configured freshness policy. Include the full
    // round trip so a delayed response cannot extend a reviewed fix's lifetime.
    const latest = updated.reference;
    const age = latest.position_timestamp_ms - preview.reference.position_timestamp_ms
      + latest.position_age_ms + (performance.now() - started);
    if (latest.position_timestamp_ms < preview.reference.position_timestamp_ms || age > updated.reference_max_age_ms
        || updated.intended_offset.north_m !== preview.intended_offset.north_m
        || updated.intended_offset.east_m !== preview.intended_offset.east_m) {
      setNotice('Reference changed. Review the new coordinates.');
      return false;
    }
    return true;
  }

  let status = '';
  if (active) {
    if (!current) status = 'Reading station show…';
    else if (current.error) status = current.error;
    else if (current.mode !== mode) status = 'The station show uses a different operating mode.';
    else if (!current.slots.size) status = 'No station show with launch positions is loaded.';
    else if (!rows.length) status = 'No project aircraft has a slot in the station show.';
    else if (loading) status = 'Reading aircraft position…';
    else status = error || problem || notice;
  }
  return { rows, hwId: selected ? hwId : '', select: setHwId, preview, status, loading, verify,
    refresh: () => setRefresh(value => value + 1) };
}
