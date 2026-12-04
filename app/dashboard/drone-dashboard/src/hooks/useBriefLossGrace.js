import { useEffect, useRef } from 'react';
import useObservationClock from './useObservationClock';

export const OBSERVATION_LOSS_GRACE_MS = 3000;

// Presentation only: callers keep raw evidence for admission, targets and sample age.
export default function useBriefLossGrace(value, missing, scope) {
  const now = useObservationClock();
  const previous = useRef(null);
  const prior = previous.current?.scope === scope ? previous.current : null;
  const since = prior?.missingSince ?? now;
  const retained = Boolean(missing && prior?.observed && now - since < OBSERVATION_LOSS_GRACE_MS);
  const shown = retained ? prior.value : value;
  useEffect(() => {
    previous.current = { scope, value: shown, observed: !missing || prior?.observed, missingSince: missing ? since : null };
  }, [scope, shown, missing, since, prior]);
  return { value: shown, retained };
}
