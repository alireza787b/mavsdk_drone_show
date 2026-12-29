import { ActionButton } from './ui/ActionButton';
import React from 'react';
import { Link } from 'react-router-dom';
import { MdFileDownload, MdFolderOpen } from 'react-icons/md';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { buildCustomShowSourceUrl, GCS_ROUTE_KEYS } from '../services/gcsApiService';
import CustomShowPreview from './CustomShowPreview';
import ShowInstallation from './ShowInstallation';
import ImportSection from './ImportSection';
import ShowMetrics from './ShowMetrics';

const COLUMNS = ['t', 'px', 'py', 'pz', 'vx', 'vy', 'vz', 'ax', 'ay', 'az', 'yaw', 'mode'];

export default function CustomShowDesign({ station, refreshKey, onRefresh }) {
  const { data: info, error } = useGcsResourcePolling(`${GCS_ROUTE_KEYS.customShowInfo}?view=design`, 15000, refreshKey);
  if (!info || !['project', 'station'].includes(info.source)) {
    const message = error?.response?.status === 403 ? 'Sign in as a project administrator to edit this path.'
      : error || info ? 'Could not read the custom path.' : 'Loading custom path…';
    return <div className="show-design__feedback" role="status">{message}
      {(error || info) && <ActionButton pendingLabel="Checking…" className="operator-button" onClick={onRefresh}>Retry</ActionButton>}
    </div>;
  }
  const project = info.source === 'project';
  const noProject = project && !info.project_id;
  const target = JSON.stringify([info.project_id, info.workspace_generation, info.show_revision, station?.exists, station?.sha256]);
  return <div className="show-design custom-show-design">
    <header className="show-design__header"><div>
      <span className="drone-show-workspace__eyebrow">{project ? 'Project CSV' : 'Station CSV'} · local frame</span>
      <h2>{noProject ? <Link to="/mission-config">Set up Mission Config</Link> : info.exists ? info.filename : 'Import a custom path'}</h2>
    </div>{project && <ShowInstallation target={target} onRefresh={onRefresh} />}</header>
    {!noProject && <>
      <ImportSection workspace={info} format="custom" onRefresh={onRefresh}>
        {info.exists && project && <a href={buildCustomShowSourceUrl(info)} download={info.filename}>
          <MdFileDownload aria-hidden="true" />Download CSV</a>}
      </ImportSection>
      {info.exists && <div className="show-design__review">
        <CustomShowPreview info={info} refreshKey={refreshKey} onRefresh={onRefresh} />
        <ShowMetrics custom={info} />
      </div>}
      <details className="show-design__disclosure"><summary>CSV format</summary>
        <p>One local path from each selected aircraft’s launch point.</p>
        <code>{(info.required_columns || COLUMNS).join(', ')}</code>
        {info.exists && <p>{info.row_count} samples</p>}
      </details>
      <nav className="show-design__links" aria-label="Related show tools">
        <Link to={project ? '/mission-config' : '/mission-config?station=1'}><MdFolderOpen aria-hidden="true" />Mission Config</Link>
        <Link to="/drone-show?tab=setup">Skybrush show</Link>
      </nav>
    </>}
  </div>;
}
