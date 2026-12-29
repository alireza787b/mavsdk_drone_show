import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaCopy, FaExternalLinkAlt, FaVideo } from 'react-icons/fa';
import { ConfirmDialog } from '../../components/ui/OperatorPrimitives';
import { getBackendURL } from '../../config/apiConfig';
import { useAuth } from '../../contexts/AuthContext';
import usePollingResource from '../../hooks/usePollingResource';
import { fetchGcsResource, postGcsResource } from '../../services/gcsApiService';

const unfinished = new Set(['describe', 'stage', 'approve', 'verify', 'confirm', 'readback', 'disconnect']);
const messages = {
  off: 'Camera off for this station. Connect for viewing only.',
  describe: 'Checking the camera on this aircraft…',
  stage: 'Preparing camera access…',
  approve: 'Waiting for approval',
  verify: 'Verifying camera access…',
  confirm: 'Confirming camera access…',
  readback: 'Checking whether PixEagle restored camera access…',
  connected: 'Camera connected · View only',
  disconnect: 'Station access removed. Waiting for the original PixEagle installation to confirm disconnection.',
  station_in_use: 'Another station is connected. Disconnect there or remove its access in PixEagle, then try again.',
  retrying: 'Checking camera status again…',
  expired: 'Request expired. Connect again for a new code.',
  declined: 'PixEagle declined this request.',
  renew: 'Access expired. Reconnect to renew camera access.',
  reapprove: 'PixEagle needs a new approval. Select Reconnect for a fresh code.',
  review_device: 'The device or project changed. Disconnect the previous camera before connecting again.',
  review_port: 'Port mismatch. Clear the port to use Auto or enter the PixEagle HTTPS port.',
  unavailable: 'Camera status unavailable. Check the station and aircraft connection.',
};

function cameraPairingUrl(origin) {
  try {
    const url = new URL(origin);
    if (url.protocol === 'https:' && url.origin === origin) return origin + '/pixeagle/camera-pairing';
  } catch { /* No trusted camera address is available. */ }
  return null;
}

function checkedStatus(data, hwId) {
  const valid = typeof data?.available === 'boolean' && Object.hasOwn(messages, data.state)
    && typeof data.review === 'string' && /^[a-f0-9]{64}$/.test(data.review)
    && (data.preference_revision === null || Number.isSafeInteger(data.preference_revision))
    && (data.preference === null || data.preference?.hw_id === Number(hwId));
  if (!valid) return { state: 'unavailable' };
  if (data.available && data.state === 'approve') {
    if (!cameraPairingUrl(data.camera_origin) || typeof data.comparison !== 'string'
        || !/^[0-9A-F]{6}$/.test(data.comparison)) return { state: 'unavailable' };
  }
  return data;
}

function CameraApproval({ origin, code, hwId }) {
  const [copy, setCopy] = useState('');
  async function copyCode() {
    try { await navigator.clipboard.writeText(code); setCopy('Copied'); }
    catch { setCopy('Select the code to copy it manually.'); }
  }
  return <div className="fleet-camera-approval">
    <div><strong>{code}</strong>
      <button type="button" className="operator-button operator-button--ghost" onClick={copyCode}>
        <FaCopy aria-hidden="true" /> Copy code
      </button>
    </div>
    {copy && <span role="status">{copy}</span>}
    <ol>
      <li>Open PixEagle in a new tab. Sign in as an administrator if asked.</li>
      <li>Choose <b>Allow camera</b> only if both addresses, H{hwId} and the code match.</li>
      <li>Return here and wait for <b>Camera connected</b>.</li>
    </ol>
    <a className="operator-button operator-button--primary" target="_blank" rel="noopener noreferrer"
      href={cameraPairingUrl(origin)}>Open PixEagle <FaExternalLinkAlt aria-hidden="true" /></a>
    <small>MDS station · {window.location.origin}</small>
    <small>PixEagle camera · {origin}</small>
  </div>;
}

function CameraDialog({ hwId, name, runtimeMode, onClose }) {
  const route = '/api/v1/fleet/camera/' + encodeURIComponent(hwId);
  const [status, setStatus] = useState(null);
  const [approvalReview, setApprovalReview] = useState(null);
  const [renewal, setRenewal] = useState(null);
  const [notice, setNotice] = useState('');
  const [port, setPort] = useState('');
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState(null);
  const request = useRef(null);
  const statusText = useRef(null);
  const state = status?.state;
  const offline = status?.available === false;
  useEffect(() => {
    if (state === 'approve' || state === 'verify') setApprovalReview(status.review);
  }, [state, status?.review]);
  const load = useCallback(options => fetchGcsResource(route, options), [route]);
  const poll = usePollingResource(load, 2000, route, !saving && !removing && !offline && (!status || state === 'retrying' || unfinished.has(state)));
  useEffect(() => {
    if (!poll.response && !poll.error) return;
    // Retry reads only. Never keep a comparison code visible through a failed refresh.
    const transient = poll.error && (!poll.error.response || poll.error.response.status >= 500);
    if (transient && poll.consecutiveFailures < 3) {
      setStatus({ state: 'retrying' });
      return;
    }
    const next = checkedStatus(poll.error ? null : poll.response.data, hwId);
    setStatus(next);
    setPort(String(next.preference?.https_port ?? ''));
  }, [hwId, poll.response, poll.error, poll.consecutiveFailures]);
  useEffect(() => () => request.current?.abort(), []);

  // The approval link or submit button can disappear while it has keyboard focus.
  useEffect(() => {
    if (document.activeElement === document.body || document.activeElement?.disabled) {
      statusText.current?.focus({ preventScroll: true });
    }
  }, [state, saving, removing]);

  const canConnect = !offline && ['off', 'expired', 'declined', 'review_port', 'station_in_use'].includes(state);
  const recoveryUrl = !offline && state === 'station_in_use' && cameraPairingUrl(status.camera_origin);
  const canRenew = !offline && ['renew', 'connected', 'reapprove'].includes(state);
  const canRemove = status && !['disconnect', 'unavailable', 'retrying'].includes(state)
    && (status.preference?.enabled || state !== 'off');
  const renewed = !offline && state === 'connected' && renewal?.review === status.review
    && Number.isSafeInteger(renewal.revision) && Number.isSafeInteger(status.revision)
    && status.revision > renewal.revision;
  const saved = state === 'connected' && !renewed && approvalReview !== status.review;
  const message = offline && !['disconnect', 'review_device'].includes(state)
    ? (state === 'off' ? 'Camera off. Aircraft offline.' : 'Camera offline. Check again when the aircraft reconnects.')
    : renewed ? 'Camera access renewed · View only'
      : saved ? 'Pairing saved · View only' : messages[state];
  const validPort = !port || (/^\d{1,5}$/.test(port) && Number(port) > 0 && Number(port) <= 65535);

  async function submit(action) {
    if (request.current) return;
    const reviewed = removing || status;
    const controller = new AbortController();
    request.current = controller;
    setSaving(true);
    setRenewal(null);
    setNotice('');
    try {
      const { data } = await postGcsResource(route, {
        action, review: reviewed.review, expected_revision: reviewed.preference_revision,
        https_port: ['disconnect', 'retire'].includes(action) || !port ? null : Number(port),
      }, { timeout: 10000, signal: controller.signal });
      if (controller.signal.aborted) return;
      if (action === 'reconnect' && reviewed.state !== 'reapprove') {
        setRenewal({ review: reviewed.review, revision: reviewed.revision });
      }
      setStatus(checkedStatus(data, hwId));
      setPort(String(data.preference?.https_port ?? ''));
    } catch {
      if (controller.signal.aborted) return;
      // Access may already be revoked even if saving the project preference failed.
      setNotice(action === 'disconnect' ? 'Disconnect unconfirmed. Access may already be revoked.'
        : 'Change unconfirmed. Review the current status before trying again.');
      setStatus(null);
    } finally {
      request.current = null;
      if (!controller.signal.aborted) { setSaving(false); setRemoving(null); }
    }
  }

  const retiring = removing?.state === 'disconnect';
  let label, confirm;
  if (removing) {
    label = retiring ? 'Retire pairing' : 'Disconnect';
    confirm = () => submit(retiring ? 'retire' : 'disconnect');
  } else if (canConnect || canRenew) {
    label = canConnect ? 'Connect' : 'Reconnect';
    confirm = () => submit(canConnect ? 'connect' : 'reconnect');
  } else if ((offline && state !== 'review_device') || state === 'unavailable') {
    label = 'Check again';
    confirm = () => setStatus(null);
  }

  const aircraft = name && name !== 'H' + hwId ? name + ' · H' + hwId : 'H' + hwId;
  return <ConfirmDialog open title={'PixEagle · ' + aircraft + ' · ' + runtimeMode.toUpperCase()} appearance="console"
    onCancel={removing ? () => setRemoving(null) : onClose} cancelLabel={removing ? 'Back' : 'Close'}
    onConfirm={confirm} confirmLabel={label} confirmDisabled={!removing && canConnect && !validPort}
    busy={saving} busyLabel={retiring ? 'Retiring…' : removing ? 'Disconnecting…' : 'Requesting access…'} tone={removing ? 'danger' : 'neutral'}
    message={removing ? <div ref={statusText} tabIndex={-1}>
      {retiring ? <>Retire the old pairing for {aircraft}? Use this only if the original installation is gone.
        Remote removal remains unconfirmed. A replacement needs new approval.</>
        : <>Remove camera access for this station and disable the project preview?
          This leaves PixEagle and the camera running.</>}
    </div> : <>
      {notice && <p role="alert">{notice}</p>}
      <div ref={statusText} role="status" tabIndex={-1}>{message || 'Checking camera status…'}</div>
      {recoveryUrl && <p><a href={recoveryUrl} target="_blank" rel="noopener noreferrer">
        Review access in PixEagle <FaExternalLinkAlt aria-hidden="true" />
      </a></p>}
      {!offline && state === 'approve' && <CameraApproval key={status.comparison} code={status.comparison}
        hwId={hwId} origin={status.camera_origin} />}
      {!offline && state === 'connected' && <p>
        In <Link to="/">Overview</Link>, select the camera icon to watch.
        {saved && ' If access changed, select Reconnect.'}
      </p>}
      {canConnect && <details open={state === 'review_port' || undefined}>
        <summary>Advanced · Port {port || 'Auto'}</summary>
        <p>Leave blank for Auto unless PixEagle uses a custom port.</p>
        <label>HTTPS port
          <input type="text" inputMode="numeric" placeholder="Auto" value={port} disabled={saving}
            aria-invalid={!validPort} onChange={event => setPort(event.target.value)} />
        </label>
        {!validPort && <div role="alert">Use 1 to 65535 or leave blank for Auto.</div>}
      </details>}
      {state === 'disconnect' && <details>
        <summary>Original camera replaced?</summary>
        <button type="button" className="operator-button operator-button--ghost"
          disabled={saving} onClick={() => setRemoving(status)}>Retire pairing</button>
      </details>}
      {state === 'off' && status.unconfirmed_removal && <p>Removal on a previous camera remains unconfirmed.</p>}
      {canRemove && <button type="button" className="operator-button operator-button--ghost" disabled={saving}
        onClick={() => setRemoving(status)}>Disconnect</button>}
    </>} />;
}

export default function AircraftCameraSetup({ hwId, name, runtimeMode, requested }) {
  const auth = useAuth();
  const [open, setOpen] = useState(false);
  const trigger = useRef(null);
  useEffect(() => {
    if (requested && trigger.current) {
      trigger.current.focus();
      setOpen(true);
    }
  }, [requested]);
  if (!auth.dashboardAuthEnabled || !auth.authenticated || !auth.user?.account_id
    || auth.user.force_password_change) return null;
  const reason = auth.role !== 'admin' ? 'An administrator manages camera access.'
    : window.location.protocol !== 'https:' || getBackendURL() !== window.location.origin
      ? 'Open the secure HTTPS station dashboard to set up the camera.'
      : !runtimeMode || !auth.status?.csrf_token ? 'Camera setup unavailable. Check your station sign-in.' : '';
  if (reason) return <div><dt>PixEagle</dt><dd>{reason}</dd></div>;
  return <div>
    <dt>PixEagle</dt>
    <dd><button type="button" ref={trigger} className="operator-button operator-button--ghost" onClick={() => setOpen(true)}>
      <FaVideo aria-hidden="true" /> Camera
    </button></dd>
    {open && <CameraDialog hwId={hwId} name={name} runtimeMode={runtimeMode} onClose={() => setOpen(false)} />}
  </div>;
}
