import React, { useEffect, useRef, useState } from 'react';
import { FaArrowLeft, FaCheck, FaDownload, FaFolderOpen, FaPen, FaSave } from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';
import { downloadProjectBundle, getSavedConfiguration, reviewSavedProject, saveProjectConfiguration } from '../../services/gcsApiService';
import { catalogRehearsalEnabled } from '../../features/fleet-ops/ReconnectRehearsalContext';
import { ConfirmDialog } from '../ui';
import SavedProjectReview from './SavedProjectReview';
import ProjectBenchAssignment from './ProjectBenchAssignment';
import StationFilesPreview from './StationFilesPreview';

function readConfiguration(response, id) {
  const { data, headers } = response;
  const config = data?.configuration?.payload?.data;
  if (!headers?.etag || data?.metadata?.project_id !== id || data.operational_adoption !== false ||
    !Array.isArray(config?.fleet) || !Array.isArray(config.swarm)) {
    throw new Error('Incomplete project configuration');
  }
  const { desired_revision: revision, desired_digest: digest } = data.metadata;
  const saved = Number.isSafeInteger(revision) && revision > 0 && typeof digest === 'string' && /^[0-9a-f]{64}$/.test(digest)
    ? { project_id: id, revision, digest } : null;
  return { config, tag: headers.etag, saved };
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

export default function ProjectAircraftEditor({ id, onClose }) {
  const [snapshot, setSnapshot] = useState(null);
  const [project, setProject] = useState(null);
  const [edits, setEdits] = useState({});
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
  const dirty = Object.keys(edits).length > 0;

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

  function edit(row, value) {
    setEdits(previous => {
      const next = { ...previous };
      if (value === (row.callsign || '')) delete next[row.hw_id];
      else next[row.hw_id] = value;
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
        // Preserve each typed callsign, merge it only into a new server snapshot.
        setEdits(current => Object.fromEntries(Object.entries(current).filter(([hwId, value]) => {
          const row = next.config.fleet.find(item => String(item.hw_id) === hwId);
          return !row || value !== (row.callsign || '');
        })));
        setNeedsReview(false);
        setReviewed(true);
      } else {
        const fleet = snapshot.config.fleet.map(row => Object.hasOwn(edits, row.hw_id)
          ? { ...row, callsign: edits[row.hw_id] } : row);
        const next = readConfiguration(await saveProjectConfiguration(id, { ...snapshot.config, fleet }, snapshot.tag), id);
        if (signal.aborted) return;
        setSnapshot(next);
        setEdits({});
        setReviewed(false);
        setMessage('');
      }
      return true;
    } catch (error) {
      if (signal.aborted) return;
      const status = error.response?.status;
      if (action === 'save' && status !== 422) {
        setNeedsReview(true);
        setMessage([409, 412, 428].includes(status) ? 'Project changed. Your edits are here.' : 'Save unconfirmed. Check the saved copy.');
      } else {
        setMessage(action === 'download' ? status === 413 ? 'Project exceeds the browser download limit.' : 'Download failed. Try again.'
          : action === 'review' ? 'Could not check the saved copy. Try again.' : 'Check the callsign and try again.');
      }
      return false;
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy('');
    }
  }

  const removed = snapshot ? Object.keys(edits).filter(hwId => !snapshot.config.fleet.some(row => String(row.hw_id) === hwId)) : [];
  const missing = removed.length > 0;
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
              : <button type="button" className={'operator-button ' + (dirty ? 'operator-button--primary' : 'operator-button--ghost')} disabled={!!busy || !dirty || missing}
                onClick={() => perform('save')}><FaSave aria-hidden="true" />{busy === 'save' ? 'Saving…' : 'Save'}</button>}
            <button type="button" className={'operator-button ' + (dirty ? 'operator-button--ghost' : 'operator-button--primary')} disabled={!!busy || dirty} aria-label="Download project"
              onClick={() => perform('download')}><FaDownload aria-hidden="true" /> Download</button>
            <StationFilesPreview projectId={id} projectName={project.name} disabled={dirty || !!busy || needsReview} />
          </div>
        </header>
        {message && <p className="project-feedback" role="status">{message}</p>}
        {catalogRehearsalEnabled && <ProjectBenchAssignment name={project.name} saved={snapshot.saved} fleet={snapshot.config.fleet}
          onRefresh={() => perform('review')} disabled={dirty || !!busy} />}
        <h3 className="project-section-title">Aircraft <span>{snapshot.config.fleet.length}</span></h3>
        <div className="project-fleet" aria-label="Project aircraft">
          <div className="project-fleet__head" aria-hidden="true"><span>Aircraft</span><span>Slot</span><span>Callsign</span></div>
          {snapshot.config.fleet.map(row => <div className="project-fleet__row" key={row.hw_id}>
            <span className="project-aircraft-id"><TbDrone aria-hidden="true" /> H{row.hw_id}</span>
            <span className="project-slot">P{row.pos_id}</span>
            <label><input aria-label={'Callsign for aircraft ' + row.hw_id} maxLength={64} disabled={!!busy}
              value={edits[row.hw_id] ?? row.callsign ?? ''} onChange={event => edit(row, event.target.value)} />
              {reviewed && Object.hasOwn(edits, row.hw_id) && <small>Saved value: {row.callsign || 'Empty'}</small>}
            </label>
          </div>)}
        </div>
        {removed.map(hwId => <p className="project-feedback" key={hwId}>Aircraft H{hwId} was removed · {edits[hwId]}{' '}
          <button className="project-action" onClick={() => setEdits(current => {
            const next = { ...current }; delete next[hwId]; return next;
          })}>Discard this edit</button></p>)}
      </>}
    <ConfirmDialog open={confirmClose} appearance="console" title="Discard unsaved callsigns?" message="Your saved project will keep its previous callsigns." cancelLabel="Keep editing"
      confirmLabel="Discard" onCancel={() => setConfirmClose(false)} onConfirm={onClose} />
  </section>;
}
