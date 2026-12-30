import React, { lazy, Suspense, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { FaBorderAll, FaList, FaMapMarkedAlt, FaPlaneDeparture, FaHandPaper, FaPlaneArrival, FaHome, FaEllipsisH, FaExclamationTriangle, FaLayerGroup, FaEye, FaBroadcastTower, FaPlane } from 'react-icons/fa';
import { getBackendURL } from '../config/apiConfig';
import { DRONE_ACTION_TYPES, getCommandName } from '../constants/droneConstants';
import { getFleetReferenceClock } from '../utilities/commandScheduling';
import { matchesDroneSearchQuery } from '../utilities/dronePresentation';
import { buildSwarmViewModel } from '../utilities/swarmDesignUtils';
import { inspectedBranch } from '../utilities/swarmSpacing';
import TakeoffDialog from '../components/TakeoffDialog';
import { AircraftMenuProvider } from '../components/AircraftMenu';
import MoreActionsPanel from '../features/fleet-overview/MoreActionsPanel';
import FleetMoveControl from '../features/fleet-overview/FleetMoveControl';
import { AircraftInspector, AircraftTile } from '../features/fleet-overview/FleetAircraft';
import { cameraState } from '../features/cameraStatus';
import CameraPlayer from '../features/fleet-overview/CameraPlayer';
import ActionReview, { buildActionStorageKey, readPendingAction, readPendingActions } from '../features/fleet-overview/ActionReview';
import useFleetResources from '../features/fleet-overview/useFleetResources';
import useFleetAttention from '../features/fleet-overview/useFleetAttention';
import { buildFleetViewModel } from '../features/fleet-overview/fleetViewModel';
import { DISPLAY_FILTERS, displaySnapshotKey, publishDisplaySnapshot, filterFleetAircraft, groupFleetAircraft, renderedFleetAircraft } from '../features/fleet-overview/fleetDisplay';
import { ALL_CLUSTERS, getFleetMenuMembers, getFleetSpacing, getFormationClusters } from '../features/fleet-overview/fleetFormation';
import CommandAircraftControl from '../features/fleet-overview/CommandAircraftControl';
import CommandAircraftPicker from '../features/fleet-overview/CommandAircraftPicker';
import { createTargetSelectionState, getTargetSelectionReview, getTargetSelectionStorageScope, parseTargetSelection, serializeTargetSelection, targetSelectionReducer } from '../features/fleet-overview/targetSelection';
import '../styles/Overview.css';

const FleetMap = lazy(() => import('../features/fleet-overview/FleetMap'));
const PRIMARY = [['TAKE_OFF', 'Takeoff', FaPlaneDeparture], ['HOLD', 'Hold', FaHandPaper], ['LAND', 'Land', FaPlaneArrival], ['RETURN_RTL', 'Return', FaHome]];

function readPreference(key, fallback) {
  try { const value = localStorage.getItem(key); return ['board', 'list', 'map'].includes(value) ? value : fallback; }
  catch (_) { return fallback; }
}

export default function Overview({ runtimeMode = 'unknown', operatorId = '', cameraAccount }) {
  const mode = String(runtimeMode || 'unknown').toLowerCase();
  return <FleetOverview key={`${mode}:${operatorId}`} runtimeMode={mode} operatorId={operatorId} cameraAccount={cameraAccount} />;
}

function FleetOverview({ runtimeMode, operatorId, cameraAccount }) {
  const resources = useFleetResources(runtimeMode);
  const orderRef = useRef([]);
  const mapCamera = useRef(null);
  const rawModel = useMemo(() => buildFleetViewModel(resources.drones, { nowMs: resources.nowMs, previousOrder: orderRef.current,
    displayPolicy: resources.displayPolicy }), [resources.drones, resources.nowMs, resources.displayPolicy]);
  const attention = useFleetAttention(rawModel, resources);
  const model = attention.model;
  useEffect(() => { orderRef.current = model.order; }, [model.order]);
  const [selection, dispatch] = useReducer(targetSelectionReducer, undefined, createTargetSelectionState);
  const [storageWarning, setStorageWarning] = useState('');
  const storageScope = useMemo(() => getTargetSelectionStorageScope({ deploymentId: getBackendURL(), runtimeMode, operatorId, sessionId: 'browser-session' }), [runtimeMode, operatorId]);
  const pendingKey = `mds:fleet-action:v1:${getBackendURL()}:${runtimeMode}:${operatorId || 'session'}`;
  const [pending, setPending] = useState(() => readPendingActions(pendingKey));
  const [intent, setIntent] = useState(null);
  const [takeoff, setTakeoff] = useState(null);
  const [moveTargets, setMoveTargets] = useState(null);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('available');
  const [view, setView] = useState(() => readPreference('mds:fleet-view:v1', 'board'));
  const [more, setMore] = useState(null);
  const [grouped, setGrouped] = useState(false);
  const [clusterFocus, setClusterFocus] = useState(ALL_CLUSTERS);
  const [showSpacing, setShowSpacing] = useState(false);
  const [choosingRecipients, setChoosingRecipients] = useState(false);
  useEffect(() => {
    // Browser receipt reconciliation only: this never sends or retries a command.
    setPending((previous) => {
      const next = readPendingActions(pendingKey);
      return JSON.stringify(previous) === JSON.stringify(next) ? previous : next;
    });
  }, [pendingKey, resources.nowMs]);
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const inspected = model.byId.get(params.get('aircraft')) || null;
  const inspect = (id) => setParams((previous) => { const next = new URLSearchParams(previous); if (id) next.set('aircraft', id); else next.delete('aircraft'); return next; }, { replace: true });
  const groups = useMemo(() => buildSwarmViewModel(resources.swarm, resources.drones)?.clusters || [], [resources.swarm, resources.drones]);
  const formationClusters = useMemo(() => getFormationClusters(groups, model.byId), [groups, model.byId]);
  const focusedCluster = formationClusters.find((group) => group.id === clusterFocus) || null;
  const focusedIds = new Set(focusedCluster?.drones.map((row) => row.hw_id));
  const highlightedIds = focusedIds.has(inspected?.id) ? inspectedBranch(focusedCluster.drones, inspected.id) : focusedIds;
  const menuMembers = useMemo(() => getFleetMenuMembers(model.aircraft, resources.swarm), [model.aircraft, resources.swarm]);
  const formationById = new Map(menuMembers.map((row) => [row.hw_id, row]));
  const spacing = showSpacing && view === 'map'
    ? getFleetSpacing(focusedCluster, menuMembers, model.byId, resources.nowMs, resources.telemetry.receivedAtMs)
    : null;
  useEffect(() => {
    if (!storageScope || !resources.config.response || !resources.telemetry.response || selection.initialized) return;
    let saved;
    try { saved = parseTargetSelection(window[`${storageScope.storage}Storage`].getItem(storageScope.key)); }
    catch (_) { saved = null; setStorageWarning('Selection could not be restored. Review aircraft before sending.'); }
    if (saved?.valid === false) setStorageWarning('Saved selection unreadable. Select aircraft again.');
    dispatch({ type: 'initialize', configuredIds: resources.configuredIds,
      defaultIds: model.aircraft.filter((item) => item.availability.available).map((item) => item.id), savedIds: saved?.ids });
  }, [storageScope, resources.config.response, resources.telemetry.response, resources.configuredIds, model.aircraft, selection.initialized]);
  useEffect(() => {
    if (!storageScope || !selection.initialized) return;
    try { window[`${storageScope.storage}Storage`].setItem(storageScope.key, serializeTargetSelection(selection)); }
    catch (_) { setStorageWarning('Selection will not be remembered in this browser.'); }
  }, [selection, storageScope]);

  useEffect(() => {
    publishDisplaySnapshot(displaySnapshotKey(getBackendURL(), runtimeMode, operatorId),
      { query, filter, grouped, clusterFocus, showSpacing, selectedIds: selection.ids });
  }, [runtimeMode, operatorId, query, filter, grouped, clusterFocus, showSpacing, selection.ids]);

  const selectedIds = new Set(selection.ids);
  const filtered = filterFleetAircraft(model.aircraft, { query, filter, selectedIds,
    matches: (raw, search) => matchesDroneSearchQuery(raw, search, [`D${raw.hw_id}`]) });
  const scoped = clusterFocus === ALL_CLUSTERS ? filtered : filtered.filter((item) => focusedIds.has(item.id));
  const orderedGroups = groupFleetAircraft(scoped, [...formationClusters, ...groups.filter((group) => group.type === 'attention')], true);
  const visible = orderedGroups.flatMap((group) => group.aircraft);
  const displayGroups = grouped || focusedCluster ? orderedGroups : [{ id: 'fleet', aircraft: visible }];
  const rendered = renderedFleetAircraft(visible, view);
  const review = getTargetSelectionReview(selection, resources.configuredIds, rendered.map(item => item.id));
  const runtimeKnown = ['real', 'sitl'].includes(runtimeMode);
  const [camera, setCamera] = useState(null);
  const cameraEnabled = cameraAccount && runtimeKnown && window.location.protocol === 'https:'
    && getBackendURL() === window.location.origin;
  const watching = camera && cameraEnabled && camera.account === cameraAccount;
  const watched = watching ? model.byId.get(camera.id) : null;
  useEffect(() => { if (camera && !watching) setCamera(null); }, [camera, watching]);
  const openCamera = id => setCamera({ id, account: cameraAccount });
  const canAct = runtimeKnown && selection.initialized && review.count > 0 && !review.unresolvedIds.length;
  const clock = getFleetReferenceClock(resources.drones, resources.nowMs);
  const chooseView = (next) => { setView(next); try { localStorage.setItem('mds:fleet-view:v1', next); } catch (_) {} };
  const clearClusterFocus = () => { setClusterFocus(ALL_CLUSTERS); setShowSpacing(false); };
  const showRecipients = () => { setFilter('selected'); setQuery(''); clearClusterFocus(); if (view === 'map') chooseView('list'); };
  const handleAircraftMenu = (actionName, id) => {
    if (!model.byId.has(id)) return;
    if (actionName === 'inspect') inspect(id);
    else {
      if (document.fullscreenElement) document.exitFullscreen?.();
      navigate('/swarm-design', { state: { aircraftIntent: { id, action: actionName } } });
    }
  };
  const closeReview = () => { setIntent(null); setPending(readPendingActions(pendingKey)); };
  const request = (body, ids = selection.ids) => {
    if (!runtimeKnown || !ids.length || ids.some((id) => !resources.configuredIds.includes(id))) return;
    const command = { ...body, target_drone_ids: [...ids], uiMeta: { ...body.uiMeta,
      targetLabel: `${ids.length} aircraft`, targetDescriptor: ids.map((id) => `${model.byId.get(id)?.label || 'Aircraft'} · H${id}`).join(', ') } };
    delete command.target_scope;
    setMore(null);
    if (body.mission_type === DRONE_ACTION_TYPES.TAKE_OFF) setTakeoff({ ...command, takeoff_altitude: body.takeoff_altitude ?? 10 });
    else {
      const key = buildActionStorageKey(pendingKey, command);
      if (!key) return;
      const saved = readPendingAction(key);
      const legacy = pending.find((entry) => buildActionStorageKey(pendingKey, entry.command) === key);
      setIntent({ storageKey: saved ? key : legacy?.storageKey || key,
        command: saved || legacy ? { ...(saved || legacy.command), recover: true } : command });
    }
  };
  const action = (key, item = null) => {
    if (item) inspect(null);
    request({ mission_type: DRONE_ACTION_TYPES[key], trigger_time: 0, uiMeta: { operatorLabel: PRIMARY.find(([candidate]) => candidate === key)?.[1] || key } }, item ? [item.id] : selection.ids);
  };
  const openMove = (item) => { inspect(null); setMore(null); setMoveTargets([item.id]); };
  const openMore = (item = null) => {
    const ids = item ? [item.id] : [...selection.ids];
    inspect(null);
    setMore({ ids, label: ids.slice(0, 2).map((id) => `${model.byId.get(id)?.label || 'Aircraft'} · H${id}`).join(', ')
      + (ids.length > 2 ? ` · +${ids.length - 2}` : '') });
  };
  const moveItem = more?.ids.length === 1 ? model.byId.get(more.ids[0]) : null;
  const canPrecisionMove = Boolean(moveItem?.current && moveItem.flightState === 'Airborne');
  const removeUnavailable = ({ command, remainingIds }) => {
    if (!remainingIds.length) return;
    const { idempotency_key, recover, ...unsent } = command;
    request(unsent, remainingIds);
  };
  const renderTile = (item) => <AircraftTile key={item.id} item={item} list={view === 'list'} selected={selectedIds.has(item.id)} inspected={inspected?.id === item.id}
    onCamera={cameraEnabled ? openCamera : undefined}
    onInspect={inspect} onToggle={id => dispatch({ type: 'toggle', id })}
    parentName={model.byId.get(formationById.get(item.id)?.follow)?.label} follow={formationById.get(item.id)?.follow} clusterFocused={highlightedIds.has(item.id)}
    selectionDisabled={!selection.initialized || Boolean(intent || takeoff || more || moveTargets || choosingRecipients)} />;

  return <AircraftMenuProvider scope={JSON.stringify([pendingKey, view, clusterFocus, filter, query])}
    members={menuMembers} onAction={handleAircraftMenu} canJog={(id) => model.byId.get(id)?.flightState === 'Airborne'}>
    <main className="fleet-overview" aria-label="Fleet overview">
    <header className="fleet-overview__header"><div><span className="fleet-eyebrow">OPERATIONS</span><h1>Overview</h1></div>
      <div className="fleet-status-strip" aria-label="Fleet status"><strong className={`fleet-runtime is-${runtimeMode}`}>{runtimeMode.toUpperCase()}</strong>
        <span title={`${model.summary.available} available of ${model.summary.total} configured aircraft`} aria-label={`${model.summary.available} available of ${model.summary.total}`}><FaBroadcastTower aria-hidden="true" /> {model.summary.available}<small> / {model.summary.total}</small></span>
        <span title={`${model.summary.airborne} airborne`} aria-label={`${model.summary.airborne} airborne`}><FaPlane aria-hidden="true" /> {model.summary.airborne}</span>
        {model.summary.attention > 0 && <button type="button" className="tone-warning" title="Show aircraft needing attention" aria-label={`Show ${model.summary.attention} aircraft needing attention`}
          onClick={() => setFilter(filter === 'attention' ? 'all' : 'attention')} aria-pressed={filter === 'attention'}>
          <FaExclamationTriangle aria-hidden="true" /> {model.summary.attention}</button>}</div>
    </header>
    {storageWarning && <div role="status" className="fleet-inline-warning">{storageWarning}</div>}
    {pending.length > 0 && <div role="alert" className="fleet-inline-warning"><details><summary>{pending.length} unconfirmed action{pending.length === 1 ? '' : 's'}</summary>
      {pending.map((entry) => <button type="button" key={entry.storageKey} onClick={() => setIntent({ storageKey: entry.storageKey, command: { ...entry.command, recover: true } })}>
        Check {getCommandName(entry.command.mission_type)} · {entry.command.target_drone_ids.length} aircraft</button>)}
    </details></div>}
    <section className="fleet-toolbar" aria-label="Aircraft display">
      <label className="fleet-search"><span className="fleet-visually-hidden">Find aircraft</span><input type="search" placeholder="Find aircraft" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
      <label className="fleet-display-filter"><span title="Display only; command recipients are set beside the flight controls"><FaEye aria-hidden="true" /> Show</span><select aria-label="Show aircraft" value={filter} onChange={(event) => setFilter(event.target.value)}>
        {Object.entries(DISPLAY_FILTERS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      {(formationClusters.length > 0 || clusterFocus !== ALL_CLUSTERS) && <label className="fleet-display-filter">
        <span title="Display only; command recipients are set beside the flight controls"><FaLayerGroup aria-hidden="true" /> Cluster</span>
        <select aria-label="Focus cluster" value={clusterFocus} onChange={(event) => { setClusterFocus(event.target.value); setShowSpacing(false); }}>
          <option value={ALL_CLUSTERS}>All aircraft</option>
          {formationClusters.map((group) => <option key={group.id} value={group.id}>{group.label}</option>)}
          {clusterFocus !== ALL_CLUSTERS && !focusedCluster && <option value={clusterFocus}>D{clusterFocus} unavailable</option>}
        </select>
      </label>}
      {formationClusters.length > 1 && clusterFocus === ALL_CLUSTERS && view !== 'map' && <button type="button" className="fleet-group-toggle" title="Group display by cluster" aria-label="Group by cluster" aria-pressed={grouped} onClick={() => setGrouped(!grouped)}><FaLayerGroup aria-hidden="true" /></button>}
      <div className="fleet-view-switch" role="group" aria-label="Aircraft view">{[['board', 'Board', FaBorderAll], ['list', 'List', FaList], ['map', 'Map', FaMapMarkedAlt]].map(([key, label, Icon]) =>
        <button type="button" key={key} aria-label={label} title={`${label} view`} aria-pressed={view === key} onClick={() => chooseView(key)}><Icon aria-hidden="true" /></button>)}</div>
    </section>
    <div className="fleet-surface">
      {resources.loading ? <p role="status">Loading aircraft…</p> : view === 'map' ? <Suspense fallback={<p role="status">Loading map…</p>}>
        <FleetMap aircraft={visible} selectedIds={selectedIds} onInspect={inspect} onShowUnmapped={() => { chooseView('list'); setFilter('unmapped'); }}
          formationById={formationById} focusedCluster={focusedCluster} highlightedIds={highlightedIds} spacing={spacing}
          showSpacing={showSpacing} onToggleSpacing={() => setShowSpacing((value) => !value)}
          cameraMemory={mapCamera} inspected={!more && !intent && !takeoff && !moveTargets ? inspected : null} nowMs={resources.nowMs} />
      </Suspense> : <section aria-label="Aircraft">{displayGroups.map((group) => <React.Fragment key={group.id}>
        {group.label && <h2 className={`fleet-cluster-heading${group.id === focusedCluster?.id ? ' is-focused' : ''}`}>{group.label}<small>{group.aircraft.length}</small></h2>}
        <div className={`fleet-board ${view === 'list' ? 'fleet-board--list' : ''}`}>{group.aircraft.map(renderTile)}</div>
      </React.Fragment>)}</section>}
      {!resources.loading && !visible.length && <div className="fleet-empty"><h2>{model.summary.total ? 'No matching aircraft' : 'No configured aircraft'}</h2>
        {model.summary.total ? <button type="button" onClick={() => { setFilter('all'); setQuery(''); clearClusterFocus(); }}>Clear filters</button> : <Link to="/fleet-enrollment">Set up aircraft →</Link>}</div>}
    </div>
    {more && <MoreActionsPanel targetCount={more.ids.length} targetLabel={more.label} runtimeMode={runtimeMode} referenceNowMs={clock.referenceNowMs}
      onClose={() => setMore(null)} onSendCommand={(body) => request(body, more.ids)} canPrecisionMove={canPrecisionMove}
      onRequestPrecisionMove={() => { if (canPrecisionMove) openMove(moveItem); }} />}
    <div className="fleet-overview__dock">
      {watching && <CameraPlayer key={camera.id} request={camera} name={watched?.label} mode={runtimeMode}
        availability={cameraState(watched)} onClose={() => setCamera(null)} />}
      <footer className="fleet-action-rail" aria-label="Selected aircraft actions">
        <CommandAircraftControl ids={selection.ids} aircraft={model.aircraft} review={review} map={view === 'map'}
          disabled={!selection.initialized || Boolean(intent || takeoff || more || moveTargets)} onOpen={() => { inspect(null); setChoosingRecipients(true); }} onShowRecipients={showRecipients} />
        <div className="fleet-action-rail__buttons">{PRIMARY.map(([key, label, Icon]) => <button key={key} type="button" disabled={!canAct} onClick={() => action(key)}
          title={key === 'RETURN_RTL' ? 'Immediate PX4 RTL · no sequencing' : undefined}><Icon aria-hidden="true" /><span>{label}</span></button>)}
          <button type="button" aria-label="More" title="More aircraft actions" aria-expanded={Boolean(more)} disabled={!canAct} onClick={() => openMore()}><FaEllipsisH aria-hidden="true" /></button></div>
      </footer>
    </div>
    {choosingRecipients && <CommandAircraftPicker selectedIds={selection.ids} configuredIds={resources.configuredIds} aircraft={model.aircraft} groups={groups}
      onClose={() => setChoosingRecipients(false)} onApply={ids => { dispatch({ type: 'group', ids }); setChoosingRecipients(false); }} />}
    {view !== 'map' && inspected && !more && !intent && !takeoff && !moveTargets && <AircraftInspector item={inspected}
      onCamera={cameraEnabled ? openCamera : undefined} onClose={() => inspect(null)} onAction={action} onMove={openMove} onMore={openMore}
      parentName={model.byId.get(formationById.get(inspected.id)?.follow)?.label} follow={formationById.get(inspected.id)?.follow} spacing={spacing?.get(inspected.id)} />}
    {intent && <ActionReview key={`${intent.storageKey}:${intent.command.idempotency_key || 'review'}`} intent={intent.command} storageKey={intent.storageKey} runtimeMode={runtimeMode} aircraft={model.aircraft}
      onClose={closeReview} onResolved={() => setPending(readPendingActions(pendingKey))} onRemoveUnavailable={removeUnavailable} />}
    <TakeoffDialog open={Boolean(takeoff)} command={takeoff} aircraft={resources.drones} onClose={() => setTakeoff(null)} />
    {moveTargets && <FleetMoveControl key={`${runtimeMode}:${operatorId}:${moveTargets[0]}`} targetId={moveTargets[0]}
      owner={model.byId.get(moveTargets[0])?.raw?.last_control_command_id}
      targetLabel={model.byId.get(moveTargets[0])?.label} runtimeMode={runtimeMode} operatorId={operatorId} onClose={() => setMoveTargets(null)} />}
    </main>
  </AircraftMenuProvider>;
}
