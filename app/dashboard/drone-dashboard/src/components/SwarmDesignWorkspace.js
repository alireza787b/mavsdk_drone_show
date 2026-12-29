import React, { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { FaCompressArrowsAlt, FaHistory, FaLink, FaRedo, FaStar, FaUndo, FaUnlink } from 'react-icons/fa';
import SwarmAircraftSync from './SwarmAircraftSync';
import { AircraftActions, AircraftMenuProvider, useAircraftMenu } from './AircraftMenu';
import SwarmFormationCanvas from './SwarmFormationCanvas';
import DroneGraph from './DroneGraph';
import FormationNumberInput from './FormationNumberInput';
import InfoHint from './InfoHint';
import SwarmFormationSource from './SwarmFormationSource';
import { ActionIconButton } from './ui/OperatorPrimitives';
import { aircraftIdentity, buildAircraftLabels, formationReferenceLabel } from '../utilities/swarmDesignPresentation';
import { buildSwarmViewModel } from '../utilities/swarmDesignUtils';
import { resolveFormationPositions } from '../utilities/swarmFormationGeometry';
import '../styles/SwarmDesignWorkspace.css';

const Formation3D = lazy(() => import('./SwarmFormation3D'));
const EMPTY_HEADINGS = {};

function branchOrder(group, dronesById) {
  const visited = new Set();
  const ordered = [];
  const append = (drone) => {
    if (visited.has(drone.hw_id)) return;
    visited.add(drone.hw_id);
    ordered.push(drone);
    drone.directFollowers.map((id) => dronesById[id])
      .filter((child) => child.clusterId === group.id).forEach(append);
  };
  if (group.leaderId) append(dronesById[group.leaderId]);
  group.drones.forEach(append);
  return ordered;
}

function selectedRelationships(dronesById, selectedId) {
  const upstream = new Set();
  const downstream = new Set();
  const selected = dronesById[selectedId];
  if (!selected || selected.clusterType !== 'cluster') return { upstream, downstream };
  for (let parent = dronesById[selected.follow]; parent; parent = dronesById[parent.follow]) {
    upstream.add(parent.hw_id);
  }
  const followers = [...selected.directFollowers];
  while (followers.length) {
    const id = followers.pop();
    downstream.add(id);
    followers.push(...dronesById[id].directFollowers);
  }
  return { upstream, downstream };
}

function FormationRosterRow({ drone, identity, label, parentLabel, selected, relationship, onSelect }) {
  const menu = useAircraftMenu();
  const leader = drone.role === 'topLeader';
  const relay = drone.role === 'relayLeader';
  return <div role="group" aria-label={`${label} formation controls`} className={`formation-aircraft-row ${relationship ? `is-${relationship}` : ''}`}
    style={{ '--formation-indent': Math.min(drone.depth, 4) }}>
    <button className="formation-aircraft" type="button" aria-pressed={selected}
      onClick={() => onSelect(drone.hw_id)} {...menu.bind(drone.hw_id)}>
      <span className="formation-role" aria-hidden="true">{leader ? '★' : '↳'}</span>
      <span>{label}</span>
      <small className="formation-aircraft-parent">{leader ? 'Leader' : `${relay ? 'Relay · ' : ''}Follows ${parentLabel}`}</small>
      <small className="formation-aircraft-meta">{aircraftIdentity(identity || drone)}</small>
    </button>
    <SwarmAircraftSync id={drone.hw_id} name={label} />
    <AircraftActions id={drone.hw_id} />
  </div>;
}

function ClusterThumbnail({ members, headings, labels }) {
  let points;
  try { points = resolveFormationPositions(members, headings); } catch { return <span>Review follow chain</span>; }
  const values = Object.values(points);
  const minE = Math.min(...values.map((p) => p.east));
  const maxE = Math.max(...values.map((p) => p.east));
  const minN = Math.min(...values.map((p) => p.north));
  const maxN = Math.max(...values.map((p) => p.north));
  const scale = Math.min(140 / Math.max(6, maxE - minE), 90 / Math.max(6, maxN - minN));
  const project = (p) => [100 + (p.east - (minE + maxE) / 2) * scale, 65 - (p.north - (minN + maxN) / 2) * scale];
  return <svg viewBox="0 0 200 130" aria-label="Relative cluster preview" role="img">{members.map((m) => {
    const [x, y] = project(points[String(m.hw_id)]);
    const parent = points[String(m.follow)];
    const [px, py] = parent ? project(parent) : [x, y];
    return <g key={m.hw_id}><line x1={x} y1={y} x2={px} y2={py} stroke="currentColor" strokeOpacity=".4" />
      {String(m.follow) === '0' ? <text x={x} y={y + 4} textAnchor="middle" fill="currentColor" fontSize="13">★</text>
        : <circle cx={x} cy={y} r={4} fill="currentColor" />}
      <text x={x + 9} y={y + 4} fill="currentColor" fontSize="10">{labels[String(m.hw_id)]}</text></g>;
  })}</svg>;
}

export default function SwarmDesignWorkspace({ assignments, configData, selectedId, onSelect,
  onChange, onMakeLeader, onEditBegin, onEditEnd, onUndo, onRedo, canUndo, canRedo,
  onReset, canReset = false,
  onCapture, captureId, captureDisabled = false,
  previewHeadings = EMPTY_HEADINGS, onHeadingChange, disabled = false,
  active = true, aircraftIntent, onIntentConsumed, canJog, onJog }) {
  const model = useMemo(() => buildSwarmViewModel(assignments, configData), [assignments, configData]);
  const editorRef = useRef(null);
  const [view, setView] = useState('top');
  const [layout, setLayout] = useState('single');
  const [linkedViews, setLinkedViews] = useState(true);
  const [viewportCommand, setViewportCommand] = useState({ sequence: 0, action: null });
  const [expanded, setExpanded] = useState(null);
  const [showIds, setShowIds] = useState(false);
  const [visitedViews, setVisitedViews] = useState(() => new Set(['top']));
  const [scope, setScope] = useState(null);
  const [search, setSearch] = useState('');
  const parentSelectRef = useRef(null);
  const inspectorRef = useRef(null);
  const [focusRequest, setFocusRequest] = useState(null);
  const selected = model.dronesById[String(selectedId)];
  useEffect(() => {
    if (selected?.clusterId) setScope(selected.clusterId);
  }, [selectedId, selected?.clusterId]);
  const cluster = model.clusters.find((item) => item.id === scope)
    || model.clusters.find((item) => item.id === selected?.clusterId)
    || model.clusters.find((item) => item.type === 'cluster');
  const select = (id) => {
    onSelect(id);
    const parentCluster = model.dronesById[String(id)]?.clusterId;
    if (parentCluster) setScope(parentCluster);
  };
  const selectCluster = (id) => {
    setScope(id);
    if (selected?.clusterId !== id) onSelect(model.clusters.find(item => item.id === id)?.drones[0]?.hw_id);
  };
  const draft = assignments.find((item) => String(item.hw_id) === String(selectedId));
  const identityRows = useMemo(() => model.drones.map((drone) => ({ ...drone,
    ...configData.find((item) => String(item.hw_id) === String(drone.hw_id)) })), [model.drones, configData]);
  const names = useMemo(() => buildAircraftLabels(identityRows), [identityRows]);
  const labels = useMemo(() => buildAircraftLabels(identityRows, showIds), [identityRows, showIds]);
  const label = (drone) => names[String(drone.hw_id)] || `H${drone.hw_id}`;
  const clusterLabel = group => group.type === 'cluster' && names[group.leaderId]
    ? `${names[group.leaderId]} · Cluster` : group.title;
  const menuMembers = useMemo(() => model.drones.map((drone) => ({
    ...drone, callsign: names[drone.hw_id],
  })), [model.drones, names]);
  const relationships = useMemo(() => selectedRelationships(model.dronesById, selectedId), [model.dronesById, selectedId]);
  const selectedIdentity = identityRows.find((item) => String(item.hw_id) === String(selectedId));
  const headingId = draft?.follow !== '0' ? String(draft?.follow) : String(selectedId);
  const viewFrame = draft?.frame === 'body' && draft?.follow !== '0' ? 'body' : 'ned';
  const viewHeading = viewFrame === 'body' ? previewHeadings[headingId] || 0 : 0;
  const emitViewportCommand = (action) => setViewportCommand((current) => ({ sequence: current.sequence + 1, action }));
  useEffect(() => {
    if (captureId) emitViewportCommand('fit');
  }, [captureId]);
  const handleAircraftAction = (action, id) => {
    if (action === 'jog') {
      onJog?.(id);
      return;
    }
    select(id);
    if (action === 'leader' && !disabled && onMakeLeader) onMakeLeader(id);
    setFocusRequest({ id, action: action === 'leader' ? 'inspect' : action });
  };
  useEffect(() => {
    const request = aircraftIntent || focusRequest;
    if (!active || !request || !selected || String(request.id) !== String(selectedId)) return;
    const inspector = inspectorRef.current;
    const selector = {
      edit: 'fieldset input[type=number]:enabled',
      leader: '[aria-label="Make leader"]:enabled',
    }[request.action];
    let target = inspector?.querySelector('header');
    if (request.action === 'follow' && !parentSelectRef.current?.disabled) target = parentSelectRef.current || target;
    if (selector) target = inspector?.querySelector(selector) || target;
    target?.focus({ preventScroll: true });
    const stage = editorRef.current;
    if (stage?.getBoundingClientRect().top > window.innerHeight * 0.4) {
      stage.scrollIntoView?.({ block: 'start', inline: 'nearest' });
    }
    target?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    if (aircraftIntent) {
      setScope(selected.clusterId);
      onIntentConsumed?.();
    }
    setFocusRequest(null);
  }, [active, aircraftIntent, focusRequest, selected, selectedId, onIntentConsumed]);
  const canvasProps = { assignments, configData, clusterId: cluster?.id, selectedId,
    onSelect: select, onAssignmentChange: disabled ? undefined : onChange,
    onEditBegin, onEditEnd, relationships, previewHeadings, viewFrame, viewHeading, aircraftLabels: labels,
    compact: layout === 'quad' && !expanded, sharedViewportControls: true, linkedViews, viewportCommand,
    onViewportCommand: emitViewportCommand };
  const parentCandidates = model.drones.filter((item) => {
    let current = item; const visited = new Set();
    while (current) {
      if (String(current.hw_id) === String(selectedId) || visited.has(current.hw_id)) return false;
      visited.add(current.hw_id);
      current = model.dronesById[current.follow];
    }
    return true;
  });
  const joinCandidates = selected ? model.drones.filter(item => item.clusterRootId !== selected.clusterRootId) : [];
  const views = [['top', 'Top'], ['front', 'Front'], ['side', 'Side'], ['3d', '3D'], ['links', 'Links']];
  const chooseView = (id) => {
    onEditEnd?.({ cancelled: true });
    setVisitedViews((previous) => new Set([...previous, id]));
    setLayout('single'); setExpanded(null); setView(id);
  };
  const changeLayout = (next) => {
    onEditEnd?.({ cancelled: true }); setLayout(next); setExpanded(null);
    if (next === 'quad') setVisitedViews((previous) => new Set([...previous, 'top', 'front', 'side', '3d']));
    if (view === 'links') setView('top');
  };
  return <AircraftMenuProvider scope={`design:${active ? scope || '' : 'inactive'}`} members={menuMembers}
    onAction={handleAircraftAction} design canEdit={() => !disabled} canJog={(id) => Boolean(onJog && canJog?.(id))}>
    <SwarmFormationSource
      onPlan={() => editorRef.current?.focus()}
      onCapture={() => onCapture?.(scope === 'all' ? null : cluster?.id)}
      disabled={disabled || !assignments.length}
      captureDisabled={!onCapture || captureDisabled || !model.clusters.some(item => item.drones.length > 1)} />
    <div className="formation-workspace">
    <nav className="formation-roster" aria-label="Formation aircraft">
      {model.drones.length > 8 && <label className="formation-search">
        <input type="search" aria-label="Find aircraft" placeholder="Find aircraft" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
      }
      <button className="formation-overview-button" type="button" aria-pressed={scope === 'all'} onClick={() => setScope('all')}>All clusters <span>{model.clusters.length}</span></button>
      {model.clusters.map((group) => <section key={group.id}>
        <button className="formation-cluster-label" type="button" aria-pressed={scope !== 'all' && cluster?.id === group.id} onClick={() => selectCluster(group.id)}>{clusterLabel(group)}</button>
        {branchOrder(group, model.dronesById)
          .filter((drone) => `${label(drone)} ${drone.hw_id}`.toLowerCase().includes(search.toLowerCase()))
          .map((drone) => <FormationRosterRow key={drone.hw_id} drone={drone}
            identity={identityRows.find((item) => String(item.hw_id) === String(drone.hw_id))}
            label={label(drone)} parentLabel={label(model.dronesById[drone.follow] || { hw_id: drone.follow })}
            selected={String(selectedId) === String(drone.hw_id)} onSelect={select}
            relationship={relationships.upstream.has(drone.hw_id) ? 'upstream'
              : relationships.downstream.has(drone.hw_id) ? 'downstream' : ''} />)}
      </section>)}
    </nav>
    <section ref={editorRef} tabIndex={-1} className="formation-stage" aria-label="Formation editor">
      <div className="formation-tools">
        <div role="tablist" aria-label="Formation view">
          {views.map(([id, text]) => <button type="button" role="tab" key={id}
            aria-selected={layout !== 'quad' && view === id} onClick={() => chooseView(id)}>{text}</button>)}
        </div>
        <div className="formation-camera-history">
          <ActionIconButton label="Fit all" icon={<FaCompressArrowsAlt />} onClick={() => emitViewportCommand('fit')}>Fit</ActionIconButton>
          <div className="formation-history" role="group" aria-label="Draft history">
            <ActionIconButton label="Undo formation edit" icon={<FaUndo />} disabled={!canUndo || disabled} onClick={onUndo} />
            <ActionIconButton label="Redo formation edit" icon={<FaRedo />} disabled={!canRedo || disabled} onClick={onRedo} />
            <ActionIconButton label="Revert to saved plan" icon={<FaHistory />} className="formation-revert"
              disabled={!canReset || disabled || !onReset} onClick={onReset}
              title="Revert all draft edits to the saved plan. Confirmation and Undo are available." />
          </div>
          <details className="formation-view-options">
            <summary>View options</summary>
            <div className="formation-view-options__panel">
              <span className="formation-axis-reference">{viewFrame === 'body' ? `${formationReferenceLabel(viewFrame)} · ${names[headingId] || `H${headingId}`} · ${(Math.round(viewHeading * 10) % 3600) / 10}°` : 'Geographic · North / East / Up'}</span>
              <div className="formation-viewport-tools" role="group" aria-label="View controls">
                <button type="button" aria-label="Focus all" disabled={!selectedId} onClick={() => emitViewportCommand('focus')}>Focus selected</button>
                <button type="button" aria-label="Zoom all views out" onClick={() => emitViewportCommand('zoom-out')}>−</button>
                <button type="button" aria-label="Zoom all views in" onClick={() => emitViewportCommand('zoom-in')}>+</button>
              </div>
              <label><input type="checkbox" checked={layout === 'quad'} onChange={(event) => {
                changeLayout(event.target.checked ? 'quad' : 'single');
                const options = event.currentTarget.closest('details');
                options.open = false;
                options.querySelector('summary')?.focus({ preventScroll: true });
              }} /> Four views</label>
              <label><input type="checkbox" checked={linkedViews} onChange={(event) => setLinkedViews(event.target.checked)} /> Linked views</label>
              <label><input type="checkbox" checked={showIds} onChange={(event) => setShowIds(event.target.checked)} /> Show IDs</label>
            </div>
          </details>
        </div>
      </div>
      {scope === 'all' ? <div className="formation-cluster-overview">{model.clusters.map((group) =>
        <button type="button" key={group.id} onClick={() => selectCluster(group.id)}><strong>{clusterLabel(group)}</strong>
          <ClusterThumbnail members={group.drones} headings={previewHeadings} labels={labels} />
          <small>{group.drones.length} aircraft · Open formation →</small></button>)}</div> : null}
      <div className={`formation-view-grid ${layout === 'quad' && !expanded ? 'is-quad' : ''}`}>
      {views.filter(([id]) => visitedViews.has(id)).map(([id, title]) =>
        <div key={id} hidden={scope === 'all' || (layout === 'quad' ? id === 'links' || Boolean(expanded && expanded !== id) : view !== id)} className="formation-view-panel" aria-label={`${title} panel`}>
          {layout === 'quad' && <div className="formation-panel-heading"><strong>{title}</strong><button type="button" aria-label={`${expanded === id ? 'Restore four views' : `Expand ${title} view`}`} onClick={() => { onEditEnd?.({ cancelled: true }); setExpanded(expanded === id ? null : id); }}>{expanded === id ? 'Restore' : 'Expand'}</button></div>}
          {id === 'links' ? <DroneGraph swarmData={cluster?.drones || []} selectedDroneId={selectedId} onSelectDrone={select} aircraftLabels={labels} relationships={relationships} active={scope !== 'all' && layout === 'single' && view === id} />
            : id === '3d' ? <Suspense fallback={<p role="status">Loading 3D…</p>}><Formation3D {...canvasProps} /></Suspense>
              : <SwarmFormationCanvas {...canvasProps} plane={id === 'top' ? 'top' : id === 'front' ? 'east-up' : 'north-up'} />}
        </div>)}
      </div>
    </section>
    <aside ref={inspectorRef} className="formation-inspector" aria-label="Aircraft spacing">
      {selected && draft ? <>
        <header tabIndex={-1}><strong>{label(selected)}</strong><span className="formation-identity-with-help">{aircraftIdentity(selectedIdentity || selected)}<InfoHint content="Hardware ID identifies the physical aircraft. Position ID identifies its mission slot." label="Aircraft identity help" placement="bottom" /></span><span>{draft.follow === '0' ? 'Leader' : selected.role === 'relayLeader' ? 'Relay' : 'Follower'}</span></header>
        <div className="formation-role-actions" role="group" aria-label="Aircraft role">
          <ActionIconButton label="Follow another aircraft" icon={<FaLink />} disabled={disabled || !parentCandidates.length}
            onClick={() => parentSelectRef.current?.focus()}>Follow…</ActionIconButton>
          {draft.follow !== '0' && <>
            <ActionIconButton label="Make leader" icon={<FaStar />} disabled={disabled || !onMakeLeader}
              onClick={() => onMakeLeader?.(selectedId)}>Make leader</ActionIconButton>
            <ActionIconButton label="Separate formation" icon={<FaUnlink />} disabled={disabled}
              title="Make this aircraft and its dependents a separate group."
              onClick={() => onChange(selectedId, { follow: '0' })}>Separate</ActionIconButton>
          </>}
        </div>
        {joinCandidates.length > 0 && <label>Add aircraft<select aria-label="Add aircraft to formation" value=""
          disabled={disabled} onChange={(event) => onChange(event.target.value, { follow: String(selectedId) })}>
          <option value="">Choose aircraft…</option>
          {joinCandidates.map(item => <option key={item.hw_id} value={item.hw_id}>{label(item)}</option>)}
        </select></label>}
        <fieldset disabled={disabled}>
          <label>Follows<select ref={parentSelectRef} value={draft.follow} onChange={(event) => onChange(selectedId, { follow: event.target.value })}>
            <option value="0">Independent leader</option>{parentCandidates.map((item) => <option value={item.hw_id} key={item.hw_id}>{label(item)}</option>)}</select></label>
          {draft.follow !== '0' && <>
            <div className="formation-field-title"><label htmlFor="formation-reference">Reference</label><InfoHint icon="?" hoverable placement="left" label="About coordinate frames" content="Geographic keeps North and East spacing as the parent turns. Leader-relative rotates Forward and Right with that parent. After yaw, followers can return to different spots. Above is positive in both references." /></div>
            <select id="formation-reference" value={draft.frame} onChange={(event) => onChange(selectedId, { frame: event.target.value })}>
              <option value="ned">Geographic</option><option value="body">Leader-relative</option></select>
            {['offset_x', 'offset_y', 'offset_z'].map((key, index) => <label key={key}>
              {(draft.frame === 'body' ? ['Forward', 'Right', 'Above'] : ['North', 'East', 'Above'])[index]}
              <span className="formation-unit-input">
                <FormationNumberInput onEditBegin={onEditBegin} onEditEnd={onEditEnd} aria-label={`${key} metres`} value={draft[key]} onChange={(event) => onChange(selectedId, { [key]: event.target.value })} /><span>m</span></span>
            </label>)}
          </>}
        </fieldset>
        <details className="formation-heading"><summary>Preview heading</summary><div className="formation-field-title"><label htmlFor="formation-preview-heading">Heading</label><InfoHint icon="?" hoverable placement="left" label="About preview heading" content={`Design-only heading of ${names[headingId] || `H${headingId}`}: 0° North, 90° East. It rotates Body-frame previews, never commands yaw or aircraft movement.`} /></div>
          <span className="formation-unit-input">
                <FormationNumberInput onEditBegin={onEditBegin} onEditEnd={onEditEnd} id="formation-preview-heading" aria-label="Preview heading" min="0" max="359.999" disabled={disabled} value={previewHeadings[headingId] || 0} onChange={(event) => onHeadingChange(headingId, Number(event.target.value))} /><span>°</span></span></details>
        {selected.warnings?.map((warning) => <p className="formation-issue" role="status" key={warning.code}>{warning.message}</p>)}
      </> : <p>Select an aircraft</p>}
    </aside>
  </div></AircraftMenuProvider>;
}
