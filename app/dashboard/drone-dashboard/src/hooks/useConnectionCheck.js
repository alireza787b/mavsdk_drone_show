import { useEffect, useState } from 'react';

// Observe the existing status feed. A check never holds an action to send later.
const CHECK_WINDOW_MS = 6000;

export default function useConnectionCheck(unavailable, scope, refresh) {
  const [check, setCheck] = useState(null);
  const state = unavailable && check?.scope === scope ? check.state : null;
  useEffect(() => {
    if (!state) {
      if (check) setCheck(null);
      return undefined;
    }
    if (state !== 'checking') return undefined;
    // The shared field feed coalesces refreshes. Other views already poll.
    refresh?.();
    const retry = refresh && setTimeout(refresh, CHECK_WINDOW_MS / 2);
    const deadline = setTimeout(() => setCheck({ scope, state: 'expired' }), CHECK_WINDOW_MS);
    return () => { clearTimeout(retry); clearTimeout(deadline); };
  }, [check, state, scope, refresh]);

  return {
    state,
    start() {
      if (unavailable && state !== 'checking') setCheck({ scope, state: 'checking' });
    },
  };
}
