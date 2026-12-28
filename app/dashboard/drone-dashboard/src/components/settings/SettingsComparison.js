import { ActionButton } from '../ui/ActionButton';
import React, { useEffect, useRef, useState } from 'react';
import { getFleetNodeEnvResponse, getModeSettingsPreset, getSettingsUpgrade } from '../../services/gcsApiService';
import { listFleetCandidates } from '../../services/fleetEnrollmentApiService';
import { compareSettings, importedSnapshot, settingsSnapshot } from '../../utilities/settingsComparison';

const MAX_FILE_BYTES = 1024 * 1024;

function valueLabel(value) {
  if (!value) return 'Missing';
  if (value.status) return value.status;
  return `${value.text}${value.unit ? ` ${value.unit}` : ''}${value.source === 'Inherited' ? ' · inherited' : ''}`;
}

async function modeSnapshot(mode, scope, signal) {
  const { data } = await getModeSettingsPreset(mode, scope, signal);
  if (!data?.project_id || !Array.isArray(data.settings) || data.profile?.scope !== scope) {
    throw new Error(`${mode.toUpperCase()} project unavailable.`);
  }
  const snapshot = settingsSnapshot(data.settings, data.profile.entries, { explicitOnly: true });
  for (const key of data.unverified_keys || []) snapshot.set(key, { status: 'Unknown' });
  return { label: `${mode.toUpperCase()} · ${data.project_name}`, snapshot };
}

async function receiverSnapshot(receiver, schema, signal) {
  const { data } = await getFleetNodeEnvResponse(receiver.hw_id, { signal });
  if (data?.node_uuid !== receiver.node_uuid || data?.summary?.runtime_mode !== receiver.runtime_mode ||
      String(data.hw_id) !== String(receiver.hw_id) || !data.revision || !Array.isArray(data.values)) {
    throw new Error('Enrolled aircraft identity could not be verified.');
  }
  const snapshot = settingsSnapshot(schema, Object.fromEntries(data.values.map(value => [value.name, value])));
  for (const key of data.unknown_keys || []) if (!snapshot.has(key)) snapshot.set(key, { status: 'Unknown' });
  return { label: `H${receiver.hw_id} · ${receiver.hostname || receiver.node_uuid}`, snapshot };
}

function UpgradeResult({ review }) {
  const [all, setAll] = useState(false);
  const source = ref => ref ? `${ref.software_version} · ${ref.source_commit.slice(0, 10)}` : 'Unavailable';
  const visible = review.rows.filter(row => all || row.change !== 'Unchanged');
  return <section aria-label="Upgrade review"><p role="status">Previous · {source(review.previous)} / Current · {source(review.current)}</p>
    {review.rows.some(row => row.change === 'Unchanged') && <label className="settings-comparison__toggle"><input type="checkbox" checked={all} onChange={event => setAll(event.target.checked)} /> Show unchanged</label>}
    <dl>{visible.map(row => <div key={row.name} className="settings-comparison__row"><dt>{row.title} · {row.change}</dt>
      <dd>Previous default · {String(row.before ?? 'Unavailable')}</dd><dd>Current default · {String(row.after ?? 'Unavailable')}</dd>
      <dd>Project override · {row.override_present ? String(row.override ?? 'Value withheld') : 'None'}</dd>{row.replacement && <dd>Replacement · {row.replacement}</dd>}
    </div>)}</dl></section>;
}

function CompareInputs({ registry }) {
  const [kind, setKind] = useState('modes');
  const [scope, setScope] = useState('node');
  const [receivers, setReceivers] = useState([]);
  const [selection, setSelection] = useState(['', '']);
  const [files, setFiles] = useState([null, null]);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [showSame, setShowSame] = useState(false);
  const current = useRef(null);
  useEffect(() => () => current.current?.abort(), []);
  useEffect(() => {
    if (kind !== 'aircraft') return undefined;
    const controller = new AbortController();
    listFleetCandidates({ includeInactive: true, signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setReceivers((data?.candidates || []).filter(r => r.registration_state === 'accepted' && r.node_uuid && r.candidate_id));
    }).catch(() => { if (!controller.signal.aborted) setError('Enrollment unavailable.'); });
    return () => controller.abort();
  }, [kind]);
  function reset() {
    current.current?.abort();
    setBusy(false); setResult(null); setError(''); setShowSame(false);
  }
  async function compare() {
    reset();
    const request = new AbortController();
    current.current = request;
    setBusy(true);
    try {
      const schema = registry.filter(field => field.scope === (kind === 'aircraft' ? 'node' : scope));
      let sources;
      if (kind === 'upgrade') {
        const { data } = await getSettingsUpgrade(scope, request.signal);
        if (request.signal.aborted) return;
        if (!data?.current) throw new Error('Verified software defaults unavailable.');
        setResult({ upgrade: data });
        return;
      }
      if (kind === 'modes') {
        sources = await Promise.all(['real', 'sitl'].map(mode => modeSnapshot(mode, scope, request.signal)));
      } else if (kind === 'aircraft') {
        sources = await Promise.all(selection.map(id => receiverSnapshot(receivers.find(r => r.candidate_id === id), schema, request.signal)));
      } else {
        sources = await Promise.all(files.map(async file => {
          if (!file || file.size > MAX_FILE_BYTES) throw new Error('Choose a profile up to 1 MiB.');
          return { label: file.name, ...importedSnapshot(await file.text(), scope, schema) };
        }));
        if (sources[0].version !== sources[1].version) throw new Error('Choose profiles with the same schema version.');
      }
      if (!request.signal.aborted) setResult({ labels: sources.map(s => s.label), rows: compareSettings(sources[0].snapshot, sources[1].snapshot) });
    } catch (failure) {
      if (!request.signal.aborted) setError(failure.response ? 'Settings unavailable. Check the selected source and try again.' : failure.message);
    } finally { if (!request.signal.aborted) setBusy(false); }
  }
  const canCompare = ['modes', 'upgrade'].includes(kind) || (kind === 'aircraft'
    ? selection.every(id => receivers.some(r => r.candidate_id === id)) && selection[0] !== selection[1]
    : files.every(Boolean));
  return <section className="settings-comparison" aria-label="Read-only settings comparison">
    <div className="environments-page__toolbar">
      <label>Compare <select value={kind} onChange={event => { reset(); setKind(event.target.value); setSelection(['', '']); setFiles([null,null]); }}>
        <option value="modes">REAL and SITL project presets</option><option value="aircraft">Two enrolled aircraft</option><option value="profiles">Two profile files</option><option value="upgrade">Software upgrade</option>
      </select></label>
      {kind !== 'aircraft' && <label>Scope <select value={scope} onChange={event => { reset(); setScope(event.target.value); }}>
        <option value="node">Aircraft</option><option value="gcs">Ground station</option></select></label>}
      {kind === 'aircraft' && ['First aircraft','Second aircraft'].map((label,index) => <label key={label}>{label} <select value={selection[index]} onChange={event => {
        reset(); setSelection(selection.map((old,i) => i === index ? event.target.value : old));
      }}><option value="">Select aircraft</option>{receivers.map(r => <option key={r.candidate_id} value={r.candidate_id}>H{r.hw_id} · {r.hostname || r.node_uuid}</option>)}</select></label>)}
      {kind === 'profiles' && ['First file','Second file'].map((label,index) => <label key={label}>{label} <input type="file" accept=".json,application/json" onChange={event => {
        reset(); setFiles(files.map((old,i) => i === index ? event.target.files[0] : old));
      }} /></label>)}
      <ActionButton className="operator-button" disabled={!canCompare} onClick={compare}
        phase={busy ? 'checking' : 'idle'} checkingLabel="Reading…">Compare settings</ActionButton>
    </div>
    {error && <p role="alert">{error}</p>}
    {result?.upgrade && <UpgradeResult review={result.upgrade} />}
    {result?.rows && <><p role="status">{result.rows.filter(row => row.status !== 'Same').length} differences · {result.labels.join(' / ')}</p>
      {result.rows.some(row => row.status === 'Same') && <label className="settings-comparison__toggle"><input type="checkbox" checked={showSame} onChange={e => setShowSame(e.target.checked)} /> Show unchanged</label>}
      <dl>{result.rows.filter(row => showSame || row.status !== 'Same').map(row => <div key={row.name} className="settings-comparison__row"><dt>{row.title} · {row.status}</dt>
        <dd>{result.labels[0]} · {valueLabel(row.left)}</dd><dd>{result.labels[1]} · {valueLabel(row.right)}</dd></div>)}</dl></>}
  </section>;
}

export default function SettingsComparison({ registry }) {
  const [open, setOpen] = useState(false);
  return <details className="settings-comparison__details" onToggle={event => setOpen(event.currentTarget.open)}><summary>Compare settings</summary>
    {open && <CompareInputs registry={registry || []} />}
  </details>;
}
