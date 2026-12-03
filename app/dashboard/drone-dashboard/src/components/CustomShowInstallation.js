import React, { useRef, useState } from 'react';
import { fetchGcsResource, GCS_ROUTE_KEYS, postGcsResource } from '../services/gcsApiService';
import { extractApiErrorMessage } from '../services/apiError';
import { ConfirmDialog } from './ui';

const route = GCS_ROUTE_KEYS.customShowInstallation;
const identity = ({ project_id, workspace_generation, show_revision, station_revision }) =>
  ({ project_id, workspace_generation, show_revision, station_revision });
const validSummary = item => item === null || (typeof item?.filename === 'string' &&
  typeof item.sha256 === 'string' && Number.isFinite(item.duration_sec) && item.duration_sec >= 0);
function validReview(data) {
  return data && (data.project_id === null || typeof data.project_id === 'string') &&
    Number.isSafeInteger(data.workspace_generation) && data.workspace_generation >= 0 &&
    (data.show_revision === null || (Number.isSafeInteger(data.show_revision) && data.show_revision > 0)) &&
    typeof data.station_revision === 'string' && data.station_revision.length > 0 &&
    ['project', 'station', 'previous'].every(key => validSummary(data[key])) &&
    typeof data.matches === 'boolean' && typeof data.can_rollback === 'boolean';
}

function CopyRow({ label, copy }) {
  return <div><dt>{label}</dt><dd>{copy ? <>
    <strong>{copy.filename}</strong><small>{new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 }).format(copy.duration_sec)} s</small>
  </> : 'Empty'}</dd></div>;
}

export default function CustomShowInstallation({ target, onRefresh }) {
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
      const { data } = await fetchGcsResource(route, { timeout: 10000 });
      if (!validReview(data)) throw new Error('Incomplete installation review');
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
      if (!validReview(data) || data.station_revision === review.station_revision ||
          data.project_id !== review.project_id || data.workspace_generation !== review.workspace_generation ||
          data.show_revision !== review.show_revision ||
          (action === 'install' && (!data.matches || data.station?.sha256 !== review.project.sha256)) ||
          (action === 'rollback' && (data.station?.sha256 ?? null) !== (review.previous?.sha256 ?? null))) {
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

  return <div className="custom-installation">
    <button type="button" className="operator-button" onClick={() => openReview()} disabled={busy}>Station copy</button>
    {result && <small role="status">{result}</small>}
    <ConfirmDialog open={open} appearance="console" title="Review station copy"
      confirmLabel={action === 'rollback' ? 'Restore previous copy' : action === 'install' ? 'Install on station' : 'Apply change'}
      confirmDisabled={!allowed} busy={busy} onConfirm={confirm} onCancel={() => setOpen(false)}
      message={<div className="custom-installation__review">
        {changed ? <p role="alert">The station or project changed. <button type="button" className="operator-button" disabled={busy} onClick={() => openReview(false)}>Refresh review</button></p> : notice && <p role="alert">{notice}</p>}
        {review ? <>
          <dl className="custom-installation__copies">
            <CopyRow label="Project CSV" copy={review.project} />
            <CopyRow label="Station CSV" copy={review.station} />
            {canRollback && <CopyRow label="Previous station copy" copy={review.previous} />}
          </dl>
          {review.matches && <p role="status">Station matches the project.</p>}
          <fieldset disabled={busy || Boolean(changed)}>
            <legend>Change station copy</legend>
            <label><input type="radio" name="station-copy-action" checked={action === 'install'} disabled={!canInstall}
              onChange={() => setAction('install')} /> Install project CSV</label>
            <label><input type="radio" name="station-copy-action" checked={action === 'rollback'} disabled={!canRollback}
              onChange={() => setAction('rollback')} /> {!canRollback ? 'No previous copy' : review.previous ? 'Restore previous copy' : 'Restore empty station'}</label>
          </fieldset>
          {action === 'rollback' && !review.previous && <p>The installed CSV will be removed.</p>}
          <p>Only the station copy changes. The saved project is unchanged.</p>
        </> : busy ? <p role="status">Reading station copy…</p> :
          <button type="button" className="operator-button" onClick={() => openReview(false)}>Retry</button>}
      </div>} />
  </div>;
}
