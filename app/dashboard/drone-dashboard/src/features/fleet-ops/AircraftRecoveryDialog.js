import { ActionButton } from '../../components/ui/ActionButton';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FaCopy } from 'react-icons/fa';
import { ConfirmDialog } from '../../components/ui/OperatorPrimitives';
import { browserUuid } from '../../utilities/browserUuid';
import { getBackendURL } from '../../config/apiConfig';
import {
  confirmAircraftConfigurationRecovery, findCurrentEnrolledCandidate, getEnrollmentDecision,
  readAircraftConfigurationRecovery,
} from '../../services/fleetEnrollmentApiService';
import { configurationNeedsRecovery } from './AircraftConfigurationStatus';
import './AircraftConnectionsDialog.css';

const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
const TOKEN_ID = /^tok_[a-f0-9]{16}$/;

function failureMessage(error, fallback) {
  const value = error.response?.data?.detail;
  return typeof value === 'string' ? value : fallback;
}

function readPending(key) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key));
    return UUID.test(saved?.payload?.request_id) && /^[a-f0-9]{64}$/.test(saved?.review) ? saved : null;
  } catch {
    return null;
  }
}

function sameAircraft(record, expected) {
  return record?.candidate_id === expected.candidate_id && record?.node_uuid === expected.node_uuid
    && String(record?.hw_id) === String(expected.hw_id) && record?.runtime_mode === expected.runtime_mode;
}

export default function AircraftRecoveryDialog({
  candidateId, nodeUuid, hwId, runtimeMode, operatorId, allowCredentialChange = false, repairEvidence,
  onClose, onSaved,
}) {
  const [review, setReview] = useState(null);
  const [token, setToken] = useState('');
  const [attempt, setAttempt] = useState(null);
  const [receipt, setReceipt] = useState(null);
  const [pending, setPending] = useState('read');
  const [error, setError] = useState('');
  const [retryAllowed, setRetryAllowed] = useState(false);
  const [copied, setCopied] = useState(false);
  const request = useRef(null);
  const storageKey = useCallback(data => 'mds:configuration-recovery:' + JSON.stringify([
    getBackendURL(), operatorId, runtimeMode, data.candidate_id, data.node_uuid, String(hwId),
  ]), [operatorId, runtimeMode, hwId]);

  function remember(data, value) {
    if (value) sessionStorage.setItem(storageKey(data), JSON.stringify(value));
    else {
      try { sessionStorage.removeItem(storageKey(data)); } catch (_) { /* A recorded receipt remains authoritative. */ }
    }
    setAttempt(value);
    setRetryAllowed(false);
  }

  const load = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setPending('read');
    setError('');
    try {
      const expected = candidateId ? { candidate_id: candidateId, node_uuid: nodeUuid, hw_id: hwId, runtime_mode: runtimeMode }
        : await findCurrentEnrolledCandidate(hwId, runtimeMode, controller.signal);
      if (controller.signal.aborted) return;
      const { data } = await readAircraftConfigurationRecovery(expected.candidate_id, controller.signal);
      if (controller.signal.aborted) return;
      if (!sameAircraft(data, expected) || !data.review || !data.project_id) {
        throw new Error('Review the currently enrolled aircraft.');
      }
      setReview(data);
      setAttempt(readPending(storageKey(data)));
      setToken('');
    } catch (failure) {
      if (!controller.signal.aborted) {
        setReview(null);
        setError(failureMessage(failure, failure.response ? 'Configuration recovery unavailable.' : failure.message));
      }
    } finally {
      if (request.current === controller) { request.current = null; setPending(''); }
    }
  }, [candidateId, nodeUuid, hwId, runtimeMode, storageKey]);

  useEffect(() => {
    load();
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, [load]);

  const credential = token.trim();
  const validCredential = !credential || (allowCredentialChange && TOKEN_ID.test(credential));
  const observedRepair = review && configurationNeedsRecovery(repairEvidence)
    && repairEvidence.node_uuid === review?.node_uuid && repairEvidence.runtime_mode === runtimeMode
    && String(repairEvidence.hw_id) === String(hwId)
    && (!review.machine_token_id || review.machine_token_id === repairEvidence.machine_token_id);
  const command = receipt && UUID.test(receipt.intent_id) && (receipt.repair_required === true || observedRepair)
    ? `sudo ./venv/bin/python tools/render_companion_service.py repair-configuration ${receipt.intent_id}` : '';

  async function submit() {
    if (request.current || !review || receipt || !validCredential) return;
    if (attempt) {
      await check(attempt);
      return;
    }
    const saved = {
      review: review.review, projectId: review.project_id, generation: review.workspace_generation,
      payload: { request_id: browserUuid(), ...(credential && { machine_token_id: credential }) },
    };
    try {
      remember(review, saved);
    } catch (_) {
      setError('Browser storage is required to check this request if its reply is lost.');
      return;
    }
    await send(saved);
  }

  async function send(saved, controller, backingDecision = false) {
    const own = controller || new AbortController();
    request.current = own;
    setPending('save');
    setError('');
    try {
      const { data } = await confirmAircraftConfigurationRecovery(review.candidate_id, saved.review, saved.payload, own.signal);
      if (own.signal.aborted) return;
      if (!sameAircraft(data, review) || data.project_id !== saved.projectId || data.workspace_generation !== saved.generation
        || !data.deployment_id || !Number.isSafeInteger(data.revision) || !/^[a-f0-9]{64}$/.test(data.digest)
        || data.request_id !== saved.payload.request_id) {
        throw new Error('Unconfirmed configuration recovery');
      }
      remember(review, null);
      setReceipt(data);
      onSaved?.();
    } catch (failure) {
      if (own.signal.aborted) return;
      const status = failure.response?.status;
      if (status && status < 500 && ![408, 409].includes(status) && !backingDecision) {
        remember(review, null);
        setReview(null);
      }
      setError(failureMessage(failure, 'Recovery unconfirmed. Check this request before continuing.'));
    } finally {
      if (request.current === own) { request.current = null; setPending(''); }
    }
  }

  async function check(saved) {
    if (retryAllowed) {
      await send(saved);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setPending('check');
    setError('');
    try {
      const { data } = await getEnrollmentDecision(review.candidate_id, saved.payload.request_id, controller.signal);
      if (controller.signal.aborted) return;
      if (data?.request_id !== saved.payload.request_id || data?.candidate_id !== review.candidate_id || data?.action !== 'recover') {
        throw new Error('The saved decision did not match');
      }
      await send(saved, controller, true);
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure.response?.status === 404 && failure.response.data?.detail?.code === 'enrollment_decision_not_found') {
        try {
          const { data } = await readAircraftConfigurationRecovery(review.candidate_id, controller.signal);
          if (controller.signal.aborted) return;
          const sameReview = sameAircraft(data, review) && data.review === saved.review;
          setRetryAllowed(sameReview);
          setError(sameReview ? 'This request was not recorded. Retry the same review.'
            : 'This request was not recorded and the review changed. Close, then review the current configuration.');
          if (!sameReview) { remember(review, null); setReview(null); }
        } catch (readFailure) {
          if (!controller.signal.aborted) setError(failureMessage(readFailure, 'Could not refresh the recovery review.'));
        }
      } else setError(failureMessage(failure, 'Recovery receipt could not be checked. Try again.'));
    } finally {
      if (request.current === controller) { request.current = null; setPending(''); }
    }
  }

  async function copyCommand() {
    try { await navigator.clipboard.writeText(command); setCopied(true); }
    catch (_) { setCopied(false); }
  }

  return <ConfirmDialog open appearance="console" title={`Recover configuration · H${hwId}`}
    headerAction={String(runtimeMode).toUpperCase()} confirmLabel={retryAllowed ? 'Retry review' : attempt ? 'Check recovery' : 'Confirm recovery'}
    cancelLabel={receipt ? 'Close' : 'Cancel'} busy={pending === 'save' || pending === 'check'}
    confirmPhase={pending === 'check' ? 'checking' : undefined}
    checkingLabel="Checking receipt…" busyLabel="Recording recovery…"
    confirmDisabled={!review || Boolean(pending) || !validCredential} onConfirm={receipt ? undefined : submit} onCancel={onClose}
    message={<div className="aircraft-connections">
      {pending === 'read' && <p role="status">Reading recovery review…</p>}
      {error && <p role="alert">{error}</p>}
      {!review && error && <ActionButton pendingLabel="Loading…" type="button" className="operator-button" onClick={load}>Reload review</ActionButton>}
      {review && !receipt && <>
        <dl className="aircraft-connections__readings">
          <div><dt>Aircraft</dt><dd><code>{review.node_uuid}</code></dd></div>
          <div><dt>Project</dt><dd><code>{review.project_id}</code></dd></div>
        </dl>
        {attempt ? <p role="status">Recovery receipt unconfirmed.</p>
          : <p>Prepare the selected project for this enrolled aircraft.</p>}
        {allowCredentialChange && !attempt && <details>
          <summary>Replace machine credential</summary>
          {review.machine_token_id && <p>Current record <code>{review.machine_token_id}</code></p>}
          <label>New token record ID<input type="text" autoCapitalize="off" autoComplete="off" spellCheck={false}
            value={token} onChange={event => setToken(event.target.value)} />
          </label>
          {!validCredential && <p role="status">Enter the token record ID from station access settings.</p>}
        </details>}
      </>}
      {receipt && <>
        <p role="status">Recovery reviewed · Revision {receipt.revision}</p>
        <p>{command ? 'On the grounded companion, run this from its installed checkout.' : 'Check the aircraft’s selected and running configuration.'}</p>
        {command && <>
          <pre className="aircraft-connections__repair">{command}</pre>
          <ActionButton pendingLabel="Copying…" type="button" className="operator-button" onClick={copyCommand}>
            <FaCopy aria-hidden="true" /> {copied ? 'Copied' : 'Copy repair command'}
          </ActionButton>
        </>}
      </>}
    </div>} />;
}
