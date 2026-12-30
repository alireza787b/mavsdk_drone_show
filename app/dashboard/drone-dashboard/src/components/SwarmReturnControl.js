import ReturnFootprint from './ReturnFootprint';
import { ActionButton } from './ui/ActionButton';
import { FlightTimingContext } from '../contexts/FlightTimingContext';
import React, { useContext, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import PropTypes from 'prop-types';
import { FaArrowDown, FaCheck, FaLocationArrow, FaPlane, FaExclamationTriangle } from 'react-icons/fa';
import InfoHint from './InfoHint';
import { ConfirmDialog } from './ui/OperatorPrimitives';
import { createCommandIdempotencyKey } from '../services/droneApiService';
import { COMMAND_SUBMIT_TIMEOUT_MS, fetchGcsResource, postGcsResource } from '../services/gcsApiService';
import { isPreviewTransportLoss } from '../utilities/swarmPreview';
import { px4LandedState } from '../utilities/px4LandedState';
import { memberLabel } from '../utilities/swarmOperationModel';
import { OBSERVATION_LOSS_GRACE_MS } from '../hooks/useBriefLossGrace';

const ROUTE = '/api/v1/swarm/runtime/swarm-return';
const TIMEOUT = 5000;
const STEPS = [
  ['returning', 'Going home', FaLocationArrow],
  ['approaching', 'Settling', FaPlane],
  ['landing', 'Landing', FaArrowDown],
  ['completed', 'Landed', FaCheck],
];
const ACTIVE_PHASES = ['returning', 'approaching', 'rejoining', 'landing', 'fallback'];
const ACTIVE = new Set(ACTIVE_PHASES);
const TERMINAL = new Set(['completed', 'stopped', 'cancelled', 'interrupted']);
const AIRCRAFT = {
  following: 'Following', returning: 'Returning', holding: 'Holding',
  approaching: 'Settling', landing: 'Landing', unconfirmed: 'Unconfirmed',
  land_requested: 'Land requested', grounded: 'Grounded · armed', takeover: 'Control changed',
};
const FALLBACK = {
  requested: 'PX4 Return requested', confirmed: 'In PX4 Return',
  unconfirmed: 'PX4 Return unconfirmed', rejected: 'PX4 Return rejected',
};

const validIds = ids => Array.isArray(ids) && ids.length > 0
  && ids.every(id => typeof id === 'string' && /^[1-9]\d*$/.test(id)) && new Set(ids).size === ids.length;
const sameIds = (left, right) => left?.length === right.length && right.every((id, i) => id === left[i]);
const sameReview = (review, scope) => review && sameIds(review.targetIds, scope.targetIds)
  && review.clusterId === scope.clusterId && review.revision === scope.revision
  && review.recoveryRevision === scope.recoveryRevision;

function storedReceipt(key) {
  if (!key) return null;
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    return saved?.idempotency_key && saved.plan_id && validIds(saved.target_drone_ids) ? saved : null;
  } catch (_) { return null; }
}

const displayIds = (message, name) => typeof message === 'string' ? message.replace(/\bH(\d+)\b/g, (_, id) => name(id)) : '';

function recoveryProblem(error, targetIds, fallback, name) {
  const { detail, recovery } = error?.response?.data || {};
  const reason = recovery || detail;
  if (typeof reason === 'string') return { message: displayIds(reason, name) };
  if (typeof reason?.message !== 'string') return { message: fallback };
  const ids = reason.hw_ids || [];
  if (!Array.isArray(ids) || ids.some(id => !targetIds.includes(id))) return { message: fallback };
  const label = ids.length ? ids.map(name).join(', ') + ' · ' : '';
  return {
    message: label + displayIds(reason.message, name),
    offerStart: reason.code === 'swarm_inactive' && Array.isArray(reason.actions) && reason.actions.includes('start'),
  };
}

function RecoveryActions({ problem, onRecover, disabled, waiting }) {
  return <>
    <p role={waiting ? 'status' : 'alert'}>{problem.message}</p>
    {onRecover && <div role="group" aria-label="Recovery actions">
      <button type="button" className="operator-button operator-button--ghost" disabled={disabled}
        onClick={() => onRecover('rtl')}>RTL</button>
      <button type="button" className="operator-button operator-button--ghost" disabled={disabled}
        onClick={() => onRecover('land')}>Land here</button>
      <button type="button" className="operator-button operator-button--ghost" disabled={disabled}
        title="Hold the entire cluster" onClick={() => onRecover('holdAll')}>Hold all · cluster</button>
    </div>}
  </>;
}

function matchesReceipt(job, receipt) {
  return job?.idempotency_key === receipt.idempotency_key && job.plan_id === receipt.plan_id
    && sameIds(job.target_drone_ids, receipt.target_drone_ids)
    && (!receipt.return_id || job.return_id === receipt.return_id);
}

const WAIT_REASON = {
  guidance_unavailable: 'Fixed landing guidance unavailable',
  horizontal_drift: 'Drifting', vertical_motion: 'Changing height', outside_slot: 'Moving into position',
  tracking: 'Rejoining', telemetry: 'Waiting for data', settling: 'Settling', separation: 'Check spacing',
};

function RejoinCountdown({ name, job, stale, onLand, busy, holdButton }) {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(performance.now()), 200);
    return () => clearInterval(timer);
  }, []);
  const duration = job.recovery_sec ?? 20;
  const left = Math.max(0, Math.min(duration, Math.ceil((job.until - now) / 1000)));
  return <section className="swarm-rejoin" aria-label="Follower recovery">
    <strong>{Object.keys(job.waiting_reasons || {}).length
      ? job.target_drone_ids.filter(id => job.waiting_reasons[id]).map(id =>
        <span key={id}>{name(id)} · {WAIT_REASON[job.waiting_reasons[id]] || 'Checking'} · </span>)
      : <>
        {job.waiting_for_settle && `${name(job.leader_hw_id)} unsettled · `}
        {job.waiting_hw_ids?.length > 0 && `${job.waiting_hw_ids.map(name).join(', ')} rejoining · `}
      </>}
      Land in place</strong>
    <span role="timer">{stale || !Number.isFinite(left) ? 'Checking…' : left ? `${left}s` : 'Checking landing…'}</span>
    <progress max={duration} value={stale ? undefined : left} aria-label="Rejoin time remaining" />
    {holdButton}
    <ActionButton phase={busy === 'landing' ? 'pending' : 'idle'} pendingLabel="Requesting Land…" type="button" className="operator-button operator-button--primary" disabled={Boolean(busy)}
      onClick={onLand}><FaArrowDown aria-hidden="true" /> Land now · {job.target_drone_ids.map(name).join(', ')}</ActionButton>
  </section>;
}

function ReturnProgress({ name, job, stale, onCancel, busy, inScope, groundedIds }) {
  const active = ACTIVE.has(job.state);
  const ids = job.target_drone_ids;
  const landedEvidence = Array.isArray(job.landed_hw_ids) ? job.landed_hw_ids : [];
  const landed = ids.filter(id => landedEvidence.includes(id));
  const fallbackResults = job.fallback_results || {};
  const fallback = job.state === 'fallback' || ids.some(id => FALLBACK[fallbackResults[id]] || fallbackResults[id] === 'landed');
  const fallbackConfirmed = ids.filter(id => fallbackResults[id] === 'confirmed'
    || (fallbackResults[id] === 'landed' && landed.includes(id))).length;
  const managedLanded = landed.filter(id => fallbackResults[id] !== 'landed');
  const completed = job.state === 'completed' && managedLanded.length === ids.length;
  const step = completed || active ? job.state : null;
  const leg = job.state === 'returning' && !stale && Number.isInteger(job.leg_index) && Number.isInteger(job.leg_count)
    && job.leg_index > 0 && job.leg_index <= job.leg_count ? `Leg ${job.leg_index}/${job.leg_count}` : null;
  const exceptions = ids.filter(id => ['takeover', 'unconfirmed'].includes(job.aircraft_states?.[id])
    || ['rejected', 'unconfirmed'].includes(fallbackResults[id]));
  const terminalLabel = !active && !completed && ({
    cancelled: 'Return cancelled', stopped: 'Return stopped', interrupted: 'Return interrupted',
    completed: 'Landing unconfirmed',
  }[job.state]);
  const observedGround = ids.filter(id => groundedIds?.includes(id));
  const finished = completed && !stale && inScope && !fallback;
  return <section className="swarm-return-progress" data-landed={finished || undefined} aria-label="Swarm Return progress">
    <ol className="swarm-return-progress__steps" aria-label="Return phases">
      {(finished ? STEPS.slice(-1) : STEPS).map(([state, label, Icon]) => <li key={state} aria-current={!stale && step === state ? 'step' : undefined}>
        <Icon aria-hidden="true" />
        <span>{label}{state === 'returning' && leg && <strong className="swarm-return-progress__leg">{leg}</strong>}
          {state === 'completed' && <strong> {managedLanded.length}/{ids.length}</strong>}</span>
      </li>)}
    </ol>
    <div className="swarm-return-progress__summary">
      <span role="status" data-attention={Boolean(fallback || terminalLabel || stale) || undefined}
        className={fallback || terminalLabel || stale || !inScope ? '' : 'swarm-visually-hidden'}>
        {stale ? 'Return updates delayed' : fallback ? 'PX4 Return' : terminalLabel || STEPS.find(([state]) => state === step)?.[1]}
        {leg && ` · ${leg}`}
        {fallback && !stale && ` · ${fallbackConfirmed}/${ids.length} confirmed`}
        {fallback && ['cancelled', 'interrupted'].includes(job.state) && ` · ${terminalLabel}`}
        {!fallback && step && !stale && inScope && ` · ${managedLanded.length}/${ids.length} landed`}
        {(terminalLabel || fallback) && exceptions.length > 0 && ` · Check ${exceptions.map(name).join(', ')}`}
        {!inScope && ` · ${ids.map(name).join(', ')}`}
      </span>
      {finished && groundedIds && observedGround.length < ids.length && (
        <small role="status">Live ground status · {observedGround.length}/{ids.length} confirmed</small>
      )}
      {observedGround.length > 0 && !completed && (fallback || terminalLabel) && <span role="status">
        Grounded · {observedGround.length}/{ids.length} · {observedGround.map(name).join(', ')}
      </span>}
      {job.landing_timing === 'best_effort' && step === 'landing' && !stale &&
        Object.values(job.landing_timing_results || {}).some(r => r.status !== 'on_time') &&
        <small role="status">Landing times may vary</small>}
      <details>
        <summary>Aircraft details</summary>
        {job.message && <p>{displayIds(job.message, name)}</p>}
        <ul className="swarm-return-evidence" aria-label="Aircraft return evidence">
          {ids.map(id => {
            const outcome = fallbackResults[id];
            const status = AIRCRAFT[job.aircraft_states?.[id]] || 'Unconfirmed';
            return <li key={id}><strong>{name(id)}</strong> · {landed.includes(id)
              ? outcome === 'landed' ? 'Landed after PX4 Return' : 'Landed'
              : FALLBACK[outcome] || status}
            {job.landing_timing_results?.[id]?.status === 'late' && ' · Late start'}
            {job.landing_timing_results?.[id]?.status === 'independent' && ' · Independent timing'}
            {outcome === 'skipped'  && !landed.includes(id) && ' · Fallback skipped'}</li>;
          })}
        </ul>
        {active && <div className="swarm-return-progress__cancel">
          <ActionButton phase={busy === 'cancelling' ? 'pending' : 'idle'} pendingLabel="Cancelling…" type="button" className="operator-button operator-button--ghost" disabled={Boolean(busy)}
            onClick={onCancel}>Cancel remaining</ActionButton>
          <small>Issued commands continue.</small>
        </div>}
      </details>
    </div>
  </section>;
}

export default function SwarmReturnControl({
  targetIds, members, groundedIds, observedAt, clusterId, revision, recoveryRevision, storageKey, disabled, primary = true, secondary = false, holdButton, toolbarTarget,
  onReviewChange, onActiveReturnChange, onBeforeManagedReturn, onRecovery, onReceiptChange,
}) {
  const defaults = useContext(FlightTimingContext);
  const [receipt, setReceipt] = useState(() => storedReceipt(storageKey));
  const receiptRef = useRef(receipt);
  const [job, setJob] = useState(null);
  const observed = useRef(null);
  const name = id => memberLabel(members.find(m => m.hw_id === id) || { hw_id: id }, members);
  const [review, setReview] = useState(null);
  const [error, setError] = useState('');
  const [unconfirmedCancel, setUnconfirmedCancel] = useState(null);
  const [busy, setBusy] = useState(null);
  const [stale, setStale] = useState(false);
  const submitLock = useRef(false);
  const previewRequest = useRef(null);
  const reviewOpen = Boolean(review);
  const unconfirmed = Boolean(receipt && !receipt.return_id);
  const active = ACTIVE.has(job?.state);
  // A later telemetry gap must not bring a retired flight back onto the live panel.
  const [retiredReturn, setRetiredReturn] = useState(null);
  const nextFlight = TERMINAL.has(job?.state) && members.some(m => {
    if (!m.available || !m.armed || !job.target_drone_ids.includes(m.hw_id)) return false;
    const prior = job.flight_ids?.[m.hw_id];
    if (prior && m.flight_id) return prior !== m.flight_id;
    // The launch record can clear at touchdown before the disarmed heartbeat arrives.
    return job.state === 'completed' && !['ON_GROUND', 'LANDING'].includes(px4LandedState(m.landed_state));
  });
  useEffect(() => {
    if (nextFlight) setRetiredReturn(job.return_id);
  }, [nextFlight, job]);
  const awaitingReturn = Boolean(receipt?.return_id && !job);
  const checkingReceipt = unconfirmed || awaitingReturn;
  const latestContext = useRef();
  latestContext.current = { targetIds, revision, clusterId, recoveryRevision };
  const showPrimary = primary || reviewOpen || checkingReceipt;
  const currentReview = sameReview(review, latestContext.current);
  const offerStart = Boolean(review?.problem?.offerStart && onRecovery);
  useEffect(() => { onReceiptChange?.(checkingReceipt); }, [checkingReceipt, onReceiptChange]);

  useEffect(() => {
    onReviewChange(reviewOpen);
    return () => onReviewChange(false);
  }, [onReviewChange, reviewOpen]);
  useEffect(() => {
    onActiveReturnChange?.(active ? { storageKey, job, stale } : null);
  }, [active, job, onActiveReturnChange, stale, storageKey]);
  useEffect(() => () => previewRequest.current?.abort(), []);

  const remember = (next) => {
    try {
      if (next) sessionStorage.setItem(storageKey, JSON.stringify(next));
      else sessionStorage.removeItem(storageKey);
    } catch (_) { /* The station still owns the job. Keep its receipt in memory. */ }
    receiptRef.current = next;
    setReceipt(next);
  };

  const accept = (data, expected = null) => {
    if (!data?.return_id || !validIds(data.target_drone_ids)
      || (!ACTIVE.has(data.state) && !TERMINAL.has(data.state))
      || (expected && !matchesReceipt(data, expected))) return false;
    const previous = observed.current;
    if (previous?.return_id === data.return_id) {
      const earlierPhase = ACTIVE.has(data.state) && (TERMINAL.has(previous.state)
        || ACTIVE_PHASES.indexOf(previous.state) > ACTIVE_PHASES.indexOf(data.state));
      if (earlierPhase || Number(previous.updated_at_ms || 0) > Number(data.updated_at_ms || 0)) return true;
    }
    if (data.state === 'rejoining') {
      const remaining = data.rejoin_until_ms - (data.server_time_ms ?? Date.now());
      const previousDeadline = previous?.return_id === data.return_id ? previous.until : undefined;
      data = { ...data, until: Math.min(previousDeadline ?? Infinity, performance.now() + remaining) };
    }
    observed.current = data;
    setJob(data);
    if (expected && matchesReceipt(data, receiptRef.current || expected) && !receiptRef.current?.return_id) {
      remember({ ...expected, return_id: data.return_id });
      setError('');
    }
    return true;
  };

  const readReceipt = async (signal) => {
    const request = receiptRef.current;
    const previous = observed.current;
    const expected = request && (!request.return_id || !previous
      || (previous.return_id === request.return_id && ACTIVE.has(previous.state))) ? request : null;
    const operationId = expected?.return_id || (!expected && ACTIVE.has(previous?.state) ? previous.return_id : null);
    const { data } = await fetchGcsResource(operationId ? `${ROUTE}/${encodeURIComponent(operationId)}` : ROUTE, {
      timeout: TIMEOUT, signal,
      ...(expected && !operationId ? { params: { idempotency_key: expected.idempotency_key } } : {}),
    });
    if (signal?.aborted || receiptRef.current?.idempotency_key !== request?.idempotency_key
      || (observed.current?.return_id !== previous?.return_id && observed.current?.return_id !== data?.return_id)) return;
    if (expected || operationId || ACTIVE.has(data?.state) || (data?.return_id && previous?.return_id === data.return_id)) {
      if ((operationId && data?.return_id !== operationId) || !accept(data, expected)) throw new Error('Return receipt unavailable');
    }
  };

  const readLatest = useRef(readReceipt);
  readLatest.current = readReceipt;
  useEffect(() => {
    if (!storageKey) return undefined;
    const controller = new AbortController();
    let timer;
    let failureSince = null;
    const poll = async () => {
      try {
        await readLatest.current(controller.signal);
        if (!controller.signal.aborted) { failureSince = null; setStale(false); }
      } catch (_) {
        if (!controller.signal.aborted) {
          failureSince ??= Date.now();
          setStale(Date.now() - failureSince >= OBSERVATION_LOSS_GRACE_MS);
        }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 1500);
      }
    };
    poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [storageKey]);

  const closeReview = () => {
    previewRequest.current?.abort();
    previewRequest.current = null;
    setReview(null);
  };

  const recover = action => {
    if (!currentReview || !review.problem || disabled || active || submitLock.current) return;
    closeReview();
    onRecovery(action, [...review.targetIds]);
  };

  const openReview = async (layout, movingUntil = performance.now() + COMMAND_SUBMIT_TIMEOUT_MS,
    timing = review?.timing ?? defaults?.landing_timing) => {
    if (layout && !currentReview) return;
    if (!validIds(targetIds) || disabled || active || submitLock.current || (receiptRef.current && !receiptRef.current.return_id)) return;
    const target = { targetIds: [...targetIds], clusterId, revision, recoveryRevision, members, timing };
    const controller = new AbortController();
    previewRequest.current?.abort();
    previewRequest.current = controller;
    setError('');
    setReview({ ...target, layout });
    try {
      const preview = () => postGcsResource(`${ROUTE}/preview`, {
        target_drone_ids: target.targetIds, ...(layout && { layout }), ...(timing && { landing_timing: timing }),
      },
        { signal: controller.signal, timeout: COMMAND_SUBMIT_TIMEOUT_MS });
      const { data } = await preview().catch(error => {
        if (controller.signal.aborted || !sameReview(target, latestContext.current)
            || !isPreviewTransportLoss(error)) throw error;
        return preview();
      });
      if (controller.signal.aborted) return;
      if (!data?.plan_id || (timing && timing !== data.landing_timing) || (layout && data.layout !== layout) || data.cluster_id !== target.clusterId || data.revision !== target.revision
        || data.destination !== 'formation_at_leader_launch' || !sameIds(data.target_drone_ids, target.targetIds)
        || !target.targetIds.includes(data.leader_hw_id)
        || !Number.isFinite(data.leader_destination?.latitude) || !Number.isFinite(data.leader_destination?.longitude)) {
        setReview({ ...target, problem: { message: 'Return route or selection changed. Review again.' } });
        return;
      }
      setReview({ ...target, plan: data });
    } catch (error) {
      if (!controller.signal.aborted) {
        const fallback = error?.response?.status === 422 ? 'Formation return unavailable for this selection.'
          : 'Swarm Return preview unavailable.';
        const reason = error?.response?.data?.recovery;
        const waiting = reason?.code === 'leader_moving' && performance.now() + 1500 <= movingUntil
          && reason.hw_ids?.length === 1 && target.targetIds.includes(reason.hw_ids[0]);
        setReview({ ...target, layout, waiting, problem: recoveryProblem(error, target.targetIds, fallback, name) });
        if (waiting) {
          const timer = setTimeout(() => {
            if (!controller.signal.aborted && sameReview(target, latestContext.current)) openReview(layout, movingUntil, timing);
          }, 1500);
          controller.signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
        }
      }
    }
  };

  const start = async () => {
    if (!currentReview || !review.plan || disabled || active || submitLock.current
      || (receiptRef.current && !receiptRef.current.return_id)) return;
    submitLock.current = true;
    setBusy('starting');
    closeReview();
    const request = { target_drone_ids: review.targetIds, plan_id: review.plan.plan_id,
      idempotency_key: createCommandIdempotencyKey() };
    remember(request);
    let submissionRevision = recoveryRevision;
    try {
      submissionRevision = onBeforeManagedReturn?.() ?? recoveryRevision;
      const { data } = await postGcsResource(ROUTE, request, { timeout: TIMEOUT });
      if (!accept(data, request)) throw new Error('Unconfirmed return');
    } catch (error) {
      if (!receiptRef.current?.return_id) {
        const status = error?.response?.status;
        if (status >= 400 && status < 500 && status !== 408) {
          remember(null);
          const problem = recoveryProblem(error, review.targetIds, 'Return unavailable. Review again.', name);
          const rejected = { ...review, plan: null, problem, recoveryRevision: submissionRevision };
          if (sameReview(rejected, latestContext.current)) setReview(rejected);
        }
      }
    } finally { submitLock.current = false; setBusy(null); }
  };

  const checkReceipt = async () => {
    if (submitLock.current || !checkingReceipt) return;
    submitLock.current = true;
    setBusy('checking');
    try { await readReceipt(); }
    catch (_) { /* Keep the saved identity for the next lookup. */ }
    finally { submitLock.current = false; setBusy(null); }
  };

  const landNow = async () => {
    if (job?.state !== 'rejoining' || submitLock.current) return;
    submitLock.current = true;
    setBusy('landing');
    setError('');
    try {
      const { data } = await postGcsResource(`${ROUTE}/${encodeURIComponent(job.return_id)}/land-now`, {}, { timeout: TIMEOUT });
      if (data.return_id !== job.return_id || !accept(data)) throw new Error();
    } catch (_) {
      setError('Land request unconfirmed. Check Return progress.');
    } finally { submitLock.current = false; setBusy(null); }
  };

  const cancel = async () => {
    if (!active || submitLock.current) return;
    submitLock.current = true;
    setBusy('cancelling');
    setUnconfirmedCancel(null);
    const returnId = job.return_id;
    try {
      const { data } = await postGcsResource(`${ROUTE}/${encodeURIComponent(returnId)}/cancel`, {}, { timeout: TIMEOUT });
      if (data?.return_id !== returnId || !accept(data)) throw new Error('Unconfirmed cancellation');
    } catch (_) {
      setUnconfirmedCancel(returnId);
    } finally { submitLock.current = false; setBusy(null); }
  };

  const advisories = currentReview ? review?.plan?.advisories || [] : [];
  const guidance = advisories.find(item => item.code === 'guidance_unavailable');
  const otherAdvisories = advisories.filter(item => item !== guidance);
  const missingLaunch = !active && !checkingReceipt && !reviewOpen && members.find(member =>
    String(member.follow) === '0' && targetIds.includes(member.hw_id) && member.available && member.armed
    && px4LandedState(member.landed_state) === 'IN_AIR' && !member.flight_id);
  const trigger = <ActionButton phase={busy === 'checking' ? 'checking' : busy === 'starting' ? 'pending' : 'idle'} pendingLabel="Returning…"  className={`operator-button operator-button--${showPrimary && !secondary ? 'primary' : 'ghost'}`}
      disabled={Boolean(busy) || (!checkingReceipt && (disabled || !storageKey || active))}
      aria-label={checkingReceipt ? 'Check return receipt' : 'Swarm Return'}
      onClick={checkingReceipt ? checkReceipt : () => openReview()}>
      <FaLocationArrow aria-hidden="true" />{checkingReceipt ? 'Check return receipt' : 'Swarm Return'}
    </ActionButton>;
  return <>
    {!active && (showPrimary ? trigger : toolbarTarget && createPortal(trigger, toolbarTarget))}
    {missingLaunch && <p className="swarm-return-progress__notice" role="status">
      <FaExclamationTriangle aria-hidden="true" /> {name(missingLaunch.hw_id)} · Launch point unconfirmed. Review Swarm Return.
    </p>}
    {job?.state === 'rejoining' && <RejoinCountdown name={name} holdButton={holdButton} job={job} stale={stale} busy={busy} onLand={landNow} />}
    {job && !checkingReceipt && !nextFlight && job.return_id !== retiredReturn && <ReturnProgress name={name} job={job} groundedIds={groundedIds} stale={active && stale} busy={busy}
      inScope={job.cluster_id === clusterId && sameIds(job.target_drone_ids, targetIds)} onCancel={cancel} />}
    {checkingReceipt && <p className="swarm-return-progress__notice" role="status">
      {busy === 'starting' ? 'Starting Swarm Return…' : busy === 'checking' ? 'Checking Swarm Return receipt…'
        : 'Swarm Return unconfirmed'} · {receipt.target_drone_ids.map(name).join(', ')}
    </p>}
    {error && <p className="swarm-return-progress__notice" role="alert">{error}</p>}
    {active && job.return_id === unconfirmedCancel && <p className="swarm-return-progress__notice" role="alert">
      Cancellation unconfirmed. Check the return status.
    </p>}
    <ConfirmDialog appearance="console" open={reviewOpen} title="Swarm Return"
      confirmLabel={review?.waiting ? 'Checking movement…' : review?.problem ? (offerStart ? 'Start Swarm' : 'Retry preview') : 'Start Swarm Return'}
      cancelLabel={review?.problem ? 'Close' : 'Cancel'} onCancel={closeReview}
      onConfirm={review?.problem ? (offerStart ? () => recover('start') : () => openReview(review.layout)) : start}
      confirmDisabled={disabled || active || review?.waiting || (!review?.plan && !review?.problem) || !currentReview}
      message={review ? <div className="swarm-confirm-summary">
        <div className="swarm-return-review__targets">
          <strong>{review.targetIds.length} aircraft
          {review.plan?.omitted_follower_ids?.length > 0 && <InfoHint hoverable label="Unselected followers"
            icon={<FaExclamationTriangle aria-hidden="true" />} content={`Not commanded: ${review.plan.omitted_follower_ids.map(name).join(', ')}. These aircraft may still be following.`} />}</strong>
          <span>{!review.plan && review.targetIds.map(name).join(', ')}</span>
        </div>
        {!currentReview ? <p role="alert">Selection or formation changed. Review again.</p>
          : review.problem ? <RecoveryActions problem={review.problem} waiting={review.waiting} onRecover={onRecovery && recover}
            disabled={disabled || active} />
            : review.plan ? <ReturnFootprint plan={review.plan} members={review.members} now={observedAt} onLayout={openReview}
              onTiming={review.plan.landing_timing ? value => openReview(review.plan.layout, undefined, value) : null} />
              : <p role="status">Checking leader home…</p>}
        {guidance && <p role="alert"><FaExclamationTriangle aria-hidden="true" /> {displayIds(guidance.message, name)}</p>}
        {otherAdvisories.length > 0 && <>
          <details><summary><FaExclamationTriangle aria-hidden="true" /> Review advisories</summary>
            <ul>{otherAdvisories.map((item, index) => <li key={item.code || index}>{displayIds(item.message || item, name)}</li>)}</ul>
          </details>
        </>}
      </div> : ''} />
  </>;
}

SwarmReturnControl.propTypes = {
  observedAt: PropTypes.number,
  groundedIds: PropTypes.arrayOf(PropTypes.string),
  targetIds: PropTypes.arrayOf(PropTypes.string).isRequired,
  members: PropTypes.arrayOf(PropTypes.object).isRequired,
  clusterId: PropTypes.string,
  revision: PropTypes.string,
  recoveryRevision: PropTypes.number.isRequired,
  storageKey: PropTypes.string,
  disabled: PropTypes.bool.isRequired,
  primary: PropTypes.bool,
  secondary: PropTypes.bool,
  holdButton: PropTypes.node,
  toolbarTarget: PropTypes.object,
  onReviewChange: PropTypes.func.isRequired,
  onActiveReturnChange: PropTypes.func,
  onBeforeManagedReturn: PropTypes.func,
  onRecovery: PropTypes.func,
  onReceiptChange: PropTypes.func,
};
