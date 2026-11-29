import React, { useEffect, useRef, useState } from 'react';
import { FaArchive, FaArrowRight, FaChevronRight, FaEllipsisH, FaFolder, FaFolderOpen, FaSatelliteDish } from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';
import { fetchGcsResource, getProjectImport, GCS_ROUTE_KEYS, importProjectCopy } from '../../services/gcsApiService';
import ProjectImport from './ProjectImport';
import SavedProjectReview from './SavedProjectReview';
import ProjectAircraftEditor from './ProjectAircraftEditor';
import StationFilesPreview from './StationFilesPreview';
import '../../styles/ProjectSetup.css';

// Stable import identity for this version of the bundled sample on each station.
const SAMPLE_IMPORT_ID = '29dc4507-b010-4ec8-ad4b-4b31027e5201';

function ProjectShelf({ mode, onProject, onStation }) {
  const [archived, setArchived] = useState(false);
  const [reload, setReload] = useState(0);
  const [rows, setRows] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [sampleBusy, setSampleBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [review, setReview] = useState(null);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    setRows(null);
    setLoadError(false);
    const route = archived ? GCS_ROUTE_KEYS.projectLibrary + '?archived=true' : GCS_ROUTE_KEYS.projectLibrary;
    fetchGcsResource(route, { signal: controller.signal, timeout: 8000 }).then(({ data }) => {
      if (!Array.isArray(data.projects) || !data.projects.every(item => item.project_id && item.name)) {
        throw new Error('Invalid project list');
      }
      if (!controller.signal.aborted) setRows(data.projects);
    }).catch(() => { if (!controller.signal.aborted) setLoadError(true); });
    return () => controller.abort();
  }, [archived, reload]);

  async function openSample() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setSampleBusy(true);
    setMessage('');
    try {
      let receipt;
      try {
        receipt = await getProjectImport(SAMPLE_IMPORT_ID);
      } catch (error) {
        if (error.response?.status !== 404) throw error;
        const file = await fetch((process.env.PUBLIC_URL || '') + '/project-sample.zip', { signal: controller.signal });
        if (!file.ok) throw new Error('Sample file unavailable');
        const bytes = await file.blob();
        if (controller.signal.aborted) return;
        receipt = await importProjectCopy(SAMPLE_IMPORT_ID, bytes);
      }
      if (receipt?.data?.project?.project_id !== SAMPLE_IMPORT_ID || receipt.data.operational_adoption !== false) {
        throw new Error('Missing sample receipt');
      }
      if (!controller.signal.aborted) onProject(SAMPLE_IMPORT_ID);
    } catch {
      if (!controller.signal.aborted) setMessage('Could not open the sample. Try again.');
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setSampleBusy(false);
    }
  }

  const totals = new Map();
  const seen = new Map();
  for (const item of rows || []) totals.set(item.name, (totals.get(item.name) || 0) + 1);
  return <section className="project-setup" aria-label="Project library">
    <header className="project-heading">
      <span className="project-heading__icon"><FaFolderOpen aria-hidden="true" /></span>
      <h2>{archived ? 'Archived projects' : 'Saved projects'}</h2>
      <div className="project-station-scope project-heading__end">
        <small>Active station</small>
        <button type="button" className="project-action" onClick={onStation}>
          <FaSatelliteDish aria-hidden="true" /> Mission Config
        </button>
      </div>
    </header>
    {loadError ? <p className="project-feedback" role="status">Projects unavailable.
      <button className="project-action" onClick={() => setReload(value => value + 1)}>Retry</button></p>
      : !rows ? <p role="status">Loading projects…</p>
      : rows.length ? <ul className="project-library-list">{rows.map(project => {
        const copy = (seen.get(project.name) || 0) + 1;
        seen.set(project.name, copy);
        const label = project.name + (totals.get(project.name) > 1 ? ' · copy ' + copy : '');
        return <li key={project.project_id}>
          <button className="project-open" onClick={() => archived ? setReview(project.project_id) : onProject(project.project_id)}
            aria-label={(archived ? 'Review ' : 'Open ') + label}>
            <FaFolder aria-hidden="true" /><strong>{label}</strong><FaChevronRight aria-hidden="true" />
          </button>
          {!archived && <button className="project-icon" onClick={() => setReview(project.project_id)}
            title={'Manage ' + label} aria-label={'Manage ' + label}><FaEllipsisH aria-hidden="true" /></button>}
        </li>;
      })}</ul> : <div className="project-empty"><TbDrone aria-hidden="true" /><h3>{archived ? 'No archived projects' : 'Open your first project'}</h3></div>}
    <div className="project-actions">
      {!archived && <ProjectImport onSaved={item => onProject(item.project_id)} sampleBusy={sampleBusy} openSample={(
        <button className={'operator-button ' + (!rows?.length ? 'operator-button--primary' : 'operator-button--ghost')}
          type="button" disabled={sampleBusy} onClick={openSample}><TbDrone aria-hidden="true" />{sampleBusy ? 'Opening…' : 'Open sample'}</button>
      )} />}
      {!archived && <StationFilesPreview mode={mode} onSaved={onProject} />}
      <button type="button" className="project-icon project-actions__end" title={archived ? 'Saved projects' : 'Archived projects'}
        aria-label={archived ? 'Show saved projects' : 'Show archived projects'}
        onClick={() => { setMessage(''); setArchived(!archived); }}>{archived ? <FaArrowRight /> : <FaArchive />}</button>
    </div>
    {message && <p role="status" className="project-feedback">{message}</p>}
    {review && <SavedProjectReview id={review} onClose={() => setReview(null)}
      onSaved={() => { setReview(null); setReload(value => value + 1); }}
      onMoved={() => { setReview(null); setReload(value => value + 1); }} />}
  </section>;
}

export default function ProjectSetup({ projectId, mode, onProject, onStation }) {
  return projectId
    ? <ProjectAircraftEditor key={projectId} id={projectId} mode={mode} onClose={() => onProject(null)} />
    : <ProjectShelf mode={mode} onProject={onProject} onStation={onStation} />;
}
