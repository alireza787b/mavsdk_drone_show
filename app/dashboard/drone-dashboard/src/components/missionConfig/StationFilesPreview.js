import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FaChevronRight, FaMapMarkerAlt, FaNetworkWired, FaRegFileAlt } from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';
import { buildGcsUrl, fetchBlobGcsResource, fetchGcsResource, getProjectImport, importProjectCopy } from '../../services/gcsApiService';
import { browserUuid } from '../../utilities/browserUuid';
import { ConfirmDialog, StatusBadge } from '../ui';

const previewEndpoint = '/api/rehearsal/migration/preview';
const bundleEndpoint = '/api/rehearsal/migration/bundle';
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
const fieldLabels = { hw_id: 'Hardware ID', pos_id: 'Slot', ip: 'IP address', follow: 'Leader', x: 'X', y: 'Y', z: 'Z',
  lat: 'Latitude', lon: 'Longitude', alt: 'Altitude' };

const nonnegativeInteger = value => Number.isSafeInteger(value) && value >= 0;
const isHardwareId = value => nonnegativeInteger(value) || (typeof value === 'string' && /^[1-9]\d*$/.test(value));
const strings = values => Array.isArray(values) && values.every(value => typeof value === 'string');
const isDigest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value);
const fieldLabel = field => Object.hasOwn(fieldLabels, field) ? fieldLabels[field] : field.replace(/[_-]/g, ' ');

function pendingKey(mode) {
  if (process.env.REACT_APP_MIGRATION_PREVIEW !== 'true' || !['real', 'sitl'].includes(mode)) return null;
  const origin = new URL(buildGcsUrl(previewEndpoint), window.location.href).origin;
  return `mds:station-snapshot:${origin}:${mode}`;
}

function readPending(key) {
  if (!key) return null;
  try {
    const job = JSON.parse(window.sessionStorage.getItem(key));
    if (/^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/.test(job?.id)
      && isDigest(job.digest) && typeof job.includeFields === 'boolean') return job;
  } catch {
    // The in-memory receipt is available when a browser disallows storage.
  }
  return null;
}

function writePending(pending, key, job) {
  pending.current = job;
  if (!key) return;
  try {
    if (job) window.sessionStorage.setItem(key, JSON.stringify(job));
    else window.sessionStorage.removeItem(key);
  } catch {
    // A storage failure must not interrupt receipt lookup in this session.
  }
}

function isPreview(data, projectId, includeFields, mode) {
  return data?.schema_version === 1 && ['real', 'sitl'].includes(data.mode) && (!mode || data.mode === mode)
    && data.project_id === (projectId || null) && (data.saved_revision === null || nonnegativeInteger(data.saved_revision))
    && (data.snapshot_digest == null || isDigest(data.snapshot_digest))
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

function SourceFiles({ reports }) {
  const rows = reports.filter(report => report.sources.length > 0);
  if (!rows.length) return null;
  return <details className="station-files-preview__details station-files-preview__sources">
    <summary><FaChevronRight aria-hidden="true" />Source files</summary>
    <ul className="station-files-preview__changes">
      {rows.map(({ domain, sources, state, detail }) => <li key={domain}>
        <strong>{domains[domain].label}</strong> · <code>{sources.join(', ')}</code>
        {['ready', 'empty'].includes(state) && detail && <p>{detail}</p>}
      </li>)}
    </ul>
  </details>;
}

function PreviewDialog({ title, projectId, projectName, mode, onClose, onSaved, pending, storageKey }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [includeFields, setIncludeFields] = useState(pending.current?.includeFields ?? false);
  const [canReviewFields, setCanReviewFields] = useState(false);
  const [phase, setPhase] = useState(pending.current ? 'check' : 'ready');
  const [message, setMessage] = useState(pending.current ? 'Check whether the project was saved.' : '');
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
      if (!isPreview(data, projectId, includeFields, mode)) throw new Error('Invalid station file preview');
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

  async function saveCopy(check = false) {
    if (request.current) return;
    let job = pending.current;
    const recovering = Boolean(job);
    if (!check && !job && report?.snapshot_digest) {
      try {
        job = { id: browserUuid(), digest: report.snapshot_digest, includeFields };
      } catch {
        setMessage('Could not prepare the copy. Reload and try again.');
        return;
      }
    }
    if (!job) return;
    const controller = new AbortController();
    request.current = controller;
    setPhase('busy');
    setMessage(check ? 'Checking saved projects…' : 'Saving an inactive project…');
    let importing = false;
    try {
      let receipt;
      if (check) {
        receipt = await getProjectImport(job.id);
      } else {
        const { data: bundle } = await fetchBlobGcsResource(bundleEndpoint, {
          signal: controller.signal,
          timeout: 8000,
          params: { snapshot_digest: job.digest, ...(job.includeFields && { include_custom_fields: true }) },
        });
        if (controller.signal.aborted) return;
        if (bundle?.type !== 'application/zip' || !bundle.size) throw new Error('Invalid station snapshot archive');
        importing = true;
        writePending(pending, storageKey, job);
        receipt = await importProjectCopy(job.id, bundle);
      }
      if (controller.signal.aborted) return;
      const { data } = receipt;
      if (data?.project?.project_id !== job.id || data.operational_adoption !== false) {
        throw new Error('Missing station project receipt');
      }
      writePending(pending, storageKey, null);
      onSaved(job.id);
    } catch (failure) {
      if (controller.signal.aborted) return;
      const status = failure.response?.status;
      if (check && status === 404) {
        setPhase('retry');
        setMessage('No saved copy found yet. You can try saving again.');
      } else if (importing && status === 429) {
        setPhase('retry');
        setMessage('Imports are busy. Try again shortly.');
      } else if (recovering && (status === 401 || status === 403)) {
        setPhase('check');
        setMessage('Sign in again, then check for the saved copy.');
      } else if (status === 401 || status === 403 || (importing && [413, 415, 422].includes(status))) {
        writePending(pending, storageKey, null);
        setPhase('ready');
        setMessage(status === 401 || status === 403 ? 'Saving is unavailable for this session.' : 'The station snapshot could not be imported.');
      } else if (!check && !importing && status === 409) {
        writePending(pending, storageKey, null);
        setPhase('changed');
        setMessage('Station files changed. Review the updated snapshot.');
      } else if (check || importing) {
        setPhase('check');
        setMessage('Could not confirm the save. Check for the saved copy.');
      } else {
        setPhase(pending.current ? 'retry' : 'ready');
        setMessage('Could not prepare the station snapshot. Try again.');
      }
    } finally {
      request.current = null;
    }
  }

  const canSave = onSaved && (phase === 'check' || phase === 'retry' || phase === 'changed' || phase === 'busy' || report?.snapshot_digest);
  const confirmLabel = { check: 'Check saved copy', retry: 'Try again', changed: 'Review updated snapshot' }[phase] || 'Save as new project';
  return <ConfirmDialog open appearance="console" title={title} cancelLabel="Close" onCancel={onClose}
    busy={phase === 'busy'} confirmLabel={confirmLabel}
    onConfirm={canSave ? () => phase === 'changed' ? reloadPreview() : saveCopy(phase === 'check') : undefined}
    message={<div className="station-files-preview" ref={body} tabIndex={-1}>
    <p className="station-files-preview__context">
      {projectId ? <>{report ? 'Compared with' : 'Saved project'} <strong>{projectName}</strong>
        {report?.saved_revision != null && <> · r{report.saved_revision}</>}</> : <strong>Station file inventory</strong>}
      {report && <> · {report.mode === 'sitl' ? 'SITL' : 'Real mode'}</>}
    </p>
    {report ? <>
      <ul className="station-files-preview__domains">
        {report.domains.map(item => <PreviewDomain key={item.domain} report={item} />)}
      </ul>
      <SourceFiles reports={report.domains} />
    </> : error ? <div role="status">
      <p>Station file preview is unavailable.</p>
      {error.retry && <button type="button" className="operator-button operator-button--ghost" onClick={() => {
        body.current?.focus({ preventScroll: true });
        setError(null);
        setAttempt(current => current + 1);
      }}>Retry</button>}
    </div> : <p role="status">Reading station files…</p>}
    {canReviewFields && <label className="station-files-preview__include">
      <input type="checkbox" checked={includeFields} disabled={!report || phase !== 'ready'} onChange={event => {
        setReport(null);
        setError(null);
        setMessage('');
        setIncludeFields(event.target.checked);
      }} /> Include additional fields
    </label>}
    {onSaved && report?.snapshot_digest && phase === 'ready' && <p>Save an inactive copy in Project Setup.</p>}
    {onSaved && report?.snapshot_digest === null && phase === 'ready' && (!canReviewFields || includeFields)
      && <p>Resolve the reported issues in Mission Config before saving a copy.</p>}
    {message && <p role="status">{message}</p>}
  </div>} />;
}

export default function StationFilesPreview({ projectId, projectName, mode, disabled = false, onSaved }) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);
  const storageKey = onSaved ? pendingKey(mode) : null;
  const pending = useMemo(() => ({ current: readPending(storageKey) }), [storageKey]);
  const title = onSaved ? 'Review station snapshot' : 'Preview station files';
  if (process.env.REACT_APP_MIGRATION_PREVIEW !== 'true') return null;

  return <>
    <button type="button" className="operator-button operator-button--ghost" disabled={disabled}
      onClick={() => setOpen(true)}><FaRegFileAlt aria-hidden="true" />{title}</button>
    {open && <PreviewDialog title={title} projectId={projectId} projectName={projectName} mode={mode} onClose={close}
      onSaved={onSaved && (id => { close(); onSaved(id); })} pending={pending} storageKey={storageKey} />}
  </>;
}
