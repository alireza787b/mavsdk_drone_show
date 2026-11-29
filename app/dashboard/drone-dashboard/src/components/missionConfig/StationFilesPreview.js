import React, { useEffect, useRef, useState } from 'react';
import { FaChevronRight, FaMapMarkerAlt, FaNetworkWired, FaRegFileAlt } from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';
import { fetchBlobGcsResource, fetchGcsResource, importProjectCopy } from '../../services/gcsApiService';
import { browserUuid } from '../../utilities/browserUuid';
import { ConfirmDialog, StatusBadge } from '../ui';

const previewEndpoint = '/api/v1/system/projects/station/preview';
const bundleEndpoint = '/api/v1/system/projects/station/bundle';
const fieldPreviewLimit = 32;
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
const fieldLabels = { hw_id: 'Hardware ID', pos_id: 'Slot', ip: 'Aircraft address', follow: 'Leader', x: 'X', y: 'Y', z: 'Z',
  lat: 'Latitude', lon: 'Longitude', alt: 'Altitude' };

const nonnegativeInteger = value => Number.isSafeInteger(value) && value >= 0;
const isHardwareId = value => nonnegativeInteger(value) || (typeof value === 'string' && /^[1-9]\d*$/.test(value));
const strings = values => Array.isArray(values) && values.every(value => typeof value === 'string');
const isDigest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const fieldLabel = field => Object.hasOwn(fieldLabels, field) ? fieldLabels[field] : field.replace(/[_-]/g, ' ');

function isPreview(data, projectId, includeFields, mode) {
  return data?.schema_version === 1 && ['real', 'sitl'].includes(data.mode) && (!mode || data.mode === mode)
    && data.project_id === (projectId || null) && (data.saved_revision === null || nonnegativeInteger(data.saved_revision))
    && (data.snapshot_digest == null || (isDigest(data.snapshot_digest) && /^"backup:[0-9a-f]{64}"$/.test(data.candidate_etag)))
    && (data.can_review_custom_fields === undefined || typeof data.can_review_custom_fields === 'boolean')
    && (data.include_custom_fields === includeFields || (!includeFields && data.include_custom_fields === undefined))
    && Array.isArray(data.domains) && data.domains.length === Object.keys(domains).length
    && Object.keys(domains).every(key => data.domains.some(item => item?.domain === key))
    && data.domains.every(item => Object.hasOwn(states, item.state) && Object.hasOwn(comparisonLabels, item.comparison)
      && (item.count === null || nonnegativeInteger(item.count)) && strings(item.sources) && typeof item.detail === 'string'
      && (item.reviewed_fields === undefined || strings(item.reviewed_fields))
      && (item.unsupported_fields === undefined || (Array.isArray(item.unsupported_fields)
        && item.unsupported_fields.every(field => typeof field?.field === 'string' && nonnegativeInteger(field.occurrences))))
      && nonnegativeInteger(item.difference_count) && Array.isArray(item.differences)
      && item.differences.length <= item.difference_count && item.differences.every(change => change
        && (change.hw_id === null || isHardwareId(change.hw_id)) && Object.hasOwn(changeLabels, change.change)
        && strings(change.fields)));
}

function downloadFieldNames(report) {
  const url = URL.createObjectURL(new Blob([report.reviewed_fields.join('\n') + '\n'], { type: 'text/plain' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `station-${report.domain}-fields.txt`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function PreviewDomain({ report }) {
  const { label, Icon, unit, plural } = domains[report.domain];
  const [state, tone] = states[report.state];
  const omitted = report.difference_count - report.differences.length;
  const routine = report.state === 'ready' || report.state === 'empty';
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
        {!routine && report.detail && <p>{report.detail}</p>}
        {report.reviewed_fields?.length > 0 && <details>
          <summary><FaChevronRight aria-hidden="true" />Included fields ({report.reviewed_fields.length})</summary>
          <ul className="station-files-preview__changes">
            {report.reviewed_fields.slice(0, fieldPreviewLimit).map(field => <li key={field}><code>{field}</code></li>)}
          </ul>
          {report.reviewed_fields.length > fieldPreviewLimit && <button type="button" className="project-action"
            onClick={() => downloadFieldNames(report)}>Download all {report.reviewed_fields.length} field names</button>}
        </details>}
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

function StationSources({ reports }) {
  const rows = reports.filter(report => report.sources.length > 0);
  if (!rows.length) return null;
  return <details className="station-files-preview__details station-files-preview__sources">
    <summary><FaChevronRight aria-hidden="true" />Sources</summary>
    <ul className="station-files-preview__changes">
      {rows.map(({ domain, sources, state, detail }) => <li key={domain}>
        <strong>{domains[domain].label}</strong> · <code>{sources.join(', ')}</code>
        {['ready', 'empty'].includes(state) && detail && <p>{detail}</p>}
      </li>)}
    </ul>
  </details>;
}

function PreviewDialog({ title, projectId, projectName, mode, onClose, onSelect, onStation }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [includeFields, setIncludeFields] = useState(false);
  const [canReviewFields, setCanReviewFields] = useState(false);
  const [phase, setPhase] = useState('ready');
  const [message, setMessage] = useState('');
  const body = useRef(null);
  const request = useRef(null);

  useEffect(() => () => request.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    const params = { ...(projectId && { project_id: projectId }), ...(includeFields && { include_custom_fields: true }) };
    fetchGcsResource(previewEndpoint, {
      signal: controller.signal,
      timeout: 8000,
      ...(Object.keys(params).length && { params }),
    }).then(({ data }) => {
      if (controller.signal.aborted) return;
      if (!isPreview(data, projectId, includeFields, mode)) throw new Error('Invalid station setup preview');
      setReport(data);
      setCanReviewFields(Boolean(data.can_review_custom_fields || includeFields));
    }).catch(failure => {
      if (controller.signal.aborted) return;
      const status = failure.response?.status;
      setError({ retry: !status || status === 429 || status >= 500 });
    });
    return () => controller.abort();
  }, [projectId, attempt, includeFields, mode]);

  function reloadPreview() {
    body.current?.focus({ preventScroll: true });
    setReport(null);
    setError(null);
    setMessage('');
    setPhase('ready');
    setAttempt(current => current + 1);
  }

  const noAircraft = report?.domains.find(item => item.domain === 'fleet')?.count === 0;

  async function applyStationSetup() {
    if (request.current || !report?.snapshot_digest) return;
    const controller = new AbortController();
    request.current = controller;
    setPhase('busy');
    setMessage('');
    try {
      const { data: bundle } = await fetchBlobGcsResource(bundleEndpoint, {
        signal: controller.signal,
        timeout: 12000,
        params: {snapshot_digest: report.snapshot_digest, ...(includeFields && {include_custom_fields: true})},
      });
      if (controller.signal.aborted) return;
      if (bundle?.type !== 'application/zip' || !bundle.size) throw new Error('Invalid station snapshot');
      const id = browserUuid();
      await onSelect({ id, kind: 'station', candidateTag: report.candidate_etag }, async () => {
        const receipt = await importProjectCopy(id, bundle);
        if (receipt.data?.project?.project_id !== id || receipt.data.operational_adoption !== false) {
          throw new Error('Unconfirmed station import');
        }
      });
      if (!controller.signal.aborted) onClose();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error.response?.status === 409) {
        setPhase('changed');
        setMessage('Station setup changed. Review the updated setup.');
      } else {
        setPhase('ready');
        setMessage('Could not prepare station settings. Try again.');
      }
    } finally {
      request.current = null;
    }
  }
  const canSave = onSelect && (phase === 'changed' || phase === 'busy' || report?.snapshot_digest);
  const label = phase === 'changed' ? 'Review updated setup' : noAircraft ? 'Start empty' : 'Use station setup';
  return <ConfirmDialog open appearance="console" title={title} cancelLabel="Close" onCancel={onClose}
    busy={phase === 'busy'} confirmLabel={label} onConfirm={canSave ? (phase === 'changed' ? reloadPreview : applyStationSetup) : undefined}
    message={<div className="station-files-preview" ref={body} tabIndex={-1}>
    <p className="station-files-preview__context">
      {projectId ? <>{report ? 'Compared with' : 'Saved project'} <strong>{projectName}</strong>
        {report?.saved_revision != null && <> · r{report.saved_revision}</>}</> : <strong>Station setup inventory</strong>}
      {report && <> · {report.mode === 'sitl' ? 'SITL' : 'Real mode'}</>}
    </p>
    {report ? <>
      <ul className="station-files-preview__domains">
        {report.domains.map(item => <PreviewDomain key={item.domain} report={item} />)}
      </ul>
      <StationSources reports={report.domains} />
    </> : error ? <div role="status">
      <p>Station setup preview is unavailable.</p>
      {error.retry && <button type="button" className="operator-button operator-button--ghost" onClick={() => {
        body.current?.focus({ preventScroll: true });
        setError(null);
        setAttempt(current => current + 1);
      }}>Retry</button>}
    </div> : <p role="status">Reading station setup…</p>}
    {canReviewFields && <label className="station-files-preview__include">
      <input type="checkbox" checked={includeFields} disabled={!report || phase !== 'ready'} onChange={event => {
        setReport(null);
        setError(null);
        setMessage('');
        setIncludeFields(event.target.checked);
      }} /> Include additional fields
    </label>}
    {onSelect && report && !report.snapshot_digest && (!canReviewFields || includeFields) &&
      <button type="button" className="project-action" onClick={onStation}>Inspect station settings</button>}
    {message && <p role="status">{message}</p>}
  </div>} />;
}

export default function StationFilesPreview({ projectId, projectName, mode, disabled=false, onSelect, onStation, openDialog=false, onClose }) {
  const [open,setOpen]=useState(false);
  const title=onSelect ? 'Review station setup' : 'Compare station setup';
  function close() {setOpen(false);onClose?.();}
  return <>
    {!openDialog && <button type="button" disabled={disabled} className={'operator-button '+(onSelect?'operator-button--primary':'operator-button--ghost')}
      onClick={()=>setOpen(true)}><FaRegFileAlt aria-hidden="true" />{onSelect ? 'Use station setup' : title}</button>}
    {(openDialog || open) && <PreviewDialog title={title} projectId={projectId} projectName={projectName} mode={mode}
      onClose={close} onSelect={onSelect} onStation={onStation} />}
  </>;
}
