import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FaExternalLinkAlt, FaVideo } from 'react-icons/fa';
import { ConfirmDialog } from '../../components/ui/OperatorPrimitives';
import { getBackendURL } from '../../config/apiConfig';
import { useAuth } from '../../contexts/AuthContext';
import usePollingResource from '../../hooks/usePollingResource';
import { fetchGcsResource, postGcsResource } from '../../services/gcsApiService';

const unfinished = new Set(['describe', 'stage', 'approve', 'verify', 'confirm', 'readback', 'disconnect']);
const messages = {
  off: 'Camera off. Connect this station for viewing only.',
  describe: 'Checking the camera on this aircraft…',
  stage: 'Preparing camera access…',
  approve: 'Approve only if this code matches in PixEagle.',
  verify: 'Verifying camera access…',
  confirm: 'Confirming camera access…',
  readback: 'Checking whether PixEagle restored camera access…',
  connected: 'Camera connected · View only',
  disconnect: 'Waiting for PixEagle to confirm disconnection…',
  expired: 'Request expired. Connect again for a new code.',
  declined: 'PixEagle declined this request.',
  renew: 'Reconnect to renew camera access.',
  reapprove: 'PixEagle needs a new approval. Select Reconnect for a fresh code.',
  review_device: 'The device changed. Disconnect the previous camera before connecting again.',
  review_port: 'The HTTPS port does not match PixEagle. Check it or clear it for automatic setup.',
  unavailable: 'Camera status unavailable. Check the station and aircraft connection.',
};

function checkedStatus(data, hwId) {
  const valid = typeof data?.available === 'boolean' && Object.hasOwn(messages, data.state)
    && typeof data.review === 'string' && /^[a-f0-9]{64}$/.test(data.review)
    && (data.preference_revision === null || Number.isSafeInteger(data.preference_revision))
    && (data.preference === null || data.preference?.hw_id === Number(hwId));
  if (!valid) return { state: 'unavailable' };
  if (data.available && data.state === 'approve') {
    try {
      const url = new URL(data.camera_origin);
      if (url.protocol !== 'https:' || url.origin !== data.camera_origin
          || typeof data.comparison !== 'string' || !/^[0-9A-F]{6}$/.test(data.comparison)) {
        return { state: 'unavailable' };
      }
    } catch {
      return { state: 'unavailable' };
    }
  }
  return data;
}

function CameraDialog({ hwId, runtimeMode, onClose }) {
  const route = '/api/v1/fleet/camera/' + encodeURIComponent(hwId);
  const [status, setStatus] = useState(null);
  const [notice, setNotice] = useState('');
  const [port, setPort] = useState('');
  const [saving, setSaving] = useState(false);
  const [removing, setRemoving] = useState(null);
  const request = useRef(null);
  const state = status?.state;
  const offline = status?.available === false;
  const load = useCallback(options => fetchGcsResource(route, options), [route]);
  const poll = usePollingResource(load, 2000, route, !saving && !removing && !offline && (!status || unfinished.has(state)));
  useEffect(() => {
    if (!poll.response && !poll.error) return;
    const next = checkedStatus(poll.error ? null : poll.response.data, hwId);
    setStatus(next);
    setPort(String(next.preference?.https_port ?? ''));
  }, [hwId, poll.response, poll.error]);
  useEffect(() => () => request.current?.abort(), []);

  const canConnect = !offline && ['off', 'expired', 'declined', 'review_port'].includes(state);
  const canRenew = !offline && ['renew', 'connected', 'reapprove'].includes(state);
  const canRemove = status && !['disconnect', 'unavailable'].includes(state)
    && (status.preference?.enabled || state !== 'off');
  const message = offline && !['disconnect', 'review_device'].includes(state)
    ? (state === 'off' ? 'Camera off. Aircraft offline.' : 'Camera offline. Check again when the aircraft reconnects.')
    : messages[state];
  const validPort = !port || (/^\d{1,5}$/.test(port) && Number(port) > 0 && Number(port) <= 65535);

  async function submit(action) {
    if (request.current) return;
    const reviewed = removing || status;
    const controller = new AbortController();
    request.current = controller;
    setSaving(true);
    setNotice('');
    try {
      const { data } = await postGcsResource(route, {
        action, review: reviewed.review, expected_revision: reviewed.preference_revision,
        https_port: action === 'disconnect' || !port ? null : Number(port),
      }, { timeout: 10000, signal: controller.signal });
      if (controller.signal.aborted) return;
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

  let label, confirm;
  if (removing) {
    label = 'Disconnect';
    confirm = () => submit('disconnect');
  } else if (state === 'review_device') {
    label = 'Disconnect';
    confirm = () => setRemoving(status);
  } else if (canConnect || canRenew) {
    label = canConnect ? 'Connect' : 'Reconnect';
    confirm = () => submit(canConnect ? 'connect' : 'reconnect');
  } else if (offline || state === 'unavailable') {
    label = 'Check again';
    confirm = () => setStatus(null);
  }

  return <ConfirmDialog open title={'PixEagle · H' + hwId + ' · ' + runtimeMode.toUpperCase()} appearance="console"
    onCancel={removing ? () => setRemoving(null) : onClose} cancelLabel={removing ? 'Back' : 'Close'}
    onConfirm={confirm} confirmLabel={label} confirmDisabled={!removing && canConnect && !validPort}
    busy={saving} tone={removing ? 'danger' : 'neutral'}
    message={removing ? 'Remove camera access for this station and turn off the camera in this project?' : <>
      {notice && <p role="alert">{notice}</p>}
      <div role="status">{message || 'Checking camera status…'}</div>
      {!offline && state === 'approve' && <div className="fleet-camera-approval">
        <strong>{status.comparison}</strong>
        <span>{status.camera_origin}</span>
        <a className="operator-button operator-button--primary" target="_blank" rel="noopener noreferrer"
          href={status.camera_origin + '/pixeagle/camera-pairing'}>Open PixEagle <FaExternalLinkAlt aria-hidden="true" /></a>
      </div>}
      {canConnect && <details open={state === 'review_port' || undefined}>
        <summary>Advanced</summary>
        <label>HTTPS port
          <input type="text" inputMode="numeric" placeholder="Auto" value={port} disabled={saving}
            aria-invalid={!validPort} onChange={event => setPort(event.target.value)} />
        </label>
        {!validPort && <div role="alert">Use 1 to 65535 or leave blank for Auto.</div>}
      </details>}
      {canRemove && state !== 'review_device' && <details>
        <summary>Remove access</summary>
        <button type="button" className="operator-button operator-button--ghost" disabled={saving}
          onClick={() => setRemoving(status)}>Disconnect</button>
      </details>}
    </>} />;
}

export default function AircraftCameraSetup({ hwId, runtimeMode }) {
  const auth = useAuth();
  const [open, setOpen] = useState(false);
  if (!auth.dashboardAuthEnabled || !auth.authenticated || auth.role !== 'admin'
    || !auth.user?.account_id || auth.user.force_password_change || !auth.status?.csrf_token
    || window.location.protocol !== 'https:' || getBackendURL() !== window.location.origin) return null;
  return <div>
    <dt>PixEagle</dt>
    <dd><button type="button" className="operator-button operator-button--ghost" onClick={() => setOpen(true)}>
      <FaVideo aria-hidden="true" /> Camera
    </button></dd>
    {open && <CameraDialog hwId={hwId} runtimeMode={runtimeMode} onClose={() => setOpen(false)} />}
  </div>;
}
