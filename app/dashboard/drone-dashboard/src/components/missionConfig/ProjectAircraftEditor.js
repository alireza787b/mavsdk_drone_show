import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FaArrowLeft, FaCheck, FaDownload, FaFolderOpen, FaPen, FaSave } from 'react-icons/fa';
import { downloadProjectBundle, getSavedConfiguration, reviewSavedProject, saveProjectConfiguration } from '../../services/gcsApiService';
import { catalogRehearsalEnabled } from '../../features/fleet-ops/ReconnectRehearsalContext';
import { ConfirmDialog } from '../ui';
import SavedProjectReview from './SavedProjectReview';
import ProjectBenchAssignment from './ProjectBenchAssignment';
import StationFilesPreview from './StationFilesPreview';
import ProjectAircraftRow from './ProjectAircraftRow';
import { browserSafeValues, reviewAircraftEdits, unchangedAircraftInput, validAircraftIdentities, validateAircraftEdits } from './projectAircraftFields';

function readConfiguration(response, id) {
  const { data, headers } = response;
  const payload = data?.configuration?.payload;
  const config = payload?.data;
  const version = payload?.schema_version ?? 1;
  if (!headers?.etag || data?.metadata?.project_id !== id || data.operational_adoption !== false ||
    ![1, 2].includes(version) || !Array.isArray(config?.fleet) || !Array.isArray(config.swarm)) {
    throw new Error('Incomplete project configuration');
  }
  const { desired_revision: revision, desired_digest: digest } = data.metadata;
  const saved = Number.isSafeInteger(revision) && revision > 0 && typeof digest === 'string' && /^[0-9a-f]{64}$/.test(digest)
    ? { project_id: id, revision, digest } : null;
  const editable = browserSafeValues(config);
  if (editable && !validAircraftIdentities(config.fleet)) throw new Error('Invalid aircraft identities');
  return { config, tag: headers.etag, saved, editable, version };
}

function saveZip(blob, name) {
  if (blob?.type !== 'application/zip' || !blob.size) throw new Error('Invalid project download');
  const slug = name.replace(/[^\p{L}\p{N}_.-]+/gu, '-').replace(/^[.-]+|[.-]+$/g, '').slice(0, 64);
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

export default function ProjectAircraftEditor({ id, mode, onClose }) {
  const [snapshot, setSnapshot] = useState(null);
  const [project, setProject] = useState(null);
  const [edits, setEdits] = useState(() => new Map());
  const [loadError, setLoadError] = useState('');
  const [archived, setArchived] = useState(false);
  const [reviewArchive, setReviewArchive] = useState(false);
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState('');
  const [message, setMessage] = useState('');
  const [needsReview, setNeedsReview] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const [confirmClose, setConfirmClose] = useState(false);
  const controller = useRef(null);
  const inFlight = useRef(false);
  const dirty = edits.size > 0;
  const validation = useMemo(() => snapshot?.editable ? validateAircraftEdits(snapshot.config.fleet, edits) : null, [snapshot, edits]);
  const removed = snapshot?.editable ? [...edits.keys()].filter(hwId => !snapshot.config.fleet.some(row => String(row.hw_id) === hwId)) : [];
  const canSave = validation && !validation.errors.size && !removed.length;

  useEffect(() => {
    const request = new AbortController();
    controller.current = request;
    setLoadError('');
    Promise.all([getSavedConfiguration(id, request.signal), reviewSavedProject(id, request.signal)])
      .then(([response, review]) => {
        if (request.signal.aborted) return;
        const next = readConfiguration(response, id);
        if (review.data?.project?.project_id !== id || typeof review.data.archived !== 'boolean') {
          throw new Error('Project unavailable');
        }
        setArchived(review.data.archived);
        setSnapshot(next);
        setProject(review.data.project);
      }).catch(() => { if (!request.signal.aborted) setLoadError('Project unavailable. Check the saved or archived list.'); });
    return () => request.abort();
  }, [id, reload]);

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = event => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  function edit(row, field, value) {
    setEdits(previous => {
      const hardware = String(row.hw_id);
      const next = new Map(previous);
      const fields = new Map(next.get(hardware));
      if (value === undefined || unchangedAircraftInput(row, field, value)) fields.delete(field);
      else fields.set(field, value);
      if (fields.size) next.set(hardware, fields);
      else next.delete(hardware);
      return next;
    });
    setMessage('');
  }

  async function perform(action) {
    if (inFlight.current || !snapshot) return;
    inFlight.current = true;
    setBusy(action);
    setMessage('');
    const signal = controller.current.signal;
    try {
      if (action === 'download') {
        const { data } = await downloadProjectBundle(id, signal);
        if (!signal.aborted) { saveZip(data, project.name); setMessage('Download started'); }
      } else if (action === 'review') {
        const next = readConfiguration(await getSavedConfiguration(id, signal), id);
        if (signal.aborted) return;
        setSnapshot(next);
        if (next.editable) setEdits(current => reviewAircraftEdits(next.config.fleet, current));
        setNeedsReview(false);
        setReviewed(true);
      } else {
        if (!canSave) return false;
        const { fleet } = validation;
        const portable = snapshot.version === 2 || fleet.some(row => row.extensions) || snapshot.config.origin?.extensions;
        const next = readConfiguration(await saveProjectConfiguration(id,
          { ...snapshot.config, fleet, ...(portable && { schema_version: 2 }) }, snapshot.tag), id);
        if (signal.aborted) return;
        setSnapshot(next);
        setEdits(new Map());
        setReviewed(false);
        setMessage('');
      }
      return true;
    } catch (error) {
      if (signal.aborted) return;
      const status = error.response?.status;
      if (action === 'save' && status !== 422 && status !== 413) {
        setNeedsReview(true);
        setMessage([409, 412, 428].includes(status) ? 'Project changed. Your edits are here.' : 'Save unconfirmed. Check the saved copy.');
      } else {
        setMessage(action === 'download' ? status === 413 ? 'Project exceeds the browser download limit.' : 'Download failed. Try again.'
          : action === 'review' ? 'Could not check the saved copy. Try again.'
            : status === 413 ? 'This project exceeds the storage size limit.'
              : 'Some aircraft fields were rejected. Check the addresses, slot assignments and additional field names.');
      }
      return false;
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy('');
    }
  }

  return <section className="project-setup" aria-label="Saved project editor">
    <button type="button" className="project-action project-back" aria-label="Close project"
      disabled={!!busy} onClick={() => dirty ? setConfirmClose(true) : onClose()}><FaArrowLeft aria-hidden="true" /> Projects</button>
    {loadError ? <p className="project-feedback" role="status">{loadError} <button className="project-action" onClick={() => setReload(value => value + 1)}>Retry</button></p>
      : !snapshot ? <p role="status">Opening project…</p> : archived ? <div className="project-feedback" role="status">
        <span>{project.name} is archived.</span>
        <button type="button" className="project-action" onClick={() => setReviewArchive(true)}>Review archived project</button>
        {reviewArchive && <SavedProjectReview id={id} onClose={() => setReviewArchive(false)}
          onSaved={() => { setReviewArchive(false); setReload(value => value + 1); }}
          onMoved={() => { setReviewArchive(false); setReload(value => value + 1); }} />}
      </div> : <>
        <header className="project-heading">
          <span className="project-heading__icon"><FaFolderOpen aria-hidden="true" /></span>
          <h2>{project.name}</h2>
          <div className="project-heading__end project-toolbar">
            <span role="status" className={'project-state ' + (dirty ? 'is-dirty' : '')}>{dirty ? <FaPen /> : <FaCheck />}{dirty ? 'Unsaved' : 'Saved'}</span>
            {needsReview
              ? <button type="button" className="operator-button operator-button--primary" disabled={!!busy} onClick={() => perform('review')}>Review changes</button>
              : <button type="button" className={'operator-button ' + (dirty ? 'operator-button--primary' : 'operator-button--ghost')} disabled={!!busy || !dirty || !canSave}
                onClick={() => perform('save')}><FaSave aria-hidden="true" />{busy === 'save' ? 'Saving…' : 'Save'}</button>}
            <button type="button" className={'operator-button ' + (dirty ? 'operator-button--ghost' : 'operator-button--primary')} disabled={!!busy || dirty} aria-label="Download project"
              onClick={() => perform('download')}><FaDownload aria-hidden="true" /> Download</button>
            <StationFilesPreview projectId={id} projectName={project.name} mode={mode} disabled={dirty || !!busy || needsReview} />
          </div>
        </header>
        {message && <p className="project-feedback" role="status">{message}</p>}
        {!snapshot.editable && <p className="project-feedback" role="status">Some saved numbers exceed browser precision. Download the project to view the exact values.</p>}
        {catalogRehearsalEnabled && snapshot.editable && <ProjectBenchAssignment name={project.name} saved={snapshot.saved} fleet={snapshot.config.fleet}
          onRefresh={() => perform('review')} disabled={dirty || !!busy} />}
        <h3 className="project-section-title">Aircraft <span>{snapshot.config.fleet.length}</span></h3>
        {snapshot.editable && <div className="project-fleet" aria-label="Project aircraft">
          <div className="project-fleet__head" aria-hidden="true"><span>Aircraft</span><span>Slot</span><span>Callsign</span></div>
          {snapshot.config.fleet.map(row => <ProjectAircraftRow key={row.hw_id} row={row}
            fields={edits.get(String(row.hw_id))} errors={validation.errors.get(String(row.hw_id))} disabled={!!busy} reviewed={reviewed}
            onEdit={(field, value) => edit(row, field, value)} onReset={field => edit(row, field, undefined)} />)}
        </div>}
        {removed.map(hwId => <p className="project-feedback" key={hwId}>Aircraft H{hwId} was removed.
          <button className="project-action" onClick={() => setEdits(current => {
            const next = new Map(current); next.delete(hwId); return next;
          })}>Discard this edit</button></p>)}
      </>}
    <ConfirmDialog open={confirmClose} appearance="console" title="Discard unsaved aircraft changes?" message="The previous aircraft settings will stay in the saved project." cancelLabel="Keep editing"
      confirmLabel="Discard" onCancel={() => setConfirmClose(false)} onConfirm={onClose} />
  </section>;
}
