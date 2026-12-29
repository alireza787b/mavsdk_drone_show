import { useEffect, useRef } from 'react';
import useObservationClock from './useObservationClock';

export const OBSERVATION_LOSS_GRACE_MS = 3000;

function observation(prior, value, missing, now) {
  const since = prior?.missingSince ?? now;
  const retained = Boolean(missing && prior?.observed && now - since < OBSERVATION_LOSS_GRACE_MS);
  return {
    value: retained ? prior.value : value, retained,
    observed: !missing || prior?.observed, missingSince: missing ? since : null,
  };
}

// Presentation only: callers keep raw evidence for admission, targets and sample age.
export default function useBriefLossGrace(value, missing, scope) {
  const now = useObservationClock();
  const previous = useRef(null);
  const prior = previous.current?.scope === scope ? previous.current : null;
  const next = observation(prior, value, missing, now);
  useEffect(() => { previous.current = { scope, ...next }; }, [scope, next]);
  return { value: next.value, retained: next.retained };
}

export function useBriefLossGraceByKey(entries, scope) {
  const now = useObservationClock();
  const previous = useRef(null);
  const prior = previous.current?.scope === scope ? previous.current?.rows : null;
  const rows = new Map(entries.map(({ key, value, missing }) => [
    key, observation(prior?.get(key), value, missing, now),
  ]));
  useEffect(() => { previous.current = { scope, rows }; });
  return rows;
}
