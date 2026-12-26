import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import PropTypes from 'prop-types';
import { FaArrowDown, FaArrowRight, FaCheck, FaLocationArrow, FaMapMarkerAlt, FaPlane, FaExclamationTriangle } from 'react-icons/fa';
import InfoHint from './InfoHint';
import { ConfirmDialog } from './ui/OperatorPrimitives';
import { createCommandIdempotencyKey } from '../services/droneApiService';
import { COMMAND_SUBMIT_TIMEOUT_MS, fetchGcsResource, postGcsResource } from '../services/gcsApiService';
import { memberLabel } from '../utilities/swarmOperationModel';
import useNativeReturnRecovery from '../hooks/useNativeReturnRecovery';
import { OBSERVATION_LOSS_GRACE_MS } from '../hooks/useBriefLossGrace';

const ROUTE = '/api/v1/swarm/runtime/swarm-return';
const TIMEOUT = 5000;
const STEPS = [
  ['returning', 'Returning', FaLocationArrow],
  ['approaching', 'Approaching', FaMapMarkerAlt],
  ['landing', 'Landing', FaArrowDown],
  ['completed', 'Landed', FaCheck],
];
const ACTIVE_PHASES = ['returning', 'approaching', 'landing', 'fallback'];
const ACTIVE = new Set(ACTIVE_PHASES);
const TERMINAL = new Set(['completed', 'stopped', 'cancelled', 'interrupted']);
const AIRCRAFT = {
  following: 'Following', returning: 'Returning', holding: 'Holding',
  approaching: 'Approaching', landing: 'Landing', unconfirmed: 'Unconfirmed',
  takeover: 'Control changed',
};
const FALLBACK = {
  requested: 'PX4 Return requested', confirmed: 'In PX4 Return',
  unconfirmed: 'PX4 Return unconfirmed', rejected: 'PX4 Return rejected',
};

const validIds = ids => Array.isArray(ids) && ids.length > 0
  && ids.every(id => typeof id === 'string' && /^[1-9]\d*$/.test(id)) && new Set(ids).size === ids.length;
const sameIds = (left, right) => left?.length === right.length && right.every((id, i) => id === left[i]);

function storedReceipt(key) {
  if (!key) return null;
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    return saved?.idempotency_key && saved.plan_id && validIds(saved.target_drone_ids) ? saved : null;
  } catch (_) { return null; }
}

function apiMessage(error, fallback) {
  const detail = error?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
}

function matchesReceipt(job, receipt) {
  return job?.idempotency_key === receipt.idempotency_key && job.plan_id === receipt.plan_id
    && sameIds(job.target_drone_ids, receipt.target_drone_ids)
    && (!receipt.return_id || job.return_id === receipt.return_id);
}

function ReturnDiagram({ plan, members }) {
  const leaderPad = plan.pads.find(pad => pad.hw_id === plan.leader_hw_id);
  const lonScale = Math.cos(leaderPad.latitude * Math.PI / 180);
  const formation = plan.target_drone_ids.map(id => {
    if (id === plan.leader_hw_id) return { id, x: 0, y: 0 };
    const member = members.find(item => item.hw_id === id);
    return { id, x: Number(member?.offset_y), y: -Number(member?.offset_x) };
  });
  const pads = plan.pads.map(pad => ({
    id: pad.hw_id, x: (pad.longitude - leaderPad.longitude) * lonScale, y: leaderPad.latitude - pad.latitude,
  }));
  const plot = (label, points, Icon) => {
    const xs = points.map(({ x }) => x);
    const ys = points.map(({ y }) => y);
    const xMin = Math.min(...xs);
    const yMin = Math.min(...ys);
    const xRange = Math.max(...xs) - xMin;
    const yRange = Math.max(...ys) - yMin;
    const size = Math.max(xRange, yRange) || 1;
    return <div className="swarm-return-diagram__plot" role="group" aria-label={label}>
      <strong>{label}</strong>
      <div className="swarm-return-diagram__points" aria-hidden="true">
        {points.map(({ id, x, y }) => <span key={id} style={{
          left: `${50 + 62 * (x - xMin - xRange / 2) / size}%`,
          top: `${50 + 62 * (y - yMin - yRange / 2) / size}%`,
        }}><Icon />H{id}</span>)}
      </div>
    </div>;
  };
  return <div className="swarm-return-diagram">
    {formation.every(({ x, y }) => Number.isFinite(x) && Number.isFinite(y)) && <>
      {plot('Formation', formation, FaPlane)}
      <FaArrowRight className="swarm-return-diagram__arrow" aria-hidden="true" />
    </>}
    {plot('Original launch spots', pads, FaMapMarkerAlt)}
  </div>;
}

function ReturnProgress({ job, stale, onCancel, busy, inScope }) {
  const active = ACTIVE.has(job.state);
  const ids = job.target_drone_ids;
  const landedEvidence = Array.isArray(job.landed_hw_ids) ? job.landed_hw_ids : [];
  const landed = ids.filter(id => landedEvidence.includes(id));
  const fallbackResults = job.fallback_results || {};
  const fallback = job.state === 'fallback' || ids.some(id => FALLBACK[fallbackResults[id]] || fallbackResults[id] === 'landed');
  const fallbackConfirmed = ids.filter(id => fallbackResults[id] === 'confirmed'
    || (fallbackResults[id] === 'landed' && landed.includes(id))).length;
  const landedAtLaunch = landed.filter(id => fallbackResults[id] !== 'landed');
  const completed = job.state === 'completed' && landedAtLaunch.length === ids.length;
  const step = completed || active ? job.state : null;
  const leg = job.state === 'returning' && !stale && Number.isInteger(job.leg_index) && Number.isInteger(job.leg_count)
    && job.leg_index > 0 && job.leg_index <= job.leg_count ? `Leg ${job.leg_index}/${job.leg_count}` : null;
  const exceptions = ids.filter(id => ['takeover', 'unconfirmed'].includes(job.aircraft_states?.[id])
    || ['rejected', 'unconfirmed'].includes(fallbackResults[id]));
  const terminalLabel = !active && !completed && ({
    cancelled: 'Return cancelled', stopped: 'Return stopped', interrupted: 'Return interrupted',
    completed: 'Landing unconfirmed',
  }[job.state]);
  return <section className="swarm-return-progress" aria-label="Swarm Return progress">
    <ol className="swarm-return-progress__steps" aria-label="Return phases">
      {STEPS.map(([state, label, Icon]) => <li key={state} aria-current={!stale && step === state ? 'step' : undefined}>
        <Icon aria-hidden="true" />
        <span>{label}{state === 'returning' && leg && <strong className="swarm-return-progress__leg">{leg}</strong>}
          {state === 'completed' && <strong> {landedAtLaunch.length}/{ids.length}</strong>}</span>
      </li>)}
    </ol>
    <div className="swarm-return-progress__summary">
      <span role="status" data-attention={Boolean(fallback || terminalLabel || stale) || undefined}
        className={fallback || terminalLabel || stale || !inScope ? '' : 'swarm-visually-hidden'}>
        {stale ? 'Return updates delayed' : fallback ? 'PX4 Return' : terminalLabel || STEPS.find(([state]) => state === step)?.[1]}
        {leg && ` · ${leg}`}
        {fallback && !stale && ` · ${fallbackConfirmed}/${ids.length} confirmed`}
        {fallback && ['cancelled', 'interrupted'].includes(job.state) && ` · ${terminalLabel}`}
        {!fallback && step && !stale && inScope && ` · ${landedAtLaunch.length}/${ids.length} landed`}
        {(terminalLabel || fallback) && exceptions.length > 0 && ` · Check ${exceptions.map(id => `H${id}`).join(', ')}`}
        {!inScope && ` · ${ids.map(id => `H${id}`).join(', ')}`}
      </span>
      <details>
        <summary>Aircraft details</summary>
        {job.message && <p>{job.message}</p>}
        <ul className="swarm-return-evidence" aria-label="Aircraft return evidence">
          {ids.map(id => {
            const outcome = fallbackResults[id];
            const status = AIRCRAFT[job.aircraft_states?.[id]] || 'Unconfirmed';
            return <li key={id}><strong>H{id}</strong> · {landed.includes(id)
              ? outcome === 'landed' ? 'Landed after PX4 Return' : 'Landed'
              : FALLBACK[outcome] || status}
            {outcome === 'skipped' && !landed.includes(id) && ' · Fallback skipped'}</li>;
          })}
        </ul>
        {active && <div className="swarm-return-progress__cancel">
          <button type="button" className="operator-button operator-button--ghost" disabled={Boolean(busy)}
            onClick={onCancel}>{busy === 'cancelling' ? 'Cancelling…' : 'Cancel remaining'}</button>
          <small>Issued commands continue.</small>
        </div>}
      </details>
    </div>
  </section>;
}

export default function SwarmReturnControl({
  targetIds, members, clusterId, revision, recoveryRevision, storageKey, disabled, primary = true, toolbarTarget, onReviewChange, onActiveReturnChange, commandLifecycleCallbacks, onBeforeNativeReturn,
}) {
  const nativeReturn = useNativeReturnRecovery(storageKey, commandLifecycleCallbacks);
  const [nativeConfirmed, setNativeConfirmed] = useState(false);
  const [receipt, setReceipt] = useState(() => storedReceipt(storageKey));
  const receiptRef = useRef(receipt);
  const [job, setJob] = useState(null);
  const observed = useRef(null);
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
  const awaitingReturn = Boolean(receipt?.return_id && !job);
  const checkingReceipt = unconfirmed || awaitingReturn || Boolean(nativeReturn.pending);
  const showPrimary = primary || reviewOpen || checkingReceipt || busy || active;
  const nativeReviewCurrent = review && sameIds(review.targetIds, targetIds) && review.clusterId === clusterId
    && review.recoveryRevision === recoveryRevision;
  const currentReview = review && sameIds(review.targetIds, targetIds) && review.clusterId === clusterId
    && review.revision === revision && review.recoveryRevision === recoveryRevision;

  useEffect(() => {
    onReviewChange(reviewOpen);
    return () => onReviewChange(false);
  }, [onReviewChange, reviewOpen]);
  useEffect(() => {
    onActiveReturnChange?.(active ? { storageKey, job, stale } : null);
  }, [active, job, onActiveReturnChange, stale, storageKey]);
  useEffect(() => () => previewRequest.current?.abort(), []);

  const remember = (next, required = false) => {
    try {
      if (next) sessionStorage.setItem(storageKey, JSON.stringify(next));
      else sessionStorage.removeItem(storageKey);
    } catch (error) {
      if (required) throw error;
    }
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
    setNativeConfirmed(false);
  };

  const openReview = async () => {
    if (!validIds(targetIds) || disabled || nativeReturn.busy || submitLock.current || (receiptRef.current && !receiptRef.current.return_id)) return;
    const target = { targetIds: [...targetIds], clusterId, revision, recoveryRevision, members };
    const controller = new AbortController();
    previewRequest.current?.abort();
    previewRequest.current = controller;
    setError('');
    setNativeConfirmed(false);
    if (target.targetIds.length === 1 || target.targetIds.length > 4 || active) {
      setReview({ ...target, problem: active ? 'Formation return is active.' : 'Use PX4 Return for this selection.' });
      return;
    }
    setReview(target);
    try {
      const { data } = await postGcsResource(`${ROUTE}/preview`, { target_drone_ids: target.targetIds },
        // The server can wait through its observation grace before resolving the preview.
        { signal: controller.signal, timeout: COMMAND_SUBMIT_TIMEOUT_MS });
      if (controller.signal.aborted) return;
      if (!data?.plan_id || data.cluster_id !== target.clusterId || data.revision !== target.revision
        || data.destination !== 'original_launch_spots' || !sameIds(data.target_drone_ids, target.targetIds)
        || !target.targetIds.includes(data.leader_hw_id) || !Array.isArray(data.pads)
        || data.pads.length !== target.targetIds.length
        || !target.targetIds.every(id => data.pads.some(pad => pad.hw_id === id && pad.flight_id
          && Number.isFinite(pad.latitude) && Number.isFinite(pad.longitude) && Number.isFinite(pad.altitude_msl_m)))) {
        setReview({ ...target, problem: 'Formation or landing spots changed. Review again.' });
        return;
      }
      setReview({ ...target, plan: data });
    } catch (error) {
      if (!controller.signal.aborted) {
        const fallback = error?.response?.status === 422 ? 'Formation return unavailable for this selection.'
          : 'Swarm Return preview unavailable.';
        setReview({ ...target, problem: apiMessage(error, fallback) });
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
    try {
      remember(request, true);
    } catch (_) {
      setError('Allow browser session storage to save the Swarm Return receipt.');
      submitLock.current = false;
      setBusy(null);
      return;
    }
    try {
      const { data } = await postGcsResource(ROUTE, request, { timeout: TIMEOUT });
      if (!accept(data, request)) throw new Error('Unconfirmed return');
    } catch (error) {
      if (!receiptRef.current?.return_id) {
        const status = error?.response?.status;
        if (status >= 400 && status < 500 && status !== 408) {
          remember(null);
          setError(apiMessage(error, 'Swarm Return unavailable. Review again.'));
        }
      }
    } finally { submitLock.current = false; setBusy(null); }
  };

  const checkReceipt = async () => {
    if (submitLock.current || !unconfirmed) return;
    submitLock.current = true;
    setBusy('checking');
    try { await readReceipt(); }
    catch (_) { /* Keep the saved identity for the next lookup. */ }
    finally { submitLock.current = false; setBusy(null); }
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

  const trigger = <button type="button" className={`operator-button operator-button--${showPrimary ? 'primary' : 'ghost'}`}
      disabled={Boolean(busy || nativeReturn.busy) || (!checkingReceipt && (disabled || !storageKey))}
      onClick={nativeReturn.pending ? nativeReturn.check : checkingReceipt ? checkReceipt : openReview}>
      <FaLocationArrow aria-hidden="true" />{nativeReturn.busy || (checkingReceipt ? 'Check return receipt' : 'Swarm Return')}
    </button>;
  return <>
    {showPrimary ? trigger : toolbarTarget && createPortal(trigger, toolbarTarget)}
    {job && <ReturnProgress job={job} stale={active && stale} busy={busy}
      inScope={job.cluster_id === clusterId && sameIds(job.target_drone_ids, targetIds)} onCancel={cancel} />}
    {checkingReceipt && !nativeReturn.pending && <p className="swarm-return-progress__notice" role="status">
      {busy === 'starting' ? 'Starting Swarm Return…' : busy === 'checking' ? 'Checking Swarm Return receipt…'
        : 'Swarm Return unconfirmed'} · {receipt.target_drone_ids.map(id => `H${id}`).join(', ')}
    </p>}
    {nativeReturn.pending && !nativeReturn.status && <p className="swarm-return-progress__notice" role="status">{nativeReturn.busy || 'PX4 Return unconfirmed'} · {nativeReturn.pending.target_drone_ids.map(id => `H${id}`).join(', ')}</p>}
    {nativeReturn.status && <p className="swarm-return-progress__notice" role="status">{nativeReturn.status}</p>}
    {error && <p className="swarm-return-progress__notice" role="alert">{error}</p>}
    {active && job.return_id === unconfirmedCancel && <p className="swarm-return-progress__notice" role="alert">
      Cancellation unconfirmed. Check the return status.
    </p>}
    <ConfirmDialog appearance="console" open={reviewOpen} title="Swarm Return" confirmLabel={review?.problem || nativeConfirmed ? `Return ${review?.targetIds.length || 0}` : 'Start Swarm Return'}
      cancelLabel={review?.problem ? 'Close' : 'Cancel'} onCancel={closeReview} onConfirm={() => {
        if (!review?.problem && !nativeConfirmed) { start(); return; }
        if (!nativeConfirmed || !nativeReviewCurrent || disabled || nativeReturn.pending) return;
        const targets = [...review.targetIds];
        closeReview();
        onBeforeNativeReturn?.();
        nativeReturn.send(targets);
      }}
      confirmDisabled={disabled || (review?.problem || nativeConfirmed ? !nativeConfirmed || !nativeReviewCurrent || Boolean(nativeReturn.pending) : !review?.plan || !currentReview || active)}
      message={review ? <div className="swarm-confirm-summary">
        <div className="swarm-return-review__targets">
          <strong>{review.targetIds.length} aircraft
          {review.plan?.omitted_follower_ids?.length > 0 && <InfoHint hoverable label="Unselected followers"
            icon={<FaExclamationTriangle aria-hidden="true" />} content={`Not commanded: ${review.plan.omitted_follower_ids.map(id => `H${id}`).join(', ')}. These aircraft may still be following.`} />}</strong>
          <span>{review.targetIds.map(id => memberLabel(review.members.find(member => member.hw_id === id) || { hw_id: id })).join(', ')}</span>
        </div>
        {!(review.problem || nativeConfirmed ? nativeReviewCurrent : currentReview) ? <p role="alert">Selection or formation changed. Review again.</p>
          : review.problem ? <>
            <p role="alert">{review.problem}</p>
          </>
            : review.plan && !nativeConfirmed ? <>
              <ReturnDiagram plan={review.plan} members={review.members} />
              <p className="swarm-return-note">Hold, return together, then PX4 lands each aircraft at its spot.</p>
              <details>
                <summary>Fallback: PX4 Return</summary>
                <p className="swarm-return-note">If a return step fails, MDS requests PX4 Return for aircraft it still controls.
                  PX4 can choose home, a rally point or a mission landing.</p>
              </details>
            </>
              : !nativeConfirmed && <p role="status">Checking original launch spots…</p>}
        {nativeReviewCurrent && <>
          <label className="swarm-return-native-choice"><input type="checkbox" checked={nativeConfirmed}
            onChange={event => setNativeConfirmed(event.target.checked)} /> Return without formation</label>
          {nativeConfirmed && <p className="swarm-return-note">Each aircraft uses native PX4 Return. PX4 may choose home or rally; formation spacing is not maintained.</p>}
        </>}
      </div> : ''} />
  </>;
}

SwarmReturnControl.propTypes = {
  targetIds: PropTypes.arrayOf(PropTypes.string).isRequired,
  members: PropTypes.arrayOf(PropTypes.object).isRequired,
  clusterId: PropTypes.string,
  revision: PropTypes.string,
  recoveryRevision: PropTypes.number.isRequired,
  storageKey: PropTypes.string,
  disabled: PropTypes.bool.isRequired,
  primary: PropTypes.bool,
  toolbarTarget: PropTypes.object,
  onReviewChange: PropTypes.func.isRequired,
  onActiveReturnChange: PropTypes.func,
  commandLifecycleCallbacks: PropTypes.object,
  onBeforeNativeReturn: PropTypes.func,
};
