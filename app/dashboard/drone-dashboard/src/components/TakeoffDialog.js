import useConnectionCheck from '../hooks/useConnectionCheck';
import useBriefLossGrace from '../hooks/useBriefLossGrace';
import SwarmHeightAdvisory from './SwarmHeightAdvisory';
import React, { useEffect, useId, useRef, useState } from 'react';
import { ConfirmDialog } from './ui';
import AircraftChoiceRow from './ui/AircraftChoiceRow';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { getBackendURL } from '../config/apiConfig';
import { COMMAND_METADATA_BY_KEY } from '../constants/missionCatalog';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';
import { createCommandIdempotencyKey, isAmbiguousSubmissionTransportFailure } from '../services/droneApiService';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';

const PHASES = { checking: 'Checking', arming: 'Arming', released: 'Taking off', airborne: 'Airborne', aborted: 'Launch cancelled' };
// Human review is advisory, not the command-bound native authorization lease.
// The node rechecks readiness before arming; a sub-second execution lease must
// not make the operator race a flashing button over a field data link.
const REVIEW_STATUS_MAX_AGE_MS = 5000;

// One review and one owned command, shared by every standalone Takeoff entry.
// Native readiness is advisory here; node admission is repeated at execution.
export default function TakeoffDialog({ open, command, aircraft = [], heightAdvisory, advisoryReceivedAtMs, beforeSubmit, onAccepted, onClose }) {
  if (!open || !command) return null;
  return <TakeoffReview key={command.idempotency_key || command.uiMeta?.reviewKey || 'takeoff-review'}
    command={command} aircraft={aircraft} heightAdvisory={heightAdvisory} advisoryReceivedAtMs={advisoryReceivedAtMs} beforeSubmit={beforeSubmit} onAccepted={onAccepted} onClose={onClose} />;
}

function TakeoffReview({ command, aircraft, heightAdvisory, advisoryReceivedAtMs, beforeSubmit, onAccepted, onClose }) {
  // The initiating page defines the review boundary, not the entire fleet.
  const [roster] = useState(() => [...command.target_drone_ids].map(String));
  const [pendingKey] = useState(() => `mds-takeoff:${getBackendURL()}:${[...command.target_drone_ids].map(String).sort().join(',')}`);
  const [restored] = useState(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(pendingKey));
      return saved?.mission_type === 10 && typeof saved.idempotency_key === 'string'
        && Array.isArray(saved.target_drone_ids) && saved.target_drone_ids.length > 0
        && saved.target_drone_ids.every((id) => roster.includes(String(id))) ? saved : null;
    } catch (_) { return null; }
  });
  const [intent] = useState(() => restored || ({ ...command, target_drone_ids: [...command.target_drone_ids].map(String),
    idempotency_key: command.idempotency_key || createCommandIdempotencyKey() }));
  const [height, setHeight] = useState(intent.takeoff_altitude ?? 10);
  const [targets, setTargets] = useState(() => intent.target_drone_ids.map(String));
  const [waitForAll, setWaitForAll] = useState(intent.takeoff_mode !== 'independent');
  const [readiness, setReadiness] = useState(null);
  const [submitted, setSubmitted] = useState(null);
  const [snapshot, setSnapshot] = useState(null);
  const [coordination, setCoordination] = useState(null);
  const [executionDetails, setExecutionDetails] = useState({});
  const [acknowledgments, setAcknowledgments] = useState({});
  const [busy, setBusy] = useState(false);
  const [checkingReceipt, setCheckingReceipt] = useState(false);
  const [uncertain, setUncertain] = useState(Boolean(restored));
  const [attemptStarted, setAttemptStarted] = useState(Boolean(restored));
  const [error, setError] = useState('');
  const submitLock = useRef(false);
  const mounted = useRef(true);
  const callbacksRef = useRef(null);
  const launchModeId = useId();
  const submittedPayload = useRef(restored);
  const attemptKey = useRef(intent.idempotency_key);
  const { commandLifecycleCallbacks } = useCommandActivity();
  callbacksRef.current = commandLifecycleCallbacks;
  const multiple = targets.length > 1;
  const coordinated = multiple && waitForAll;
  const validHeight = String(height).trim() !== '' && Number.isFinite(Number(height)) && Number(height) > 0;
  const rows = roster.map((id) => {
    const selected = targets.includes(id);
    const native = readiness?.targets?.find((row) => String(row.hw_id) === id);
    const member = aircraft.find((row) => String(row.hw_id ?? row.hw_ID) === id);
    const name = member?.callsign || member?.name || `Aircraft ${id}`;
    const unsupported = native?.status === 'ready' && coordinated && native.coordinated_takeoff_supported !== true;
    return { id, name, selected, status: unsupported ? 'blocked' : native?.status || 'checking',
      reason: unsupported ? 'Software update required for coordinated takeoff' : native?.reason };
  });
  const { value: displayRows, retained: holdingRows } = useBriefLossGrace(rows,
    rows.some(row => ['unavailable', 'checking'].includes(row.status)) && !rows.some(row => row.status === 'blocked'),
    JSON.stringify([roster, targets, waitForAll]));
  const ready = targets.length > 0 && rows.filter((row) => row.selected).every((row) => row.status === 'ready');
  const inProgress = Boolean(attemptStarted || submitted || uncertain);
  const selectedRows = rows.filter(row => row.selected);
  const canCheckConnection = !inProgress && validHeight && !ready && selectedRows.length > 0
    && selectedRows.every(row => ['ready', 'unavailable', 'checking'].includes(row.status));
  const connection = useConnectionCheck(canCheckConnection, JSON.stringify([targets, waitForAll]));
  const checkLabel = connection.state === 'checking' ? 'Checking connection…'
    : connection.state === 'expired' ? 'Check again'
      : canCheckConnection && !(holdingRows && displayRows.filter(row => row.selected).every(row => row.status === 'ready'))
        ? 'Check connection' : null;
  const phase = coordination?.phase;
  // An abort is a decision, not proof that motor/flight cleanup finished.
  const terminal = snapshot?.isTerminal === true;
  const canCancel = submitted?.command_id && coordinated && ['checking', 'arming'].includes(phase) && !terminal;

  const selectTargets = (next) => {
    if (inProgress || submitLock.current) return;
    setTargets(roster.filter((id) => next.includes(id)));
    setReadiness(null);
    setError('');
  };

  const rememberPending = (payload) => {
    try {
      if (payload) sessionStorage.setItem(pendingKey, JSON.stringify(payload));
      else sessionStorage.removeItem(pendingKey);
    } catch (_) { /* The server's command journal remains authoritative. */ }
  };
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    if (inProgress || targets.length === 0) return undefined;
    let live = true, timer, expiry;
    const poll = async () => {
      try {
        const requestedAt = Date.now();
        const query = targets.map((id) => `target_drone_ids=${encodeURIComponent(id)}`).join('&');
        const { data } = await fetchGcsResource(`/api/v1/commands/takeoff-readiness?${query}`);
        const roundTrip = Date.now() - requestedAt;
        // The server's native probe may take longer than the lease sampled at
        // its end. Subtract transport, not that already-accounted probe time.
        const processing = Number(data?.server_processing_ms ?? 0);
        const transport = Number.isFinite(processing) && processing >= 0 && processing <= roundTrip + 20
          ? Math.max(0, roundTrip - processing) : roundTrip;
        // Preserve blocked reasons. Review status has a separate bounded
        // display lifetime; it never extends a node's execution authority.
        const reviewedRows = (data?.targets || []).filter((row) => targets.includes(String(row.hw_id)))
          .map((row) => {
            const remaining = REVIEW_STATUS_MAX_AGE_MS - transport;
            return row.status === 'ready' && !(Number.isFinite(remaining) && remaining > 0)
              ? { ...row, status: 'checking', reason: undefined }
              : { ...row, remaining };
          });
        const leases = reviewedRows.filter((row) => row.status === 'ready').map((row) => row.remaining);
        if (live) {
          clearTimeout(expiry);
          setReadiness({ targets: reviewedRows });
          if (leases.length) expiry = setTimeout(() => live && setReadiness((previous) => previous && ({
            targets: previous.targets.map((row) => row.status === 'ready'
              ? { ...row, status: 'checking', reason: undefined } : row),
          })), Math.min(...leases));
        }
      } catch (_) { if (live) setReadiness(null); }
      finally { if (live) timer = setTimeout(poll, 1500); }
    };
    poll();
    return () => { live = false; clearTimeout(timer); clearTimeout(expiry); };
  }, [inProgress, targets]);

  const receive = (event, monitor, raw) => {
    callbacksRef.current?.[event]?.(monitor, raw);
    if (!mounted.current) return;
    setSnapshot(monitor);
    if (raw?.acks?.details) setAcknowledgments(raw.acks.details);
    if (raw?.executions?.details) setExecutionDetails(raw.executions.details);
    const next = raw?.coordinated_takeoff || raw?.params?.coordinated_takeoff;
    if (next) setCoordination(next);
  };
  const lifecycle = Object.fromEntries(['onSubmissionTracked', 'onStatusUpdate', 'onTrackingComplete',
    'onTrackingUnavailable', 'onLateEvidence'].map((event) => [event, (monitor, raw) => receive(event, monitor, raw)]));

  const submit = async () => {
    if (submitLock.current || (!uncertain && (!validHeight || !ready || inProgress))) return;
    submitLock.current = true;
    setBusy(true); setCheckingReceipt(uncertain); setAttemptStarted(true); setError('');
    try {
      if (uncertain) {
        const { data } = await fetchGcsResource('/api/v1/commands/lookup', { params: { idempotency_key: submittedPayload.current.idempotency_key } });
        const response = trackCommandReceipt(submittedPayload.current, data, lifecycle);
        rememberPending(null);
        if (mounted.current) { setSubmitted(response); setUncertain(false); }
        try { onAccepted?.(submittedPayload.current, response); } catch (_) { /* bookkeeping cannot invalidate a confirmed receipt */ }
        return;
      }
      const payload = { ...intent, idempotency_key: attemptKey.current,
        target_drone_ids: [...targets], takeoff_altitude: Number(height),
        uiMeta: { ...intent.uiMeta, targetLabel: `${targets.length} aircraft`,
          targetDescriptor: targets.map((id) => rows.find((row) => row.id === id).name).join(', ') } };
      delete payload.takeoff_mode;
      if (multiple) payload.takeoff_mode = coordinated ? 'coordinated' : 'independent';
      submittedPayload.current = payload;
      rememberPending(payload);
      await beforeSubmit?.(payload);
      const response = await submitCommandWithLifecycleFeedback(payload, {
        ...lifecycle,
        onReceiptChecking: () => { if (mounted.current) setCheckingReceipt(true); },
      });
      rememberPending(null);
      if (mounted.current) setSubmitted(response);
      try { onAccepted?.(payload, response); } catch (_) { /* bookkeeping cannot invalidate a confirmed receipt */ }
    } catch (exc) {
      if (isAmbiguousSubmissionTransportFailure(exc)) {
        if (mounted.current) { setUncertain(true); setError(''); }
      } else if (uncertain) {
        if (mounted.current) setError('Receipt still unavailable.');
      } else {
        rememberPending(null);
        submittedPayload.current = null;
        attemptKey.current = createCommandIdempotencyKey();
        if (mounted.current) { setAttemptStarted(false); setError(exc?.response?.data?.detail?.message || exc?.response?.data?.detail || exc?.message || 'Takeoff unavailable'); }
      }
    } finally {
      submitLock.current = false;
      if (mounted.current) { setBusy(false); setCheckingReceipt(false); }
    }
  };
  const cancelLaunch = async () => {
    if (!canCancel || submitLock.current) return;
    submitLock.current = true; setBusy(true); setError('');
    try {
      const { data } = await postGcsResource(`/api/v1/commands/${encodeURIComponent(submitted.command_id)}/cancel-launch`, {});
      if (mounted.current && data?.coordinated_takeoff) setCoordination(data.coordinated_takeoff);
    } catch (exc) {
      if (mounted.current) setError(exc?.response?.status === 409
        ? 'Takeoff already released. Use Hold or the radio.' : 'Cancellation unconfirmed. Check aircraft status.');
    } finally { submitLock.current = false; if (mounted.current) setBusy(false); }
  };
  const finalState = (id) => executionDetails[id]?.action_result?.final_vehicle_state;
  const allDisarmed = targets.every((id) => finalState(id)?.armed === false);
  const allRejected = terminal && targets.length > 0 && !coordination?.release_at_unix_ms
    && targets.every(id => acknowledgments[id]?.delivery_state === 'rejected');
  const progress = allRejected ? 'Takeoff not started'
    : phase === 'aborted' ? (!terminal ? 'Cancelling' : allDisarmed ? 'Launch cancelled' : 'Check aircraft')
    : PHASES[phase] || (checkingReceipt ? 'Checking receipt' : uncertain ? 'Receipt unconfirmed' : busy ? 'Sending'
    : terminal ? (snapshot?.outcome === 'completed' ? 'Airborne' : snapshot?.progress?.label || 'Check aircraft')
      : ['executing', 'finishing'].includes(snapshot?.progress?.stage) ? 'Taking off' : 'Checking');
  const progressCount = phase === 'arming' ? ` ${coordination.armed_count ?? 0}/${coordination.total ?? targets.length}` : '';

  return <ConfirmDialog open appearance="console" title="Takeoff"
    confirmLabel={uncertain ? 'Check command' : !inProgress ? (checkLabel || `Arm & take off · ${targets.length} aircraft`) : terminal ? 'Done' : canCancel ? 'Cancel launch' : progress}
    confirmDisabled={(!inProgress && ((!ready && !canCheckConnection) || !validHeight)) || (inProgress && !uncertain && !terminal && !canCancel)} busy={busy} busyLabel={checkingReceipt ? 'Checking receipt…' : attemptStarted && !submitted ? 'Sending…' : undefined} allowDismissWhileBusy
    cancelLabel={inProgress ? 'Close' : 'Cancel'} onCancel={onClose}
    onConfirm={canCheckConnection ? connection.start : inProgress && !uncertain ? (canCancel ? cancelLaunch : onClose) : submit}
    message={<div className="takeoff-review">
      {!inProgress ? <>
        <label className="takeoff-review__height">Takeoff height <span><input aria-label="Takeoff height" type="number" min="0.1" step="1"
          value={height} onChange={(event) => setHeight(event.target.value)} disabled={busy} /> m</span></label>
        {!validHeight && <p role="alert">Enter a positive height.</p>}
      </> : <><div className="takeoff-review__progress" role="status">{progress}{progressCount}</div>
        <div className="takeoff-review__summary">{height} m · {multiple ? (waitForAll ? 'All armed first' : 'Independent') : 'Single aircraft'}</div></>}
      {!inProgress && <SwarmHeightAdvisory warning={heightAdvisory} targetIds={targets} aircraft={aircraft} receivedAtMs={advisoryReceivedAtMs} />}
      <div className="takeoff-review__selection">
        <span aria-live="polite">Aircraft · {targets.length} of {roster.length}</span>
        {!inProgress && roster.length > 1 && <div className="takeoff-review__bulk">
          <button type="button" disabled={busy || targets.length === roster.length} onClick={() => selectTargets(roster)}>Select all</button>
          <button type="button" disabled={busy || !targets.length} onClick={() => selectTargets([])}>Clear</button>
        </div>}
      </div>
      <ul className="takeoff-review__aircraft" aria-label="Takeoff aircraft">
        {displayRows.map((displayRow) => {
          const rawRow = rows.find(current => current.id === displayRow.id);
          const row = { ...displayRow, selected: rawRow.selected, px4Report: rawRow.px4Report };
          const execution = coordination?.targets?.[row.id];
          const final = finalState(row.id);
          const recoveryState = final?.armed === false ? 'disarmed'
            : final?.outcome === 'held' ? 'hold_confirmed' : terminal ? 'recovery_unconfirmed' : 'checking_aircraft';
          const ack = acknowledgments[row.id];
          const rejected = ack?.delivery_state === 'rejected';
          const updateMission = `mission: ${COMMAND_METADATA_BY_KEY.UPDATE_CODE.value} (`;
          const rejectionReason = ack?.error_code === 'E203' && ack.error_detail?.includes(updateMission)
            ? 'Software update still running' : ack?.message;
          const status = !row.selected ? 'excluded' : inProgress
            ? (rejected ? 'rejected' : phase === 'aborted' ? recoveryState : execution?.state || 'checking') : row.status;
          const label = !row.selected ? 'Not included' : inProgress ? (status.replaceAll('_', ' ')) : { ready: 'Ready', blocked: 'Blocked', checking: 'Checking', unavailable: 'Unavailable' }[status] || 'Checking';
          const reason = row.selected && (inProgress ? (rejected ? rejectionReason : execution?.reason) : row.reason);
          return <li key={row.id} className={`takeoff-review__aircraft--${status}`}>
            <AircraftChoiceRow id={row.id} name={row.name} detail={`H${row.id}`} checked={row.selected}
              className="takeoff-review__member" disabled={inProgress || busy}
              onChange={include => selectTargets(include ? [...targets, row.id] : targets.filter(id => id !== row.id))} />
            <span><b>{label}</b>{reason && status !== 'ready' && <small>{reason}</small>}</span></li>;
        })}
      </ul>
      {!inProgress && <fieldset className="takeoff-review__launch" aria-describedby={`${launchModeId}-help`}>
        <legend>Launch mode</legend>
        {multiple ? <>
          <div className="takeoff-review__modes">
            <label><input type="radio" name={launchModeId} checked={waitForAll} disabled={busy}
              onChange={() => { if (!submitLock.current) setWaitForAll(true); }} />All armed first</label>
            <label><input type="radio" name={launchModeId} checked={!waitForAll} disabled={busy}
              onChange={() => { if (!submitLock.current) setWaitForAll(false); }} />Independent</label>
          </div>
          <p id={`${launchModeId}-help`}>{waitForAll ? 'Launch after all selected aircraft confirm armed on the ground.' : 'Aircraft launch without waiting for one another to arm.'}</p>
        </> : <p id={`${launchModeId}-help`}>{targets.length ? 'Single aircraft' : 'Select aircraft'}</p>}
      </fieldset>}
      {coordination?.reason && coordination.reason !== progress && <p role="status">{coordination.reason}</p>}
      {error && <p role="alert">{typeof error === 'string' ? error : 'Takeoff unavailable. Check aircraft status.'}</p>}
    </div>} />;
}
