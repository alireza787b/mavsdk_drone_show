import { ActionButton } from '../../components/ui/ActionButton';
import React, { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { FaCheckCircle, FaChevronRight, FaExclamationTriangle, FaFlask, FaTools } from 'react-icons/fa';
import { PageShell } from '../../components/ui';
import { AircraftSilhouette } from '../../components/SwarmAircraftSymbol';
import { catalogRehearsalEnabled, useReconnectRehearsal } from './ReconnectRehearsalContext';
import AddressChoice from './AddressChoice';
import './ReconnectRehearsal.css';

const states = { offline: 'Offline', address: 'Review address', identity: 'Identity unknown', pending: 'Pending',
  syncing: 'Syncing', failed: 'Failed', verified: 'Verified', unverified: 'Unverified', unassigned: 'Not assigned' };
const short = value => value ? String(value).replace(/^sha256:/i, '').slice(0, 8) : 'Unknown';
const setup = item => item?.revision == null ? 'Unknown' : 'r' + item.revision + ' · ' + short(item.data);

function BenchStatus({ state }) {
  const Icon = state === 'verified' ? FaCheckCircle : ['failed', 'address', 'identity'].includes(state) ? FaExclamationTriangle : null;
  return <span className={'bench-status bench-state-' + state}>{Icon && <Icon aria-hidden="true" />}{states[state] || 'Unknown'}</span>;
}

function CatalogHistory({ node, action, busy }) {
  const proof = (item, missing) => item ? <><strong>{item.projectName}</strong> <code>{setup(item)}</code></> : missing;
  return <div className="bench-history">
    <div className="bench-evidence"><span>Last verified</span><span>{proof(node.lastVerified, 'Not yet verified')}</span></div>
    <div className="bench-evidence"><span>Previous verified</span><span>{proof(node.previousVerified, 'None')}</span></div>
    {node.canCancel && <div className="bench-task"><p>This assignment has not been verified.</p>
      <ActionButton pendingLabel="Cancelling…" type="button" className="operator-button operator-button--ghost" disabled={busy}
        onClick={() => action('cancel_saved')}>Cancel pending assignment</ActionButton></div>}
    {node.canRollback && <div className="bench-task"><p>Rollback sends the previous verified setup for a new readback.</p>
      <ActionButton pendingLabel="Rolling back…" type="button" className="operator-button operator-button--ghost" disabled={busy}
        onClick={() => action('rollback_saved')}>Roll back to previous verified</ActionButton></div>}
  </div>;
}

function BenchInspector({ node, snapshot, act, busy, catalog }) {
  const desired = (catalog ? node.desired : snapshot.desired) || {};
  const others = snapshot.nodes.filter(other => other.id !== node.id).flatMap(other =>
    [other.configuredIp, other.online && other.reportedIp].filter(Boolean).map(ip => ({ id: other.id, ip })));
  const action = (name, extra = {}) => act(name, { node: node.id, ...extra });
  const catalogAction = name => action(name, { generation: snapshot.generation, library_id: snapshot.libraryId, mode: snapshot.mode });
  const report = node.lastReportAt && new Date(node.lastReportAt);
  const reportedProject = node.lastVerified?.data === node.data && node.lastVerified?.revision === node.revision
    ? node.lastVerified?.projectName : null;
  return <section className="bench-inspector" aria-label="Inspect bench aircraft">
    <header><h3>{node.id} <span>Readback</span></h3><BenchStatus state={node.state} /></header>
    <table><thead><tr><th scope="col">Track</th><th scope="col">Assigned</th><th scope="col">Last reported</th></tr></thead>
      <tbody><tr><th scope="row">Software</th><td><code>{short(desired.software)}</code></td>
        <td><code>{short(node.software)}</code><BenchStatus state={node.softwareState} /></td></tr>
      <tr><th scope="row">Setup</th><td>{catalog && <small>{desired.projectName || 'Not assigned'}</small>}
        {(!catalog || desired.revision != null) && <code>{setup(desired)}</code>}</td>
        <td>{catalog && reportedProject && <small>{reportedProject}</small>}
          <code>{setup(node)}</code><BenchStatus state={node.dataState} /></td></tr>
      <tr><th scope="row">{catalog ? 'Callsign' : 'H2 callsign'}</th>
        <td>{catalog ? desired.callsign ?? '—' : desired.callsign || 'Unknown'}</td>
        <td>{catalog ? node.callsign ?? '—' : node.callsign || 'Unknown'}</td></tr></tbody></table>
    {catalog && <CatalogHistory node={node} action={catalogAction} busy={busy || !snapshot.libraryId || !snapshot.mode} />}
    <div className="bench-evidence"><span>Saved aircraft address</span><code>{node.configuredIp || 'Unknown'}</code></div>
    <div className="bench-evidence"><span>Reported address</span><code>{node.reportedIp || 'Unknown'}</code></div>
    <div className="bench-evidence"><span>Last report</span>{report && Number.isFinite(report.getTime())
      ? <time dateTime={node.lastReportAt} title={report.toISOString()}>{report.toLocaleString()}</time> : 'Unknown'}</div>
    {node.state === 'offline' && <div className="bench-task"><p>{catalog && desired.revision == null
      ? 'Reconnect this bench aircraft to check its identity.' : 'Last report retained. Reconnect to check the assigned revision.'}</p>
      <ActionButton pendingLabel="Connecting…" type="button" className="operator-button operator-button--primary" disabled={busy}
        onClick={() => action('reconnect')}>Reconnect {node.id}</ActionButton></div>}
    {node.state === 'address' && <AddressChoice ipv4Only configuredIp={node.configuredIp} reportedIp={node.reportedIp}
      occupied={others} busy={busy} placeholder="192.0.2.62" onConfirm={(choice, ip) => action('address', { choice, ip })} />}
    {node.state === 'identity' && <div className="bench-task"><p>Readback belongs to a different bench identity.</p>
      <ActionButton pendingLabel="Connecting…" type="button" className="operator-button operator-button--ghost" disabled={busy}
        onClick={() => action('reconnect', { unknown: false })}>Reconnect original {node.id}</ActionButton></div>}
    {['syncing', 'pending', 'failed'].includes(node.state) && <div className="bench-progress" role="status">
      <div><span>{node.phase || states[node.state]}</span><span>{node.done} / {node.total}</span></div>
      <progress aria-label={node.id + ' verification progress'} value={node.done || 0} max={node.total || 1} />
      {node.error && <p className="fleet-caution">{node.error}</p>}
      {node.state === 'failed' && <ActionButton pendingLabel="Retrying…" type="button" className="operator-button operator-button--primary" disabled={busy}
        onClick={() => action('retry')}>Retry {node.id}</ActionButton>}</div>}
  </section>;
}

function RevisionForm({ snapshot, busy, act, scope }) {
  const [draft, setDraft] = useState(null);
  const [assigning, setAssigning] = useState(false);
  const initial = snapshot.desired.callsign || '';
  const softwareOnly = scope === 'software';
  const valid = softwareOnly || Boolean(draft?.trim() && draft.trim() !== initial);
  const submit = async event => {
    event.preventDefault();
    const callsign = draft?.trim();
    if (busy || !valid) return;
    setAssigning(true);
    try {
      if (await act('assign', softwareOnly ? { scope } : { callsign, scope })) setDraft(null);
    } finally { setAssigning(false); }
  };
  return <form className="bench-assign" onSubmit={submit}>
    <div><strong>{softwareOnly ? 'Assign software' : scope === 'data' ? 'Assign setup' : 'Assign revision'}</strong><p>{softwareOnly ? 'Assign the next bench release, then reconnect H2.' : 'Change H2’s callsign, then reconnect it to verify delivery.'}</p></div>
    {!softwareOnly && <label>H2 callsign<input aria-label="Fixture callsign" value={draft ?? initial} maxLength={64} required
      onChange={event => setDraft(event.target.value)} /></label>}
    <ActionButton type="submit" phase={assigning ? 'pending' : 'idle'} pendingLabel="Assigning…" className="operator-button operator-button--primary" disabled={busy || !valid}>Assign revision</ActionButton>
  </form>;
}

function BenchOptions({ node, busy, act, scope, setScope, catalog }) {
  const action = (name, extra = {}) => act(name, { node: node.id, ...extra });
  return <details className="bench-options"><summary>Bench options</summary><div>
    {!catalog && <label>Assignment tracks<select value={scope} onChange={event => setScope(event.target.value)} disabled={busy}>
      <option value="both">Software and setup</option><option value="software">Software only</option><option value="data">Setup only</option>
    </select></label>}
    <label>Next verification on {node.id}<select disabled={busy} aria-label="Next verification" value={node.faultTrack || 'none'}
      onChange={event => action('fault', { track: event.target.value })}>
      <option value="none">Clean return</option><option value="data">Fail setup once</option><option value="software">Fail software once</option>
    </select></label>
    <ActionButton pendingLabel="Disconnecting…" type="button" className="operator-button operator-button--ghost" disabled={busy || !node.online}
      onClick={() => action('disconnect')}>Disconnect {node.id}</ActionButton>
    <ActionButton pendingLabel="Connecting…" type="button" className="operator-button operator-button--ghost" disabled={busy || node.online}
      title="Disconnect the bench aircraft first" onClick={() => action('reconnect', { unknown: true })}>Simulate unknown identity</ActionButton>
    <ActionButton pendingLabel="Resetting…" type="button" className="operator-button operator-button--ghost" disabled={busy} onClick={() => act('reset')}>Reset rehearsal</ActionButton>
  </div></details>;
}

export default function ReconnectRehearsal() {
  const { snapshot, sourceError, actionError, busy, act } = useReconnectRehearsal();
  const catalog = catalogRehearsalEnabled;
  const wrongMode = snapshot && catalog !== Boolean(snapshot.catalogEnabled);
  const locked = busy || (catalog && Boolean(sourceError));
  const location = useLocation();
  const requested = new URLSearchParams(location.search).get('bench');
  const [scope, setScope] = useState('both');
  const [selection, setSelection] = useState(requested || 'H2');
  useEffect(() => { if (requested) setSelection(requested); }, [requested, location.key]);
  const node = snapshot?.nodes.find(item => item.id === selection) || snapshot?.nodes[0];
  return <PageShell className="fleet-console" title="Fleet Ops" docsRoute="/fleet-ops" actions={
    <Link className="fleet-console-link" to="/maintenance"><FaTools aria-hidden="true" /> Maintenance</Link>}>
    <section className="bench-console" aria-label={catalog ? 'Saved project assignments' : 'Reconnect rehearsal'}>
      <header className="bench-title"><div><span><FaFlask aria-hidden="true" /> Local bench</span><h2>{catalog ? 'Saved project assignments' : 'Reconnect rehearsal'}</h2></div>
        {snapshot && <div className="bench-counts"><strong>{snapshot.nodes.filter(item => item.online).length} / {snapshot.nodes.length}</strong> online</div>}</header>
      {(sourceError || actionError) && <p role="alert" className="fleet-feed-error">{actionError || ('Bench unavailable · ' + sourceError)}</p>}
      {wrongMode && <p role="alert" className="fleet-feed-error">The dashboard and local bench are not set to the same rehearsal mode.</p>}
      {!snapshot && !sourceError && <p role="status">Loading bench aircraft…</p>}
      {snapshot && node && !wrongMode && <>
        {catalog ? <p className="bench-catalog-summary">Inspect the assigned setup and device readback separately. To assign a revision, open a saved copy in <Link to="/mission-config">Project Setup</Link>.</p> : <>
          <div className="bench-targets"><div><span>Assigned software</span><strong>{short(snapshot.desired.software)}</strong><small>{snapshot.desired.branch}</small></div>
          <div><span>Assigned setup</span><strong>r{snapshot.desired.revision}</strong><small>{short(snapshot.desired.data)}</small></div>
          <div><span>Project</span><strong>{snapshot.project}</strong><small>{snapshot.desired.source}</small></div></div>
          <RevisionForm scope={scope} snapshot={snapshot} busy={busy} act={act} />
        </>}
        <div className="bench-layout"><section className="bench-roster" aria-label="Bench roster"><h3>Bench aircraft</h3>
          {snapshot.nodes.map(item => <button key={item.id} type="button" aria-label={'Inspect ' + item.id}
            aria-pressed={item.id === node.id} onClick={() => setSelection(item.id)}>
            <svg viewBox="-22 -22 44 44" aria-hidden="true"><AircraftSilhouette /></svg>
            <span><strong>{item.id}</strong><small>{item.configuredIp}</small>
              {catalog && <small>{item.desired?.revision == null ? 'No assigned setup' : 'Assigned r' + item.desired.revision}</small>}</span>
            <BenchStatus state={item.state} /><FaChevronRight aria-hidden="true" /></button>)}
          </section><BenchInspector key={node.id} node={node} snapshot={snapshot} act={act} busy={locked} catalog={catalog} /></div>
        <BenchOptions scope={scope} setScope={setScope} node={node} busy={locked} act={act} catalog={catalog} />
      </>}
    </section>
  </PageShell>;
}
