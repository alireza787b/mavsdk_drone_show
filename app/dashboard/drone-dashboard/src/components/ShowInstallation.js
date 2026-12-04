import React, { useRef, useState } from 'react';
import { MdStorage } from 'react-icons/md';
import { fetchGcsResource, GCS_ROUTE_KEYS, postGcsResource } from '../services/gcsApiService';
import { extractApiErrorMessage } from '../services/apiError';
import { ConfirmDialog } from './ui';
import { formatShowDuration } from './ShowMetrics';
import '../styles/ShowInstallation.css';
const identity = ({ project_id, workspace_generation, show_revision, station_revision }) =>
  ({ project_id, workspace_generation, show_revision, station_revision });
const validDuration = value => Number.isFinite(value) && value >= 0;

function validSummary(item, skybrush) {
  if (item === null) return true;
  if (!item) return false;
  if (!skybrush) {
    return typeof item.filename === 'string' && typeof item.sha256 === 'string' && validDuration(item.duration_sec);
  }
  return (typeof item.filename === 'string' || item.filename === null) &&
    (typeof item.sha256 === 'string' || item.sha256 === null) &&
    typeof item.content_revision === 'string' && item.content_revision.length > 0 &&
    Number.isSafeInteger(item.drone_count) && item.drone_count > 0 &&
    (item.duration_ms === null || validDuration(item.duration_ms)) &&
    typeof item.has_metrics === 'boolean';
}

function sameCopy(left, right, skybrush) {
  const key = skybrush ? 'content_revision' : 'sha256';
  return (left?.[key] ?? null) === (right?.[key] ?? null);
}

function validReview(data, skybrush) {
  return data && (data.project_id === null || typeof data.project_id === 'string') &&
    Number.isSafeInteger(data.workspace_generation) && data.workspace_generation >= 0 &&
    (data.show_revision === null || (Number.isSafeInteger(data.show_revision) && data.show_revision > 0)) &&
    typeof data.station_revision === 'string' && data.station_revision.length > 0 &&
    ['project', 'station', 'previous'].every(key => validSummary(data[key], skybrush)) &&
    typeof data.matches === 'boolean' && typeof data.can_rollback === 'boolean';
}

function copyDetails(copy, skybrush) {
  if (!skybrush) return `${new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(copy.duration_sec)} s`;
  const slots = `${copy.drone_count} ${copy.drone_count === 1 ? 'slot' : 'slots'}`;
  return copy.duration_ms === null ? slots : `${slots} · ${formatShowDuration(copy.duration_ms / 1000)}`;
}

function CopyRow({ label, copy, skybrush }) {
  return <div><dt>{label}</dt><dd>{copy ? <>
    <strong>{copy.filename || 'Installed show'}</strong>
    <small>{copyDetails(copy, skybrush)}</small>
  </> : 'Empty'}</dd></div>;
}

export default function ShowInstallation({ target, onRefresh, format = 'custom' }) {
  const skybrush = format === 'skybrush';
  const route = skybrush ? GCS_ROUTE_KEYS.skybrushShowInstallation : GCS_ROUTE_KEYS.customShowInstallation;
  const kind = skybrush ? 'show' : 'CSV';
  const [open, setOpen] = useState(false);
  const [review, setReview] = useState(null);
  const [reviewTarget, setReviewTarget] = useState(null);
  const currentTarget = useRef(target);
  currentTarget.current = target;
  const [action, setAction] = useState('');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [result, setResult] = useState('');
  const locked = useRef(false);

  async function readReview(message = '', initial = false) {
    setReview(null);
    setReviewTarget(currentTarget.current);
    setAction('');
    setNotice(message);
    try {
      const { data } = await fetchGcsResource(route, { timeout: skybrush ? 120000 : 10000 });
      if (!validReview(data, skybrush)) throw new Error('Incomplete installation review');
      setReview(data);
      if (initial && data.project && !data.matches) setAction('install');
    } catch (error) {
      setNotice(await extractApiErrorMessage(error, 'Could not read the station copy.'));
    }
  }

  async function openReview(initial = true) {
    if (locked.current) return;
    locked.current = true;
    setOpen(true);
    setResult('');
    setBusy(true);
    try { await readReview('', initial); }
    finally { locked.current = false; setBusy(false); }
  }

  const canInstall = Boolean(review?.project && !review.matches);
  const canRollback = review?.can_rollback === true;
  const changed = review && reviewTarget !== target;
  const allowed = !changed && (action === 'install' ? canInstall : action === 'rollback' && canRollback);
  async function confirm() {
    if (locked.current || !allowed) return;
    locked.current = true;
    setBusy(true);
    setNotice('');
    try {
      const { data } = await postGcsResource(route, { action, ...identity(review) }, { timeout: 120000 });
      if (!validReview(data, skybrush) || data.station_revision === review.station_revision ||
          data.project_id !== review.project_id || data.workspace_generation !== review.workspace_generation ||
          data.show_revision !== review.show_revision ||
          (action === 'install' && (!data.matches || !sameCopy(data.station, review.project, skybrush))) ||
          (action === 'rollback' && !sameCopy(data.station, review.previous, skybrush))) {
        throw new Error('Unconfirmed station update');
      }
      setOpen(false);
      setResult(action === 'install' ? 'Installed on station.' : 'Previous station copy restored.');
      onRefresh();
    } catch (error) {
      const status = error.response?.status;
      const message = status === 409 || status === 428 ? 'The station or project changed. Review again.'
        : !status || status >= 500 ? 'Update unconfirmed. Check the current station copy before trying again.'
        : await extractApiErrorMessage(error, 'Could not update the station copy.');
      onRefresh();
      await readReview(message);
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  return <div className="show-installation">
    <button type="button" className="operator-button" onClick={() => openReview()} disabled={busy}>
      <MdStorage aria-hidden="true" /> Station copy
    </button>
    {result && <small role="status">{result}</small>}
    <ConfirmDialog open={open} appearance="console" title="Review station copy"
      confirmLabel={action === 'rollback' ? 'Restore previous copy' : action === 'install' ? 'Install on station' : 'Apply change'}
      confirmDisabled={!allowed} busy={busy} onConfirm={confirm} onCancel={() => setOpen(false)}
      message={<div className="show-installation__review">
        {changed ? <p role="alert">The station or project changed. <button type="button" className="operator-button" disabled={busy} onClick={() => openReview(false)}>Refresh review</button></p> : notice && <p role="alert">{notice}</p>}
        {review ? <>
          <dl className="show-installation__copies">
            <CopyRow label={`Project ${kind}`} copy={review.project} skybrush={skybrush} />
            <CopyRow label={`Station ${kind}`} copy={review.station} skybrush={skybrush} />
            {canRollback && <CopyRow label="Previous station copy" copy={review.previous} skybrush={skybrush} />}
            <div><dt>Aircraft copies</dt><dd>Unverified</dd></div>
          </dl>
          {review.matches && <p role="status">Station matches the project.</p>}
          <fieldset disabled={busy || Boolean(changed)}>
            <legend>Change station copy</legend>
            <label><input type="radio" name="station-copy-action" checked={action === 'install'} disabled={!canInstall}
              onChange={() => setAction('install')} /> Install project {kind}</label>
            <label><input type="radio" name="station-copy-action" checked={action === 'rollback'} disabled={!canRollback}
              onChange={() => setAction('rollback')} /> {!canRollback ? 'No previous copy' : review.previous ? 'Restore previous copy' : 'Restore empty station'}</label>
          </fieldset>
          {action === 'rollback' && !review.previous && <p>The installed {kind} will be removed.</p>}
          <p>Changes the ground station copy.</p>
        </> : busy ? <p role="status">Reading station copy…</p> :
          <button type="button" className="operator-button" onClick={() => openReview(false)}>Retry</button>}
      </div>} />
  </div>;
}
