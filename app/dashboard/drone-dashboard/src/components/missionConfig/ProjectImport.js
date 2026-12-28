import { ActionButton } from '../ui/ActionButton';
import React, { useEffect, useRef, useState } from 'react';
import { FaDownload, FaFileImport, FaUndo } from 'react-icons/fa';
import { downloadProjectBundle, getCurrentProject, importProjectCopy, previewProjectBackup, PROJECT_TRANSFER_LIMIT_MIB } from '../../services/gcsApiService';
import { browserUuid } from '../../utilities/browserUuid';
import { ConfirmDialog } from '../ui';

const maxBytes = PROJECT_TRANSFER_LIMIT_MIB * 1024 * 1024;

const browserSizeLimit = Symbol('browserSizeLimit');

function saveZip(blob, name) {
  if (blob?.type !== 'application/zip' || !blob.size) throw new Error('Invalid project download');
  const slug = name
    .replace(/[^\p{L}\p{N}_.-]+/gu, '-')
    .replace(/^[.-]+|[.-]+$/g, '')
    .slice(0, 64);
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  try {
    link.href = url;
    link.download = 'mds-' + (slug || 'project') + '.zip';
    document.body.appendChild(link);
    link.click();
  } finally {
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
}

export default function ProjectImport({
  workspace,
  mode,
  onSelected,
  onClose,
  onWorkspaceChanged,
  onCompare,
}) {
  const [station, setStation] = useState(null);
  const [file, setFile] = useState(null);
  const [review, setReview] = useState(null);
  const [previous, setPrevious] = useState(false);
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');
  const [attempt, setAttempt] = useState(0);
  const picker = useRef(null);
  const controller = useRef(null);
  useEffect(() => {
    const request = new AbortController();
    controller.current = request;
    getCurrentProject(request.signal)
      .then(({ data }) => {
        if (request.signal.aborted) return;
        if (data.mode !== mode || !data.etag || data.project?.project_id !== workspace.project?.project_id)
          throw new Error();
        setStation(data);
      })
      .catch(() => {
        if (!request.signal.aborted) setMessage('Could not verify the current setup.');
      });
    return () => request.abort();
  }, [mode, workspace.project?.project_id, attempt]);

  async function download() {
    if (!station?.project || busy) return;
    const signal = controller.current.signal;
    setBusy('Exporting backup…');
    setMessage('');
    try {
      const { data } = await downloadProjectBundle(station.project.project_id, signal);
      if (signal.aborted) return;
      saveZip(data, station.project.name);
      setMessage('Download started');
    } catch (error) {
      if (!signal.aborted)
        setMessage(error.response?.status === 413 ? browserSizeLimit : 'Download failed. Try again.');
    } finally {
      if (!signal.aborted) setBusy('');
    }
  }

  async function inspect(event) {
    const selection = event.target.files?.[0];
    event.target.value = '';
    if (!selection || busy) return;
    setMessage('');
    setFile(null);
    setReview(null);
    if (!/\.zip$/i.test(selection.name) || !selection.size) {
      setMessage('Choose a nonempty MDS project ZIP.');
      return;
    }
    if (selection.size > maxBytes) {
      setMessage(browserSizeLimit);
      return;
    }
    const signal = controller.current.signal;
    setBusy('Checking backup…');
    try {
      const { data } = await previewProjectBackup(selection, signal);
      if (signal.aborted) return;
      if (
        typeof data?.name !== 'string' ||
        !Number.isSafeInteger(data.aircraft_count) ||
        data.aircraft_count < 0 ||
        !/^"backup:[0-9a-f]{64}"$/.test(data.candidate_etag) ||
        !/^[a-f0-9]{64}$/.test(data.source_snapshot_digest)
      )
        throw new Error();
      setReview(data);
      setFile(selection);
    } catch (error) {
      if (!signal.aborted)
        setMessage(
          error.response?.status === 413
            ? browserSizeLimit
            : 'Could not read this backup. Choose an exported MDS project ZIP.'
        );
    } finally {
      if (!signal.aborted) setBusy('');
    }
  }
  async function confirm() {
    if (!station || busy) return;
    setBusy('Restoring setup…');
    setMessage('');
    try {
      if (previous) {
        await onSelected({
          kind: 'existing',
          id: station.previous.project_id,
          candidateTag: station.previous.etag,
          tag: station.etag,
        });
        onClose();
      } else {
        const id = browserUuid();
        const digest = review.source_snapshot_digest;
        await onSelected({ kind: 'zip', id, digest, candidateTag: review.candidate_etag, tag: station.etag }, async () => {
          const receipt = await importProjectCopy(id, file, digest);
          if (receipt.data?.project?.project_id !== id || receipt.data.operational_adoption !== false)
            throw new Error('Unconfirmed backup');
        });
        onClose();
      }
    } catch {
      setMessage('Could not prepare the restore. Reopen Backup and try again.');
    } finally {
      if (!controller.current.signal.aborted) setBusy('');
    }
  }
  const reviewing = Boolean(review || previous);
  return (
    <ConfirmDialog
      open
      appearance="console"
      title={
        previous
          ? 'Restore previous setup?'
          : review
            ? 'Restore this backup?'
            : workspace.project
              ? 'Backup'
              : 'Restore backup'
      }
      busy={Boolean(busy)} busyLabel={busy}
      allowDismissWhileBusy={!reviewing}
      cancelLabel={reviewing ? 'Cancel' : 'Close'}
      confirmLabel="Restore"
      onCancel={onClose}
      onConfirm={reviewing && station ? confirm : undefined}
      message={
        <div className="project-backup">
          <input
            type="file"
            accept=".zip,application/zip"
            ref={picker}
            hidden
            aria-label="Project backup ZIP"
            onChange={inspect}
          />
          {reviewing ? (
            <>
              <dl className="project-restore-review">
                <dt>{previous ? 'Previous setup' : 'Backup'}</dt>
                <dd>{previous ? station.previous.name : file.name}</dd>
                <dt>Scope</dt>
                <dd>Ground station project</dd>
                {review && (
                  <>
                    <dt>Aircraft definitions</dt>
                    <dd>{review.aircraft_count}</dd>
                    {review.standard_show && <>
                      <dt>Skybrush show</dt>
                      <dd>{review.standard_show.filename} · {review.standard_show.slot_count} {review.standard_show.slot_count === 1 ? 'slot' : 'slots'}</dd>
                    </>}
                    {review.custom_show && <>
                      <dt>Custom path</dt>
                      <dd>{review.custom_show.filename} · {review.custom_show.row_count} samples</dd>
                    </>}
                    {(review.swarm_trajectory || review.swarm_trajectory_count > 1) && <>
                      <dt>Swarm Trajectory</dt>
                      <dd>{review.swarm_trajectory_count > 1
                        ? `${review.swarm_trajectory_count} routes`
                        : `${review.swarm_trajectory.name} · ${review.swarm_trajectory.waypoint_count} ${review.swarm_trajectory.waypoint_count === 1 ? 'waypoint' : 'waypoints'}`}
                      </dd>
                    </>}
                    {review.parameter_profile_count > 0 && <>
                      <dt>PX4 parameter profiles</dt>
                      <dd>{review.parameter_profile_count}</dd>
                    </>}
                    {review.settings_preset && <>
                      <dt>Aircraft settings preset</dt>
                      <dd>{review.settings_preset.override_count
                        ? `${review.settings_preset.override_count} saved ${review.settings_preset.override_count === 1 ? 'override' : 'overrides'}`
                        : 'Software defaults'}</dd>
                      {review.settings_preset.gcs_override_count != null && <>
                        <dt>Ground station settings preset</dt>
                        <dd>{review.settings_preset.gcs_override_count
                          ? `${review.settings_preset.gcs_override_count} saved ${review.settings_preset.gcs_override_count === 1 ? 'override' : 'overrides'}`
                          : 'Software defaults'}</dd>
                      </>}
                    </>}
                  </>
                )}
                {station.project && (
                  <>
                    <dt>Replaces</dt>
                    <dd>{station.project.name}</dd>
                  </>
                )}
                <dt>Aircraft readback</dt>
                <dd>Unverified</dd>
              </dl>
              {station.project && <p>The current setup will be kept for recovery.</p>}
            </>
          ) : (
            <div className="project-backup-actions">
              {workspace.project && (
                <ActionButton pendingLabel="Exporting backup…" type="button" className="project-backup-action" disabled={!station || busy} onClick={download}>
                  <FaDownload aria-hidden="true" /> Export backup
                </ActionButton>
              )}
              <ActionButton phase={busy === 'Checking backup…' ? 'checking' : 'idle'}
                type="button"
                className="project-backup-action"
                disabled={!station || busy}
                onClick={() => picker.current?.click()}
              >
                <FaFileImport aria-hidden="true" /> Choose backup ZIP
              </ActionButton>
              {station?.previous && (
                <button type="button" className="project-backup-action" disabled={busy} onClick={() => { setMessage(''); setPrevious(true); }}>
                  <FaUndo aria-hidden="true" /> Restore previous setup
                </button>
              )}
              {onCompare && (
                <button type="button" className="project-action" disabled={busy} onClick={onCompare}>
                  Compare station files
                </button>
              )}
            </div>
          )}
          {message === browserSizeLimit ? (
            <>
              <p role="status">Backup exceeds the {PROJECT_TRANSFER_LIMIT_MIB} MiB browser limit.</p>
              <details className="project-transfer-help">
                <summary>Transfer on the station</summary>
                <p>Open the installed MDS guide <code>docs/guides/project-setup.md</code> at “Transfer a large project”.</p>
                <p>Use <code>project-export</code> on the source station, then <code>project-verify</code> and <code>project-restore</code> on the destination.</p>
              </details>
            </>
          ) : message && <p role="status">{message}</p>}
          {!station && message && (
            <button
              type="button"
              className="project-action"
              onClick={() => {
                setMessage('');
                setAttempt(value => value + 1);
                onWorkspaceChanged?.();
              }}
            >
              Retry
            </button>
          )}
        </div>
      }
    />
  );
}
