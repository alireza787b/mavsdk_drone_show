import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FaChevronRight, FaMapMarkerAlt, FaNetworkWired, FaRegFileAlt } from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';
import { fetchGcsResource } from '../../services/gcsApiService';
import { ConfirmDialog, StatusBadge } from '../ui';

const endpoint = '/api/rehearsal/migration/preview';
const title = 'Preview station files';
const domains = {
  fleet: { label: 'Fleet', Icon: TbDrone, unit: 'aircraft', plural: 'aircraft' },
  swarm: { label: 'Swarm', Icon: FaNetworkWired, unit: 'assignment', plural: 'assignments' },
  origin: { label: 'Origin', Icon: FaMapMarkerAlt, unit: 'origin', plural: 'origins' },
};
const states = {
  ready: ['Ready', 'success'],
  empty: ['Empty', 'neutral'],
  missing: ['Missing', 'muted'],
  malformed: ['Malformed', 'danger'],
  ambiguous: ['Ambiguous', 'warning'],
  unsupported: ['Unsupported', 'warning'],
};
const comparisonLabels = {
  no_project: '',
  no_saved_plan: 'No saved plan to compare',
  unavailable: 'Comparison unavailable',
  same: 'Matches saved project',
  different: 'Differs from saved project',
};
const changeLabels = { station_only: 'Station only', saved_only: 'Saved project only', changed: 'Changed' };
const fieldLabels = { hw_id: 'Hardware ID', pos_id: 'Slot', ip: 'IP address', follow: 'Leader', x: 'X', y: 'Y', z: 'Z',
  lat: 'Latitude', lon: 'Longitude', alt: 'Altitude' };

const nonnegativeInteger = value => Number.isSafeInteger(value) && value >= 0;
const isHardwareId = value => nonnegativeInteger(value) || (typeof value === 'string' && /^[1-9]\d*$/.test(value));
const strings = values => Array.isArray(values) && values.every(value => typeof value === 'string');
const fieldLabel = field => Object.hasOwn(fieldLabels, field) ? fieldLabels[field] : field.replace(/[_-]/g, ' ');

function isPreview(data, projectId) {
  return data?.schema_version === 1 && ['real', 'sitl'].includes(data.mode)
    && data.project_id === (projectId || null) && (data.saved_revision === null || nonnegativeInteger(data.saved_revision))
    && Array.isArray(data.domains) && data.domains.length === Object.keys(domains).length
    && Object.keys(domains).every(key => data.domains.some(item => item?.domain === key))
    && data.domains.every(item => Object.hasOwn(states, item.state) && Object.hasOwn(comparisonLabels, item.comparison)
      && (item.count === null || nonnegativeInteger(item.count)) && strings(item.sources) && typeof item.detail === 'string'
      && (item.unsupported_fields === undefined || (Array.isArray(item.unsupported_fields)
        && item.unsupported_fields.every(field => typeof field?.field === 'string' && nonnegativeInteger(field.occurrences))))
      && nonnegativeInteger(item.difference_count) && Array.isArray(item.differences)
      && item.differences.length <= item.difference_count && item.differences.every(change => change
        && (change.hw_id === null || isHardwareId(change.hw_id)) && Object.hasOwn(changeLabels, change.change)
        && strings(change.fields)));
}

function PreviewDomain({ report }) {
  const { label, Icon, unit, plural } = domains[report.domain];
  const [state, tone] = states[report.state];
  const omitted = report.difference_count - report.differences.length;
  return (
    <li className="station-files-preview__domain">
      <div className="station-files-preview__summary">
        <h3><Icon aria-hidden="true" />{label}</h3>
        {report.count !== null && <span className="station-files-preview__count">
          {report.count} {report.count === 1 ? unit : plural}
        </span>}
        <StatusBadge tone={tone}>{state}</StatusBadge>
      </div>
      <div className="station-files-preview__details">
        {report.sources.length > 0 && <p><code>{report.sources.join(', ')}</code></p>}
        {report.detail && <p>{report.detail}</p>}
        {report.unsupported_fields?.length > 0 && <details>
          <summary><FaChevronRight aria-hidden="true" />Unsupported fields ({report.unsupported_fields.length})</summary>
          <ul className="station-files-preview__changes">
            {report.unsupported_fields.map(({ field, occurrences }) => <li key={field}>
              {fieldLabel(field)} · {occurrences} {occurrences === 1 ? 'occurrence' : 'occurrences'}
            </li>)}
          </ul>
        </details>}
        {comparisonLabels[report.comparison] && <p>{comparisonLabels[report.comparison]}</p>}
        {report.difference_count > 0 && <details>
          <summary><FaChevronRight aria-hidden="true" />Review differences ({report.difference_count})</summary>
          {report.differences.length > 0 && <ul className="station-files-preview__changes">
            {report.differences.map(change => <li key={change.hw_id ?? report.domain}>
              <strong>{change.hw_id === null ? label : 'H' + change.hw_id}</strong>
              {' · '}{changeLabels[change.change]}
              {change.fields.length > 0 && <span> · {change.fields.map(fieldLabel).join(', ')}</span>}
            </li>)}
          </ul>}
          {omitted > 0 && <p>{omitted} more {omitted === 1 ? 'difference' : 'differences'}</p>}
        </details>}
      </div>
    </li>
  );
}

function PreviewResults({ projectId, projectName }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const body = useRef(null);

  useEffect(() => {
    const controller = new AbortController();
    fetchGcsResource(endpoint, {
      signal: controller.signal,
      timeout: 8000,
      ...(projectId && { params: { project_id: projectId } }),
    }).then(({ data }) => {
      if (controller.signal.aborted) return;
      if (!isPreview(data, projectId)) throw new Error('Invalid station file preview');
      setReport(data);
    }).catch(failure => {
      if (controller.signal.aborted) return;
      const status = failure.response?.status;
      setError({ retry: !status || status === 429 || status >= 500 });
    });
    return () => controller.abort();
  }, [projectId, attempt]);

  return <div className="station-files-preview" ref={body} tabIndex={-1}>
    <p className="station-files-preview__context">
      {projectId ? <>{report ? 'Compared with' : 'Saved project'} <strong>{projectName}</strong>
        {report?.saved_revision != null && <> · r{report.saved_revision}</>}</> : <strong>Station file inventory</strong>}
      {report && <> · {report.mode === 'sitl' ? 'SITL' : 'Real mode'}</>}
    </p>
    {report ? <ul className="station-files-preview__domains">
      {report.domains.map(item => <PreviewDomain key={item.domain} report={item} />)}
    </ul> : error ? <div role="status">
      <p>Station file preview is unavailable.</p>
      {error.retry && <button type="button" className="operator-button operator-button--ghost" onClick={() => {
        body.current.focus({ preventScroll: true });
        setError(null);
        setAttempt(current => current + 1);
      }}>Retry</button>}
    </div> : <p role="status">Reading station files…</p>}
  </div>;
}

export default function StationFilesPreview({ projectId, projectName, disabled = false }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  if (process.env.REACT_APP_MIGRATION_PREVIEW !== 'true') return null;

  return <>
    <button type="button" className="operator-button operator-button--ghost" disabled={disabled}
      onClick={() => setOpen(true)}><FaRegFileAlt aria-hidden="true" />{title}</button>
    {open && <ConfirmDialog open appearance="console" title={title} cancelLabel="Close" onCancel={close}
      message={<PreviewResults projectId={projectId} projectName={projectName} />} />}
  </>;
}
