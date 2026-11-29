import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';

import { buildGcsUrl } from '../../services/gcsApiService';

export const rehearsalEnabled = process.env.REACT_APP_RECONNECT_REHEARSAL === 'true';
export const catalogRehearsalEnabled = rehearsalEnabled && process.env.REACT_APP_CATALOG_REHEARSAL === 'true';
const endpoint = '/api/rehearsal/reconnect';
const Context = createContext(null);
export const useReconnectRehearsal = () => useContext(Context);

async function request(path, options) {
  const response = await fetch(buildGcsUrl(endpoint + path), { cache: 'no-store', ...options });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === 'string' ? body.detail : 'Bench request failed (' + response.status + ')');
  }
  return response.json();
}

export function ReconnectRehearsalProvider({ children }) {
  const [snapshot, setSnapshot] = useState(null);
  const [sourceError, setSourceError] = useState('');
  const [actionError, setActionError] = useState('');
  const [busy, setBusy] = useState(false);
  const session = useRef(null);
  const pending = useRef(false);
  const epoch = useRef(0);
  useEffect(() => {
    const controller = new AbortController();
    session.current = controller;
    let timer;
    const poll = async () => {
      const version = epoch.current;
      try {
        if (!document.hidden && !pending.current) {
          const next = await request('', { signal: controller.signal });
          if (!controller.signal.aborted && version === epoch.current) {
            setSnapshot(next);
            setSourceError('');
          }
        }
      } catch (error) {
        if (!controller.signal.aborted && version === epoch.current) setSourceError(error.message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 600);
      }
    };
    poll();
    return () => { controller.abort(); clearTimeout(timer); session.current = null; };
  }, []);
  const act = useCallback(async (action, fields = {}) => {
    const controller = session.current;
    if (!snapshot || !controller || pending.current) return false;
    pending.current = true;
    epoch.current++;
    setBusy(true);
    setActionError('');
    try {
      const next = await request('/actions', { method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, generation: snapshot.generation, ...fields }) });
      if (controller.signal.aborted) return false;
      setSnapshot(next);
      setSourceError('');
      return true;
    } catch (error) {
      if (!controller.signal.aborted) setActionError(error.message);
      return false;
    } finally {
      pending.current = false;
      if (!controller.signal.aborted) setBusy(false);
    }
  }, [snapshot]);
  const value = useMemo(() => ({ snapshot, sourceError, actionError, busy, act }), [snapshot, sourceError, actionError, busy, act]);
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
