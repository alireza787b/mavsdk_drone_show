import { ActionButton } from './ui/ActionButton';
import React, { useState } from 'react';
import { Link } from 'react-router-dom';
import { MdFolderOpen } from 'react-icons/md';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { GCS_ROUTE_KEYS } from '../services/gcsApiService';
import ShowMetrics from './ShowMetrics';
import ImportSection from './ImportSection';
import VisualizationSection from './VisualizationSection';
import ExportSection from './ExportSection';
import ShowPlotImage from './ShowPlotImage';
import ShowInstallation from './ShowInstallation';

export default function ShowDesignSetup({ revision, onRefresh, station }) {
  const { data, error } = useGcsResourcePolling(`${GCS_ROUTE_KEYS.showWorkspace}?view=design`, 15000, revision);
  const [details, setDetails] = useState(false);
  if (!data || !['station', 'project'].includes(data.source) || !data.package) {
    const failed = Boolean(error || data);
    const denied = error?.response?.status === 403;
    return <div className="show-design__feedback" role="status">
      {denied ? 'Sign in as a project administrator to edit this show.' : failed ? 'Could not read the show workspace.' : 'Loading show…'}
      {failed && <ActionButton pendingLabel="Checking…" className="operator-button" onClick={onRefresh}>Retry</ActionButton>}
    </div>;
  }
  const project = data.source === 'project';
  const noProject = project && !data.project_id;
  const target = JSON.stringify([data.project_id, data.workspace_generation, data.show_revision, station?.package?.available, station?.package?.content_revision, station?.plots?.revision]);
  const info = data.package;
  const preview = data.plots?.filenames?.includes('combined_drone_paths.jpg');
  return <section className="show-design" aria-label={project ? 'Project show' : 'Station show'}>
    <header className="show-design__header">
      <div>
        <span className="drone-show-workspace__eyebrow">{project ? 'Project show' : 'Station show'}</span>
        <h2>{noProject ? <Link to="/mission-config">Set up Mission Config</Link> : info.available ? info.filename || info.name || 'Imported show' : 'Import a Skybrush show'}</h2>
      </div>
      {project && <ShowInstallation format="skybrush" target={target} onRefresh={onRefresh} />}
    </header>
    {!noProject && <>
      <ImportSection workspace={data} onRefresh={onRefresh} />
      {info.available && <>
        <div className="show-design__review">
          {preview ? <figure className="show-design__preview">
            <ShowPlotImage expandable filename="combined_drone_paths.jpg" alt="Show preview" plots={data.plots} workspace={data} />
          </figure> : <p role="status">Plot unavailable.</p>}
          <ShowMetrics workspace={data} />
        </div>
        {project && <details className="show-design__disclosure">
          <summary>Show slots <span>{info.slots?.length ?? 0}</span></summary>
          <table className="show-design__slots"><thead><tr><th>Show slot</th><th>Planned aircraft</th></tr></thead>
            <tbody>{(info.slots || []).map(slot => <tr key={slot.pos_id}><th scope="row">P{slot.pos_id}</th>
              <td>{slot.hw_id == null ? 'Unassigned' : <Link to={`/mission-config?drone=${encodeURIComponent(slot.hw_id)}`}>
                H{slot.hw_id}{slot.callsign ? ` · ${slot.callsign}` : ''}</Link>}</td></tr>)}</tbody>
          </table>
        </details>}
        <details className="show-design__disclosure" onToggle={event => setDetails(event.currentTarget.open)}>
          <summary>Plots and analysis</summary>
          {details && <VisualizationSection key={`${data.project_id || 'station'}/${data.show_revision || data.plots?.revision}`}
            workspace={data} />}
        </details>
        <ExportSection workspace={data} />
      </>}
      <nav className="show-design__links" aria-label="Related show tools">
        <Link to={project ? '/mission-config' : '/mission-config?station=1'}><MdFolderOpen aria-hidden="true" />Mission Config</Link>
        <Link to="/custom-show?tab=setup">Custom CSV</Link>
      </nav>
    </>}
  </section>;
}
