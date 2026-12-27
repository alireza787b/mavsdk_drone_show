import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';
import { getCommandStatus, isAmbiguousSubmissionTransportFailure } from '../services/droneApiService';
import { buildLifecycleSnapshotFromStatus, submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';
import TakeoffProgress, { takeoffProgress } from '../components/TakeoffProgress';
import useObservationClock from './useObservationClock';

function sameScope(payload, response) {
  const ids = payload.target_drone_ids;
  return (response?.idempotency_key == null || response.idempotency_key === payload.idempotency_key)
    && (response?.mission_type == null || response.mission_type === payload.mission_type)
    && (response?.target_drones == null || (Array.isArray(response.target_drones)
      && response.target_drones.length === ids.length && ids.every(id => response.target_drones.includes(id))));
}

function readReceipt(key, roster) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    const payload = saved?.payload || saved;
    if (payload?.mission_type === 10 && typeof payload.idempotency_key === 'string'
      && Array.isArray(payload.target_drone_ids) && payload.target_drone_ids.length
      && new Set(payload.target_drone_ids).size === payload.target_drone_ids.length
      && payload.target_drone_ids.every(id => typeof id === 'string' && /^[1-9]\d*$/.test(id)
        && (!roster || roster.includes(id)))) {
      return { key, payload, commandId: saved.commandId, uncertain: !saved.commandId, restored: true };
    }
  } catch (_) { /* A missing browser cache leaves the shared journal intact. */ }
  return null;
}

function remember(key, payload, commandId) {
  try {
    if (payload) sessionStorage.setItem(key, JSON.stringify({ payload, commandId }));
    else sessionStorage.removeItem(key);
  } catch (_) { /* Storage is optional. */ }
}

function newest(previous, incoming) {
  if (!incoming || (previous?.isTerminal && !incoming.isTerminal)
      || (previous?.isTerminal === incoming.isTerminal && previous?.updatedAtMs > incoming.updatedAtMs)) return previous;
  return incoming;
}

export function useTakeoffOperation({ contextKey, commandMonitors = [], members = [], receivedAtMs, onAccepted, standalone = false, roster }) {
  const { commandLifecycleCallbacks } = useCommandActivity();
  const key = standalone ? contextKey : 'mds-swarm-takeoff:' + contextKey;
  const [state, setState] = useState(null);
  const owner = useRef(null);
  const cancelling = useRef(null);
  const contextRoster = roster?.join(',');
  const now = useObservationClock();
  const job = state?.key === key ? state : null;
  const current = item => item && owner.current === item;
  const patch = (item, updates) => {
    if (current(item)) setState(prev => prev && { ...prev, ...updates });
  };

  useLayoutEffect(() => {
    const saved = contextKey ? readReceipt(key, contextRoster?.split(',')) : null;
    owner.current = saved;
    setState(saved);
    return () => { owner.current = null; };
  }, [contextKey, key, contextRoster]);

  const supersede = () => {
    owner.current = null;
    setState(null);
    remember(key, null);
  };
  // An override can stop unsent work. Once posted, the launch still needs a receipt
  // and a cancellation path even if the override fails.
  const stopPreparation = () => {
    if (owner.current?.preparing) supersede();
  };
  const shared = job?.commandId && commandMonitors.find(m => m.commandId === job.commandId
    && sameScope(job.payload, { mission_type: m.missionType, target_drones: m.targetDrones }));
  const observed = newest(job?.snapshot, shared);
  const lastReport = useRef(Date.now());
  useEffect(() => { lastReport.current = Date.now(); }, [job?.commandId, observed]);
  const stale = job?.commandId && !observed?.isTerminal && now - lastReport.current > 15000;
  const snapshot = stale ? { ...observed, trackingIssue: true } : observed;
  const info = job && takeoffProgress({ ...job, snapshot }, members, Math.max(0, now - (receivedAtMs || now)));
  const successful = info?.successful;
  const terminal = info?.terminal;
  useEffect(() => {
    if (terminal) {
      remember(key, null);
      if (successful && !standalone) {
        owner.current = null;
        setState(null);
      }
    }
  }, [key, successful, terminal, standalone]);

  const receive = (item, event, monitor, raw) => {
    commandLifecycleCallbacks?.[event]?.(monitor, raw);
    if (!current(item)) return;
    const next = {
      ...monitor,
      coordinatedTakeoff: raw?.coordinated_takeoff || raw?.params?.coordinated_takeoff || monitor.coordinatedTakeoff,
      executionDetails: raw?.executions?.details || monitor.executionDetails,
      ackDetails: raw?.acks?.details || monitor.ackDetails,
    };
    setState(prev => prev && { ...prev, snapshot: newest(prev.snapshot, next) });
  };
  const callbacks = item => Object.fromEntries(['onSubmissionTracked', 'onStatusUpdate', 'onTrackingComplete',
    'onTrackingUnavailable', 'onLateEvidence'].map(event => [event, (monitor, raw) => receive(item, event, monitor, raw)]));

  const checkStatus = async (item, commandId) => {
    patch(item, { pending: 'Checking command', error: null });
    try {
      const status = await getCommandStatus(commandId);
      if (!current(item)) return;
      if (status.command_id !== commandId || status.mission_type !== 10 || !sameScope(item.payload, status)) throw new Error();
      const monitor = buildLifecycleSnapshotFromStatus(status);
      receive(item, 'onStatusUpdate', monitor, status);
    } catch (_) {
      patch(item, { snapshot: { trackingIssue: true } });
    } finally { patch(item, { pending: null }); }
  };

  useEffect(() => {
    const restored = owner.current;
    if (job?.restored && restored === job && restored.commandId) {
      onAccepted?.(restored.payload);
      if (!shared) void checkStatus(restored, restored.commandId);
    }
    // Only reconcile a stored receipt on entry. Activity owns live updates.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.restored, key]);

  const request = async (payload, { beforeSubmit, onSubmitted, accepted } = {}, lookup = false) => {
    if (!contextKey || (lookup ? !job?.uncertain || job.pending : owner.current)) return;
    const item = { key, payload, preparing: !lookup, pending: lookup ? 'Checking receipt' : beforeSubmit ? 'Checking' : 'Sending', uncertain: lookup };
    owner.current = item;
    setState(item);
    onSubmitted?.();
    let posted = false;
    try {
      let response;
      if (lookup) {
        const { data } = await fetchGcsResource('/api/v1/commands/lookup', { params: { idempotency_key: payload.idempotency_key } });
        if (!current(item)) return;
        if (!sameScope(payload, data)) throw new Error();
        response = trackCommandReceipt(payload, data, callbacks(item));
      } else {
        await beforeSubmit?.(payload);
        // A recovery request or scope change during preparation owns the aircraft.
        if (!current(item)) return;
        item.preparing = false;
        posted = true;
        remember(key, payload);
        patch(item, { pending: 'Sending' });
        response = await submitCommandWithLifecycleFeedback(payload, {
          ...callbacks(item), onReceiptChecking: () => patch(item, { pending: 'Checking receipt' }),
        });
      }
      if (!current(item)) return;
      if (!sameScope(payload, response)) {
        patch(item, { uncertain: true, pending: null, error: 'Command targets changed. Check Activity.' });
        return;
      }
      remember(key, payload, response.command_id);
      patch(item, { commandId: response.command_id, pending: null, uncertain: false });
      try { (accepted || onAccepted)?.(payload, response); } catch (_) { /* Receipt is authoritative. */ }
    } catch (exc) {
      if (!current(item)) return;
      if (lookup || (posted && isAmbiguousSubmissionTransportFailure(exc))) {
        patch(item, { uncertain: true, pending: null, error: lookup ? 'Receipt still unavailable.' : null });
      } else {
        remember(key, null);
        const reason = exc?.response?.data?.detail?.message || exc?.response?.data?.detail || exc?.message;
        const failure = typeof reason === 'string' ? reason : 'Review aircraft and try again.';
        if (standalone) owner.current = null;
        setState({ key, payload, failure });
      }
    }
  };

  const cancel = async () => {
    const item = owner.current;
    if (!item || job.pending || !info.canCancel || cancelling.current === item) return;
    cancelling.current = item;
    patch(item, { pending: 'Cancelling', error: null });
    try {
      const { data } = await postGcsResource('/api/v1/commands/' + encodeURIComponent(job.commandId) + '/cancel-launch', {});
      if ((data?.command_id && data.command_id !== job.commandId) || data?.coordinated_takeoff?.phase !== 'aborted') throw new Error();
      patch(item, { cancelled: data.coordinated_takeoff });
    } catch (exc) {
      patch(item, { releaseConflict: exc?.response?.status === 409, error: exc?.response?.status === 409
        ? 'Takeoff already released. Use Hold or the radio.' : 'Cancellation unconfirmed. Check aircraft status.' });
    } finally {
      if (cancelling.current === item) cancelling.current = null;
      patch(item, { pending: null });
    }
  };

  const check = () => job.commandId ? checkStatus(owner.current, job.commandId) : request(job.payload, {}, true);
  const progress = !job || (!standalone && successful) || (standalone && job.failure) ? null
    : <TakeoffProgress info={info} job={{ ...job, snapshot }} onCancel={cancel} onCheck={check}
        compact={!standalone} onClose={!standalone && (terminal || job.failure) ? supersede : null} />;
  return {
    progress, request, supersede, stopPreparation, failure: job?.failure, payload: job?.payload,
    statuses: progress && !job.failure ? Object.fromEntries(info.targets.map(t => [t.id, t.label])) : {},
  };
}
