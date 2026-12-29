import { ActionButton } from './ui/ActionButton';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import PropTypes from 'prop-types';
import { FaArrowRight, FaHome, FaPause } from 'react-icons/fa';
import { ConfirmDialog, StatusBadge } from './ui/OperatorPrimitives';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';

const ROUTE = '/api/v1/swarm/runtime/sequential-return';
const ACTIVE = new Set(['holding', 'dispatching', 'waiting']);
const PENDING_KEY = 'mds:managed-return:pending';
function savedRequest() {
  try {
    const request = JSON.parse(sessionStorage.getItem(PENDING_KEY));
    return request?.idempotency_key && Array.isArray(request.target_drone_ids) && request.target_drone_ids.length
      && request.target_drone_ids.every(id => typeof id === 'string' && /^[1-9]\d*$/.test(id))
      && Number.isFinite(request.delay_sec) && request.delay_sec >= 1 && request.delay_sec <= 300 ? request : null;
  } catch (_) { return null; }
}
function forgetRequest(request) {
  try {
    if (JSON.parse(sessionStorage.getItem(PENDING_KEY))?.idempotency_key === request?.idempotency_key) sessionStorage.removeItem(PENDING_KEY);
  } catch (_) { /* A confirmed receipt remains confirmed. */ }
}
function hasPendingLandingEvidence(job) {
  return job?.state === 'dispatched' && Boolean(job.rtl_results)
    && job.target_drone_ids.some(id => !['landed', 'completed'].includes(job.rtl_results[id]));
}
function returnLabel(job) {
  const targets = job.target_drone_ids.length;
  const landed = job.target_drone_ids.filter(id => job.rtl_results?.[id] === 'landed').length;
  if (job.state === 'dispatched' && landed === targets) return `Landed · ${landed}/${targets}`;
  const noRtlSent = job.rtl_dispatched_count === 0 || (!Object.prototype.hasOwnProperty.call(job, 'rtl_dispatched_count')
    && /No RTL commands sent\b/i.test(String(job.message || '')));
  if (!ACTIVE.has(job.state) && noRtlSent && !job.uncertain_dispatch_hw_id) {
    const delivery = job.hold_confirmation?.delivery_at_stop;
    const unreachable = delivery ? Object.entries(delivery).filter(([, outcome]) => outcome.category === 'offline')
      .map(([id]) => id) : [...String(job.message || '').matchAll(/Drone (\d+): (?:unavailable|unreachable)/g)].map(match => match[1]);
    return `No RTL sent${unreachable.length ? ` · ${unreachable.map(id => `H${id}`).join(', ')} unreachable` : job.state === 'failed' ? ' · Hold unconfirmed' : ` · ${LABELS[job.state] || job.state}`}`;
  }
  if (job.state === 'waiting' && job.next_hw_id) return `Next · H${job.next_hw_id}`;
  if (job.state === 'dispatched' && job.rtl_results && Object.keys(job.rtl_results).length) {
    return Object.values(job.rtl_results).includes('unconfirmed') ? `Check return · ${landed}/${targets} landed`
      : `Return sent · ${landed}/${targets} landed`;
  }
  return LABELS[job.state] || 'Return status unavailable';
}
const LABELS = {
  holding: 'Confirming Hold', dispatching: 'Sending Return', waiting: 'Waiting for next aircraft',
  dispatched: 'RTL commands started', cancelled: 'Queue cancelled',
  interrupted: 'Queue interrupted', failed: 'Return queue stopped',
};
const RTL_LABELS = { landed: 'Landed', completed: 'Return complete', in_progress: 'Return in progress', sent: 'Return sent', unconfirmed: 'Check aircraft' };

export default function SequentialReturnControl({ targetIds, targetNames, compact = false,
  contextKey = '', validateReview = null, buttonLabel = 'Sequential RTL', disabled = false, onReviewImmediateReturn = null,
  toolbarTarget }) {
  const [delay, setDelay] = useState(10);
  const [confirmation, setConfirmation] = useState(null);
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [pollError, setPollError] = useState(false);
  const [notice, setNotice] = useState(null);
  const [showOtherQueue, setShowOtherQueue] = useState(false);
  const observedJob = useRef(null);
  const pendingRequest = useRef(savedRequest());
  const [unconfirmed, setUnconfirmed] = useState(Boolean(pendingRequest.current));
  const submissionLock = useRef(false);
  const pollInitialized = useRef(false);
  const pollFailureSince = useRef(null);
  const acceptJob = useCallback((next, submitted = false) => {
    const previous = observedJob.current;
    if (previous && next && previous.return_id !== next.return_id
      && Number(previous.created_at_ms || 0) > Number(next.created_at_ms || 0)) return false;
    // An incomplete reply cannot erase a known running queue or imply success.
    if ((submitted && !next) || (next && (!next.return_id || !Array.isArray(next.commands) || !Array.isArray(next.target_drone_ids)))
        || (!next && ACTIVE.has(previous?.state))) throw new Error('Return status unavailable');
    if (previous && next && previous.return_id === next.return_id
      && ((!ACTIVE.has(previous.state) && ACTIVE.has(next.state))
        || Number(previous.updated_at_ms || 0) > Number(next.updated_at_ms || 0))) return false;
    if (pendingRequest.current && next?.idempotency_key === pendingRequest.current.idempotency_key) {
      forgetRequest(pendingRequest.current);
      pendingRequest.current = null;
      setUnconfirmed(false);
      setError('');
    }
    const changed = next && (previous?.return_id !== next.return_id || previous?.state !== next.state
      || JSON.stringify(previous?.rtl_results) !== JSON.stringify(next.rtl_results));
    if (next && !ACTIVE.has(next.state) && (submitted || (pollInitialized.current && changed)
        || (!pollInitialized.current && (['failed', 'interrupted'].includes(next.state) || hasPendingLandingEvidence(next))))) {
      setNotice({ id: next.return_id, state: next.state });
    }
    observedJob.current = next;
    pollInitialized.current = true;
    setJob(next);
    return true;
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer;
    const poll = async () => {
      try {
        const request = pendingRequest.current;
        const response = await fetchGcsResource(ROUTE, ...(request ? [{ params: { idempotency_key: request.idempotency_key } }] : []));
        if (request && response.data?.idempotency_key !== request.idempotency_key) throw new Error('Return receipt unavailable');
        if (!stopped) {
          acceptJob(response.data);
          setPollError(false);
          pollFailureSince.current = null;
        }
      } catch (_) {
        if (!stopped) {
          if (pollFailureSince.current === null) pollFailureSince.current = Date.now();
          if (Date.now() - pollFailureSince.current >= 3000) setPollError(true);
        }
      } finally {
        if (!stopped) timer = setTimeout(poll, 1500);
      }
    };
    poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [acceptJob]);

  const awaitingLandings = notice && job?.return_id === notice.id && hasPendingLandingEvidence(job);
  useEffect(() => {
    if (!notice || ['failed', 'interrupted'].includes(notice.state) || awaitingLandings) return undefined;
    const timer = setTimeout(() => setNotice(null), 10000);
    return () => clearTimeout(timer);
  }, [notice, awaitingLandings]);
  const targetScopeKey = targetIds.join(',');
  useEffect(() => { setShowOtherQueue(false); }, [contextKey, targetScopeKey]);

  const active = ACTIVE.has(job?.state);
  const inScope = job?.target_drone_ids?.every((id) => targetIds.includes(String(id)));
  const validJob = Boolean(job?.return_id && Array.isArray(job?.commands) && Array.isArray(job?.target_drone_ids));
  const visible = validJob && (active || Boolean(notice && notice.id === job.return_id));
  const hold = job?.hold_confirmation;
  const validDelay = Number.isFinite(Number(delay)) && Number(delay) >= 1 && Number(delay) <= 300;

  const recover = async () => {
    if (submissionLock.current || !pendingRequest.current) return;
    const request = pendingRequest.current;
    submissionLock.current = true; setBusy(true); setError('');
    try {
      const response = await fetchGcsResource(ROUTE, { params: { idempotency_key: request.idempotency_key } });
      if (!response.data || response.data.idempotency_key !== request.idempotency_key) throw new Error('Unconfirmed');
      if (!acceptJob(response.data, true) && pendingRequest.current) throw new Error('Unconfirmed');
    } catch (_) { if (pendingRequest.current) setError('Unconfirmed · receipt unavailable. Check again; no Return will be resent.'); }
    finally { submissionLock.current = false; setBusy(false); }
  };

  const start = async () => {
    if (submissionLock.current || pendingRequest.current) return;
    const reviewed = confirmation;
    if (!reviewed || !Number.isFinite(reviewed.delay) || reviewed.delay < 1 || reviewed.delay > 300) return;
    setConfirmation(null);
    if (reviewed.targetIds.join(',') !== targetIds.join(',') || reviewed.contextKey !== contextKey) {
      setError('Selection changed. Review the return order again.');
      return;
    }
    const payload = { target_drone_ids: reviewed.targetIds, delay_sec: reviewed.delay };
    submissionLock.current = true;
    setBusy(true);
    setError('');
    try {
      if (validateReview) await validateReview();
      const existing = savedRequest();
      if (existing) { pendingRequest.current = existing; throw new Error('An unconfirmed Return already exists. Check its receipt.'); }
      const request = { ...payload, idempotency_key: `return-${Date.now()}-${Math.random().toString(36).slice(2)}` };
      const serialized = JSON.stringify(request);
      try {
        sessionStorage.setItem(PENDING_KEY, serialized);
        if (sessionStorage.getItem(PENDING_KEY) !== serialized) throw new Error('not saved');
      } catch (_) { throw new Error('Return not sent: this browser cannot save its recovery identity.'); }
      pendingRequest.current = request;
      const response = await postGcsResource(ROUTE, request);
      if (response.data?.idempotency_key && response.data.idempotency_key !== request.idempotency_key) throw new Error('Unconfirmed');
      if (!acceptJob(response.data, true)) {
        if (observedJob.current?.idempotency_key === request.idempotency_key) return;
        throw new Error('Return receipt not current. Check the saved request.');
      }
      if (pendingRequest.current?.idempotency_key === request.idempotency_key) {
        forgetRequest(request);
        pendingRequest.current = null;
        setUnconfirmed(false);
      }
    } catch (exc) {
      const detail = exc?.response?.data?.detail;
      if (exc?.response?.status >= 400 && exc.response.status < 500 && exc.response.status !== 408) {
        forgetRequest(pendingRequest.current);
        pendingRequest.current = null;
      }
      setUnconfirmed(Boolean(pendingRequest.current));
      setError(typeof detail === 'string' ? detail : pendingRequest.current
        ? 'Unconfirmed · check the saved receipt. No Return will be resent.' : exc.message || 'Return not sent.');
    } finally {
      submissionLock.current = false;
      setBusy(false);
    }
  };

  const cancel = async () => {
    if (submissionLock.current) return;
    submissionLock.current = true;
    setBusy(true);
    setError('');
    try {
      const response = await postGcsResource(`${ROUTE}/${job.return_id}/cancel`);
      acceptJob(response.data, true);
    } catch (_) {
      setError('Cancellation not confirmed. Check the connection and retry.');
    } finally {
      submissionLock.current = false;
      setBusy(false);
    }
  };

  const toolbar = <div className="swarm-sequential-return__toolbar">
    {!compact && <label>
      RTL interval
      <span>
        <input type="number" aria-label="Seconds between RTL commands" min="1" max="300"
          step="1" value={delay} disabled={active || busy}
          onChange={(event) => setDelay(event.target.value)} /> s
      </span>
    </label>}
    <ActionButton pendingLabel="Checking…" type="button" className={compact ? 'operator-button operator-button--ghost' : 'swarm-runtime-action warning'}
      disabled={busy || (!unconfirmed && (disabled || active || targetIds.length === 0 || !validDelay))}
      onClick={() => unconfirmed ? recover() : setConfirmation({ targetIds: [...targetIds], targetNames: [...targetNames], delay: Number(delay), contextKey })}>
      <FaHome aria-hidden="true" />
      {unconfirmed ? 'Check return' : compact ? buttonLabel : <span className="swarm-runtime-action__copy"><strong>Sequential RTL</strong>
        <small>RTL in the displayed order, {delay || '—'} s apart</small></span>}
    </ActionButton>
  </div>;
  return (
    <div className="swarm-sequential-return operator-console">
      {toolbarTarget ? createPortal(toolbar, toolbarTarget) : (toolbarTarget === undefined || unconfirmed) && toolbar}
      {busy && <p role="status">{unconfirmed ? 'Checking receipt…' : 'Sending…'}</p>}
      {unconfirmed && !busy && <p role="status">Unconfirmed · saved Return receipt</p>}
      {visible && !inScope && !showOtherQueue && <button type="button" className="operator-button operator-button--ghost"
        onClick={() => setShowOtherQueue(true)}>Return {active ? 'active' : 'stopped'} for other aircraft · Details</button>}
      {job && visible && (inScope || showOtherQueue) && (
        <div className="swarm-sequential-return__status">
          <span role="status"><StatusBadge tone={job.state === 'failed' || job.state === 'interrupted'
            || Object.values(job.rtl_results || {}).includes('unconfirmed') ? 'warning' : 'info'}>
            {returnLabel(job)}
          </StatusBadge></span>
          <details><summary>Return details</summary>
          <span className="swarm-sequential-return__dispatch-count" title={Number.isInteger(job.rtl_dispatched_count)
            ? `${job.rtl_dispatched_count}/${job.target_drone_ids.length} RTL dispatches started`
            : `${job.commands.length}/${job.target_drone_ids.length} RTL commands tracked`}>
            <FaHome aria-hidden="true" />
            <strong>{Number.isInteger(job.rtl_dispatched_count) ? `${job.rtl_dispatched_count}/${job.target_drone_ids.length}` : `${job.commands.length}/${job.target_drone_ids.length}`}</strong>
            <span className="swarm-visually-hidden">{Number.isInteger(job.rtl_dispatched_count)
              ? `${job.rtl_dispatched_count}/${job.target_drone_ids.length} RTL dispatches started`
              : `${job.commands.length}/${job.target_drone_ids.length} RTL commands tracked`}</span>
          </span>
          {job.rtl_results && Object.keys(job.rtl_results).length > 0 && <ul className="swarm-return-evidence" aria-label="Aircraft return status">
            {job.target_drone_ids.map(id => <li key={id}>H{id} · {RTL_LABELS[job.rtl_results[id]] || (active ? 'Queued' : 'Result unavailable')}</li>)}
          </ul>}
          {hold?.delivery_at_stop && <ul className="swarm-return-evidence">{job.target_drone_ids.map(id => <li key={id}>
            H{id} · Hold {hold.delivery_at_stop[id]?.category === 'offline' ? 'unreachable' : hold.delivery_at_stop[id]?.category || 'unknown'} at stop
            {hold.delivery_at_stop[id]?.message && ` · ${hold.delivery_at_stop[id].message}`}
          </li>)}</ul>}
          {job.uncertain_dispatch_hw_id && <span>RTL submission for H{job.uncertain_dispatch_hw_id} is unconfirmed; check its command result.</span>}
          {hold && Array.isArray(hold.pending_at_stop) && <details>
            <summary aria-label={`Hold at queue stop: ${hold.confirmed_at_stop?.length ?? 'Unknown'} confirmed, ${hold.pending_at_stop.length} unconfirmed`}>
              <FaPause aria-hidden="true" /><strong>{hold.confirmed_at_stop?.length ?? '—'}/{(hold.confirmed_at_stop?.length ?? 0) + hold.pending_at_stop.length}</strong>
              <span className="swarm-visually-hidden">Hold at queue stop: {hold.confirmed_at_stop?.length ?? 'Unknown'} confirmed · {hold.pending_at_stop.length} unconfirmed</span>
            </summary>
            {hold.stopped_at_ms && <small>Queue stopped {new Date(hold.stopped_at_ms).toLocaleString()}.</small>}
            {hold.pending_at_stop.length > 0 && <details><summary>Aircraft unconfirmed at stop · {hold.pending_at_stop.length}</summary><ul className="swarm-return-evidence">{hold.pending_at_stop.map(id => <li key={id}>H{id}</li>)}</ul></details>}
            {Array.isArray(hold.pending_now) && <p>Latest Hold receipts: {hold.confirmed_now?.length ?? 'Unknown'} confirmed · {hold.pending_now.length} unconfirmed. Later confirmation does not restart the queue.</p>}
          </details>}
          {['failed', 'cancelled', 'interrupted'].includes(job.state) && <p>{job.message}</p>}
          </details>
          {onReviewImmediateReturn && inScope && (active || ['failed', 'interrupted'].includes(job.state) || job.uncertain_dispatch_hw_id) &&
            <button type="button" className="operator-button operator-button--ghost swarm-sequential-return__review" aria-label={`Review Immediate RTL for current To (${targetIds.length})`} title="Review Immediate RTL for current To" disabled={disabled} onClick={onReviewImmediateReturn}><FaHome aria-hidden="true" /><span aria-hidden="true">Review RTL</span></button>}
          {active && <ActionButton pendingLabel="Cancelling…" type="button" className="operator-button operator-button--ghost" disabled={busy} onClick={cancel}>Cancel remaining</ActionButton>}
          {active && <small>Issued RTL continues.</small>}
          {!active && ['failed', 'interrupted'].includes(job.state) && <button type="button" className="operator-button operator-button--ghost"
            onClick={() => setNotice(null)}>Dismiss notice</button>}
        </div>
      )}
      {pollError && <p role="alert">Return status unavailable. Pending commands may continue on the GCS.</p>}
      {error && <p role="alert">{error}</p>}
      <ConfirmDialog appearance="console" open={Boolean(confirmation)} title="Sequential RTL" confirmLabel="Start return"
        confirmDisabled={!confirmation || !Number.isFinite(confirmation.delay) || confirmation.delay < 1 || confirmation.delay > 300}
        onCancel={() => setConfirmation(null)} onConfirm={start} busy={busy}
        message={confirmation ? (
          <div className="swarm-confirm-summary swarm-confirm-summary--managed-return">
            <div className="swarm-return-flow" aria-label="Confirm Hold, then send RTL in the displayed order">
              <FaPause aria-hidden="true" /> Hold <FaArrowRight aria-hidden="true" /> <FaHome aria-hidden="true" /> RTL
              <span>{confirmation.targetIds.length} aircraft</span>
            </div>
            <label className="swarm-return-field">Interval between aircraft
              <span><input type="number" aria-label="Return interval" min="1" max="300" step="1" value={confirmation.delay}
                onChange={(e) => setConfirmation({ ...confirmation, delay: Number(e.target.value) })} /> s</span>
            </label>
            <div className="swarm-return-order-heading">Return order</div>
            <ol className="swarm-return-order" aria-label="Return order">{confirmation.targetNames.map((name, index) => {
              const timing = index === 0 ? 'first' : `+${index * confirmation.delay} s`;
              return <li key={confirmation.targetIds[index]}><span>{name} · {timing}</span></li>;
            })}</ol>
            <p className="swarm-return-note"><strong>PX4 return destinations</strong> · Home, rally or mission landing</p>
            <p className="swarm-return-note">Staggered individual returns. Paths may cross.</p>
            {(!Number.isFinite(confirmation.delay) || confirmation.delay < 1 || confirmation.delay > 300) && <p role="alert">Use an interval from 1 to 300 s.</p>}
          </div>
        ) : ''} />
    </div>
  );
}

SequentialReturnControl.propTypes = {
  buttonLabel: PropTypes.string,
  disabled: PropTypes.bool,
  targetIds: PropTypes.arrayOf(PropTypes.string).isRequired,
  targetNames: PropTypes.arrayOf(PropTypes.string).isRequired,
  compact: PropTypes.bool,
  contextKey: PropTypes.string,
  validateReview: PropTypes.func,
  onReviewImmediateReturn: PropTypes.func,
  toolbarTarget: PropTypes.object,
};
