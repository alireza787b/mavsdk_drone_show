import React, { useEffect, useRef, useState } from 'react';
import { FaFileImport, FaUndo } from 'react-icons/fa';
import { getCurrentProject, importProjectCopy, previewProjectBackup, PROJECT_TRANSFER_LIMIT_MIB } from '../../services/gcsApiService';
import { browserUuid } from '../../utilities/browserUuid';
import { ConfirmDialog } from '../ui';

const maxBytes = PROJECT_TRANSFER_LIMIT_MIB * 1024 * 1024;

export default function ProjectImport({
  workspace,
  mode,
  onSelected,
  onClose,
  onWorkspaceChanged,
  exportControl,
  exportMessage,
  onCompare,
}) {
  const [station, setStation] = useState(null);
  const [file, setFile] = useState(null);
  const [review, setReview] = useState(null);
  const [previous, setPrevious] = useState(false);
  const [busy, setBusy] = useState(false);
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

  async function inspect(event) {
    const selection = event.target.files?.[0];
    event.target.value = '';
    if (!selection) return;
    setMessage('');
    setFile(null);
    setReview(null);
    if (!/\.zip$/i.test(selection.name) || !selection.size || selection.size > maxBytes) {
      setMessage(`Choose an MDS project ZIP up to ${PROJECT_TRANSFER_LIMIT_MIB} MiB.`);
      return;
    }
    const signal = controller.current.signal;
    setBusy(true);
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
            ? `Backup exceeds the ${PROJECT_TRANSFER_LIMIT_MIB} MiB transfer limit.`
            : 'Could not read this backup. Choose an exported MDS project ZIP.'
        );
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }
  async function confirm() {
    if (!station || busy) return;
    setBusy(true);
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
      if (!controller.current.signal.aborted) setBusy(false);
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
      busy={busy}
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
                {review && (
                  <>
                    <dt>Aircraft</dt>
                    <dd>{review.aircraft_count}</dd>
                    {review.standard_show && <>
                      <dt>Skybrush show</dt>
                      <dd>{review.standard_show.filename} · {review.standard_show.slot_count} {review.standard_show.slot_count === 1 ? 'slot' : 'slots'}</dd>
                    </>}
                    {review.custom_show && <>
                      <dt>Custom path</dt>
                      <dd>{review.custom_show.filename} · {review.custom_show.row_count} samples</dd>
                    </>}
                  </>
                )}
                {station.project && (
                  <>
                    <dt>Replaces</dt>
                    <dd>{station.project.name}</dd>
                  </>
                )}
              </dl>
              {station.project && <p>The current setup will be kept for recovery.</p>}
            </>
          ) : (
            <div className="project-backup-actions">
              {exportControl}
              <button
                type="button"
                className="project-backup-action"
                disabled={!station || busy}
                onClick={() => picker.current?.click()}
              >
                <FaFileImport aria-hidden="true" /> Choose backup ZIP
              </button>
              {station?.previous && (
                <button type="button" className="project-backup-action" onClick={() => setPrevious(true)}>
                  <FaUndo aria-hidden="true" /> Restore previous setup
                </button>
              )}
              {onCompare && (
                <button type="button" className="project-action" onClick={onCompare}>
                  Compare station files
                </button>
              )}
            </div>
          )}
          {busy && <p role="status">Working…</p>}
          {(message || exportMessage) && <p role="status">{message || exportMessage}</p>}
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
