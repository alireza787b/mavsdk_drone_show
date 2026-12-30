import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FaGlobeAmericas, FaSatelliteDish } from 'react-icons/fa';
import { useNavigate } from 'react-router-dom';
import Globe from '../components/Globe';
import GlobeMapView from '../components/GlobeMapView';
import GlobeControlBox, { GlobeDisplayControls } from '../components/GlobeControlBox';
import MapAircraftInspector from '../components/MapAircraftInspector';
import ViewFullscreen from '../components/ViewFullscreen';
import { AircraftMenuProvider } from '../components/AircraftMenu';
import ViewModeToggle, { VIEW_MODES } from '../components/map/ViewModeToggle';
import { EmptyState, PageShell, StatusBadge } from '../components/ui';
import { ActionButton } from '../components/ui/ActionButton';
import { getBackendURL } from '../config/apiConfig';
import useFleetResources from '../features/fleet-overview/useFleetResources';
import useFleetAttention from '../features/fleet-overview/useFleetAttention';
import { buildFleetViewModel } from '../features/fleet-overview/fleetViewModel';
import { displaySnapshotKey, filterFleetAircraft, groupFleetAircraft, readDisplaySnapshot } from '../features/fleet-overview/fleetDisplay';
import { ALL_CLUSTERS, getFleetMenuMembers, getFleetSpacing, getFormationClusters } from '../features/fleet-overview/fleetFormation';
import { useBriefLossGraceByKey } from '../hooks/useBriefLossGrace';
import useFetch from '../hooks/useFetch';
import { GCS_ROUTE_KEYS } from '../services/gcsApiService';
import { aircraftName } from '../utilities/aircraftName';
import { matchesDroneSearchQuery } from '../utilities/dronePresentation';
import { getDroneReferenceNowMs } from '../utilities/droneRuntimeStatus';
import { buildGlobeDroneViewModels } from '../utilities/globeTelemetryViewModel';
import { canPlace } from '../utilities/liveSceneCamera';
import { buildSwarmViewModel } from '../utilities/swarmDesignUtils';
import { currentHeading } from '../utilities/swarmSpacing';
import '../styles/GlobeView.css';

function useGlobeFleet(resources, display, scope) {
  const { drones, swarm, telemetry, config, nowMs, displayPolicy } = resources;
  const rawModel = useMemo(() => buildFleetViewModel(drones, { nowMs, displayPolicy }), [drones, nowMs, displayPolicy]);
  const { model } = useFleetAttention(rawModel, resources);
  const groups = useMemo(() => buildSwarmViewModel(swarm, drones)?.clusters || [], [swarm, drones]);
  const clusters = getFormationClusters(groups, model.byId);
  const focused = clusters.find(group => group.id === display.clusterFocus);
  const included = new Set(focused?.drones.map(row => row.hw_id));
  const members = getFleetMenuMembers(model.aircraft, swarm);
  const assignments = new Map(members.map(row => [row.hw_id, row]));
  const spacing = display.showSpacing && focused ? getFleetSpacing(focused, members, model.byId, nowMs, telemetry.receivedAtMs) : null;
  const selectedIds = new Set(display.selectedIds);
  const filtered = filterFleetAircraft(model.aircraft, { ...display, selectedIds,
    matches: (raw, query) => matchesDroneSearchQuery(raw, query, [`D${raw.hw_id}`]) });
  const scoped = display.clusterFocus === ALL_CLUSTERS ? filtered : filtered.filter(item => included.has(item.id));
  const ordered = groupFleetAircraft(scoped, [...clusters, ...groups.filter(group => group.type === 'attention')], true);
  const visible = ordered.flatMap(group => group.aircraft);
  const roster = display.grouped || focused ? ordered : [{ id: 'all', aircraft: visible }];
  const fleet = useMemo(() => buildGlobeDroneViewModels(Object.fromEntries(drones.map(row => [row.hw_id, row])),
    config.response?.data, nowMs, model.byId), [config.response, drones, nowMs, model.byId]);
  const byId = new Map(fleet.map(drone => {
    const id = String(drone.hw_id);
    const age = drone.global_position_age_ms;
    const elapsed = Math.max(0, nowMs - telemetry.receivedAtMs);
    const ageText = Number.isFinite(age) && Number.isFinite(elapsed) ? Math.floor((age + elapsed) / 1000) + ' s ago' : 'Age unknown';
    return [id, { ...drone, hw_id: id, ageText, displayName: aircraftName(assignments.get(id) || drone, members),
      follow: assignments.get(id)?.follow, recipient: selectedIds.has(id),
      heading: currentHeading(drone, getDroneReferenceNowMs(drone, nowMs)) }];
  }));
  const observations = useBriefLossGraceByKey([...byId.values()].map(row => ({
    key: row.hw_id, missing: row.noMapFix, value: row.noMapFix ? null : { position: row.position,
      stamp: Number.isFinite(row.global_position_age_ms) ? telemetry.receivedAtMs - row.global_position_age_ms : null },
  })), scope);
  const plotted = visible.filter(item => byId.has(item.id)).map(item => {
    const row = byId.get(item.id);
    const observation = observations.get(item.id);
    if (!observation.retained) return row;
    const { position, stamp } = observation.value;
    const delayed = Number.isFinite(stamp) ? `Last seen ${Math.floor((nowMs - stamp) / 1000)} s ago` : 'Last seen · age unknown';
    return { ...row, position, noMapFix: false, heading: null, delayed, runtime_indicator_class: 'lost' };
  });
  return { model, byId, plotted, roster, members, spacing, clusters, focused };
}

function initialView() {
  try {
    const saved = localStorage.getItem('mds:globe-view');
    if (Object.values(VIEW_MODES).includes(saved)) return saved;
  } catch (_) {}
  return VIEW_MODES.MAP;
}

export default function GlobeView({ runtimeMode = 'unknown', operatorId = '' }) {
  const mode = String(runtimeMode || 'unknown').toLowerCase();
  const scope = displaySnapshotKey(getBackendURL(), mode, operatorId);
  return <FleetWorkspace key={scope} scope={scope} mode={mode} />;
}

function FleetWorkspace({ mode, scope }) {
  const resources = useFleetResources(mode);
  const navigate = useNavigate();
  const root = useRef(null);
  const [display, setDisplay] = useState(() => readDisplaySnapshot(scope));
  const [view, setView] = useState(initialView);
  const [expanded, setExpanded] = useState(true);
  const [selected, setSelected] = useState(null);
  const [locate, setLocate] = useState(null);
  const [tracking, setTracking] = useState(null);
  const [projection, setProjection] = useState('3d');
  const [retrying, setRetrying] = useState(false);
  const [trajectoryPaths, setTrajectoryPaths] = useState({});
  const map = view === VIEW_MODES.MAP;
  const [visited, setVisited] = useState(() => new Set([view]));
  const { data: originData, error: originError } = useFetch(GCS_ROUTE_KEYS.origin);
  const origin = !originError && canPlace(originData, 'top') ? originData : null;
  const { model, byId, plotted, roster, members, spacing, clusters, focused } = useGlobeFleet(resources, display, scope);
  useEffect(() => {
    setTrajectoryPaths(previous => {
      let changed = false;
      const next = { ...previous };
      plotted.forEach(drone => {
        if (drone.delayed || drone.noMapFix || !drone.position?.slice(0, 2).every(Number.isFinite)) return;
        const id = String(drone.hw_id);
        const point = [drone.position[0], drone.position[1], drone.position[2]];
        const prior = next[id] || [];
        const last = prior[prior.length - 1];
        if (last && last.every((value, index) => value === point[index])) return;
        next[id] = [...prior, point].slice(-180);
        changed = true;
      });
      return changed ? next : previous;
    });
  }, [plotted]);
  const inspected = byId.get(selected);
  const heightRequired = !map && projection !== 'top';
  const positioned = plotted.filter(d => !d.delayed && !d.noMapFix && (!heightRequired || Number.isFinite(d.position[2])));
  const canLocate = positioned.some(d => d.hw_id === selected);
  const delayed = plotted.filter(d => d.delayed || !model.byId.get(d.hw_id)?.current).length;
  useEffect(() => { if (!canLocate) setTracking(null); }, [canLocate]);
  const inspect = id => { setTracking(null); setLocate(null); setSelected(id); };
  const changeView = next => {
    setTracking(null);
    setLocate(null);
    setView(next);
    setVisited(prior => new Set([...prior, next]));
    try { localStorage.setItem('mds:globe-view', next); } catch (_) {}
  };
  const action = (name, id) => {
    if (!byId.has(id)) return;
    if (name === 'inspect') inspect(id);
    else {
      if (document.fullscreenElement === root.current) document.exitFullscreen();
      navigate('/swarm-design', { state: { aircraftIntent: { id, action: name } } });
    }
  };
  const retry = async () => {
    setRetrying(true);
    try { await Promise.allSettled([resources.telemetry.refresh(), resources.config.refresh()]); }
    finally { setRetrying(false); }
  };
  const common = { drones: plotted, selectedDroneId: selected, onSelectDrone: inspect, spacing, origin, onTrack: setTracking,
    trajectoryPaths, showTrajectories: display.showTrajectories === true };
  const displayChange = change => setDisplay(previous => ({ ...previous, ...change }));
  const error = !resources.telemetry.response && resources.telemetry.error;
  const reset = () => displayChange({ filter: 'all', query: '', clusterFocus: ALL_CLUSTERS, showSpacing: false });
  return <PageShell className="globe-view-container" title="Fleet Map" icon={<FaGlobeAmericas />} docsRoute="/globe-view"
    status={<StatusBadge tone={resources.telemetry.error || delayed ? 'warning' : 'info'}>
      {mode.toUpperCase()} · {positioned.length}/{plotted.length} positioned · {delayed} delayed{resources.telemetry.error && ' · Updates delayed'}
    </StatusBadge>}>
    {resources.loading ? <EmptyState className="globe-view-state" icon={<FaSatelliteDish />} title="Loading telemetry" />
      : error ? <EmptyState className="globe-view-state" title="Telemetry unavailable" detail="Aircraft updates are unavailable. Reconnecting."
        action={<ActionButton phase={retrying ? 'pending' : 'error'} onRetry={retry} pendingLabel="Connecting…">Retry</ActionButton>} />
        : <AircraftMenuProvider scope={JSON.stringify([scope, view, display])} members={members} onAction={action}
          canJog={id => model.byId.get(id)?.flightState === 'Airborne'}>
          <section className="globe-workspace" ref={root}>
            <div className="globe-tools">
              <ViewModeToggle viewMode={view} onChange={changeView} />
              <GlobeDisplayControls {...{ display, clusters, focused, expanded }} map={map} onDisplay={displayChange} onExpand={() => setExpanded(!expanded)} />
              <ViewFullscreen container={root} />
            </div>
            {expanded && <GlobeControlBox groups={roster} {...{ byId, selected, heightRequired }} onSelect={inspect} />}
            {!byId.size ? <EmptyState title="No telemetry targets" detail="No configured or live drones are available for the current runtime." />
              : !plotted.length && <div className="globe-tools">No matching aircraft <button type="button" onClick={reset}>Clear filters</button></div>}
            <div className="globe-stage">
              <div className="globe-surface">
                {visited.has(VIEW_MODES.MAP) && <div hidden={!map}><GlobeMapView {...common} active={map} tracking={map ? tracking : null} fitScope={display.clusterFocus}
                  locate={map ? locate : null} canShowSpacing={Boolean(focused)} showSpacing={display.showSpacing}
                  onToggleSpacing={() => displayChange({ showSpacing: !display.showSpacing })}
                  onToggleTrajectories={() => displayChange({ showTrajectories: !display.showTrajectories })} /></div>}
                {visited.has(VIEW_MODES.SCENE_3D) && <div hidden={map}><Globe {...common} onView={setProjection}
                  tracking={!map && tracking} locate={!map ? locate : null} /></div>}
              </div>
              {inspected && <MapAircraftInspector key={selected} drone={inspected} item={model.byId.get(selected)}
                onClose={() => inspect(null)} onLocate={() => setLocate({ id: selected })} canLocate={canLocate}
                tracking={tracking === selected} onTrack={() => setTracking(tracking ? null : selected)}
                spacing={spacing?.get(selected)} parentName={inspected.follow != null && (byId.get(String(inspected.follow))?.displayName || 'H' + inspected.follow)} />}
            </div>
          </section>
        </AircraftMenuProvider>}
  </PageShell>;
}
