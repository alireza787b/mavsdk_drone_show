import { useRef } from 'react';
import useGcsResourcePolling from './useGcsResourcePolling';
import useBriefLossGrace, { useBriefLossGraceByKey } from './useBriefLossGrace';
import { GCS_ROUTE_KEYS } from '../services/gcsApiService';

// Retain the recorded operation cohort through failed polls. A disconnected
// projection must never replace mission recovery targets with today's selection.
export default function useShowOperation(missionType, runtimeMode) {
  const snapshot = useGcsResourcePolling(`${GCS_ROUTE_KEYS.showOperationStatus}?mission_type=${missionType}`, 2000, runtimeMode);
  const retained = useRef({ mode: runtimeMode, snapshot: null, previous: null });
  if (retained.current.mode !== runtimeMode) {
    retained.current = { mode: runtimeMode, snapshot: null, previous: snapshot };
  }
  if (snapshot.data && snapshot !== retained.current.previous) retained.current.snapshot = snapshot;
  return snapshot.data && snapshot !== retained.current.previous
    ? snapshot : { ...snapshot, data: retained.current.snapshot?.data || null,
      receivedAt: retained.current.snapshot?.receivedAt };
}

export function useShowObservationPresentation(operation, fresh, scope, error) {
  const status = error?.response?.status;
  const missing = !fresh && !(status >= 400 && status < 500 && status !== 408);
  const display = useBriefLossGrace(fresh ? operation : null, missing, scope);
  const aircraft = useBriefLossGraceByKey((operation?.fleet || []).map(row => ({
    key: String(row.hw_id), value: fresh && row.telemetry_fresh ? row : null,
    missing: missing || (fresh && !row.telemetry_fresh),
  })), scope);
  return { retained: Boolean(display.retained && display.value), aircraft };
}
