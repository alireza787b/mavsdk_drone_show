import { Px4MissionIndicators, usePx4Fleet } from '../components/ui/Px4ArmingStatus';
import React, { useEffect, useMemo, useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { MdFlightTakeoff, MdHome, MdPauseCircleOutline, MdStop } from 'react-icons/md';
import { ConfirmDialog, OperatorCard, OperatorNotice, PageShell, StatusBadge } from '../components/ui';
import ShowMetrics from '../components/ShowMetrics';
// Load operation styles before installation styles, as in CustomShowWorkspace.
import ShowScheduleFields from '../components/ShowScheduleFields';
import ShowDesignSetup from '../components/ShowDesignSetup';
import ShowPlotImage from '../components/ShowPlotImage';
import ShowAnalysisDetails from '../components/ShowAnalysisDetails';
import SequentialReturnControl from '../components/SequentialReturnControl';
import DeviationView from '../components/DeviationView';
import DronePositionMap from '../components/DronePositionMap';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import useShowAircraftSelection from '../hooks/useShowAircraftSelection';
import useCommandDispatch from '../hooks/useCommandDispatch';
import useShowOperation, { useShowObservationPresentation } from '../hooks/useShowOperation';
import ShowReceiptRecovery from '../components/ShowReceiptRecovery';
import { GCS_ROUTE_KEYS } from '../services/gcsApiService';
import { getCommandName } from '../constants/droneConstants';
import { getMissionExecutionPolicy } from '../utilities/commandExecutionPolicy';
import { buildShowCommand, formatShowOperationStart, formatShowStart, showReadiness, SHOW_MODES, SHOW_OPERATION_PHASES as PHASES } from '../utilities/droneShowWorkspace';
import '../styles/DroneShowWorkspace.css';

const ACTIONS = { launch: 'Launch show', hold: 'Hold', land: 'Land here', rtl: 'Immediate RTL', cancel: 'Cancel show' };

function ReadinessRow({ label, ready, detail, caution = false, action = null, status = null, lastKnown = false }) {
  const tone = lastKnown ? 'muted' : ready && !caution ? 'success' : 'warning';
  return <div className="drone-show-workspace__readiness-row">
    <span className={`drone-show-workspace__signal drone-show-workspace__signal--${tone}`} aria-hidden="true" />
    <span>{label}</span><StatusBadge tone={tone} title={lastKnown ? 'Last reported' : undefined}
      aria-label={lastKnown ? 'Ready · last reported' : undefined}>{status || (ready ? (caution ? 'Review' : 'Ready') : 'Check')}</StatusBadge>
    {detail && <small>{detail}</small>}
    {action}
  </div>;
}

export default function DroneShowWorkspace({ runtimeMode = 'unknown' }) {
  const location = useLocation();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') === 'setup' ? 'setup' : 'operate';
  const [revision, setRevision] = useState(0);
  const [mode, setMode] = useState('global-auto');
  const [schedule, setSchedule] = useState({ scheduleMode: 'now', timeDelay: 10, selectedDateTime: '' });
  const [review, setReview] = useState(null);
  const px4 = usePx4Fleet(review?.action === 'launch');
  const dispatch = useCommandDispatch('show', runtimeMode);
  const { busy } = dispatch;
  const [error, setError] = useState('');
  const [aircraftFilter, setAircraftFilter] = useState('');
  const [layoutOpen, setLayoutOpen] = useState(location.hash === '#launch-geometry');
  const [layoutView, setLayoutView] = useState('plot');
  useEffect(() => {
    if (location.hash !== '#launch-geometry') return;
    setLayoutOpen(true);
    document.getElementById('launch-geometry')?.scrollIntoView({ block: 'nearest' });
  }, [location.hash]);
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => { const timer = setInterval(() => setNow(performance.now()), 1000); return () => clearInterval(timer); }, []);
  const workspaceState = useGcsResourcePolling(GCS_ROUTE_KEYS.showWorkspace, 15000, revision);
  const operationState = useShowOperation(1, runtimeMode);
  const originState = useGcsResourcePolling(GCS_ROUTE_KEYS.origin, 15000, revision);
  const geometryState = useGcsResourcePolling(mode === 'global-auto' || layoutOpen ? GCS_ROUTE_KEYS.positionDeviations : null, 5000, revision);
  const positionsState = useGcsResourcePolling(layoutOpen ? GCS_ROUTE_KEYS.dronePositions : null, 10000, revision);
  const trajectoryPositionsByPosId = useMemo(() => Object.fromEntries(
    (Array.isArray(positionsState.data) ? positionsState.data : []).map(row => [String(row.pos_id), row])
  ), [positionsState.data]);
  const layoutOriginReady = [originState.data?.lat, originState.data?.lon]
    .every(value => typeof value === 'number' && Number.isFinite(value));
  const workspace = workspaceState.data;
  const operation = operationState.data;
  const fleet = useMemo(() => operation?.fleet || [], [operation]);
  const [targetIds, setTargetIds] = useShowAircraftSelection(fleet, runtimeMode);
  const selectedFleet = fleet.filter(d => targetIds.includes(String(d.hw_id)));
  const unreadyFleet = selectedFleet.filter(d => !d.telemetry_fresh || d.armed !== false);
  const visibleFleet = fleet.filter(d => `${d.name} ${d.hw_id} ${d.pos_id}`.toLowerCase().includes(aircraftFilter.toLowerCase()));
  const revealEvidence = (event, id) => {
    event.preventDefault();
    const panel = document.getElementById(id);
    if (panel) { panel.open = true; panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }
  };
  const recoveryIds = operation?.operation_target_ids?.length ? operation.operation_target_ids : targetIds;
  const recoveryNames = recoveryIds.map((id) => fleet.find((d) => d.hw_id === id)?.name || `HW ${id}`);
  const readiness = showReadiness({ workspace, operation, mode, origin: originState.data, deviations: geometryState.data, targetIds });
  const active = operation?.state === 'active';
  const recoveryDisabled = action => busy || !dispatch.enabled || !recoveryIds.length || Boolean(dispatch.pending[action]);
  const referenceNowMs = Number(operation?.timestamp) + now - operationState.receivedAt;
  const operationFresh = !operationState.error && now - operationState.receivedAt < 5000;
  const display = useShowObservationPresentation(operation, operationFresh, runtimeMode, operationState.error);
  const aircraftLastKnown = display.retained ? readiness.fleetReady : operationFresh && unreadyFleet.length > 0
    && unreadyFleet.every(d => !d.telemetry_fresh && display.aircraft.get(String(d.hw_id))?.value?.armed === false);
  const fresh = operationFresh
    && !workspaceState.error && now - workspaceState.receivedAt < 20000
    && (mode !== 'global-auto' || (!originState.error && now - originState.receivedAt < 20000
      && !geometryState.error && now - geometryState.receivedAt < 8000));
  const ready = readiness.ready && !active && fresh && !dispatch.pending.launch && ['real', 'sitl'].includes(runtimeMode);
  // Cached observations inform the review. The command-bound node preparation
  // owns live admission; a poll gap must not turn a launch into a dead control.
  const canLaunch = readiness.packageReady && readiness.mappingReady && readiness.originReady
    && readiness.analysisReady && !active && dispatch.enabled && !dispatch.pending.launch;
  const startStatus = formatShowOperationStart(operation, referenceNowMs, operationFresh);
  const packageInfo = workspace?.package || {};
  const metrics = workspace?.metrics?.metrics || {};
  const phase = operation?.phase || 'idle';
  const selectedMode = SHOW_MODES.find((m) => m.value === mode);
  const scopeKey = JSON.stringify([targetIds, recoveryIds, packageInfo, mode, schedule, runtimeMode,
    selectedFleet.map(d => [d.hw_id, d.pos_id])]);
  const openReview = (action) => {
    setError('');
    try {
      const ids = [...(action === 'launch' ? targetIds : recoveryIds)];
      const command = buildShowCommand(action, ids, { mode, ...schedule, delay: schedule.timeDelay, referenceNowMs });
      setReview({ action, ids, scopeKey, command });
    } catch (exc) { setError(exc.message); }
  };
  const execute = async () => {
    if (!review || busy) return;
    if (review.scopeKey !== scopeKey || (review.action === 'launch' && !canLaunch)) {
      setReview(null); setError('Readiness or selection changed. Review again.'); return;
    }
    if (await dispatch.submit(review.action, review.command)) setReview(null);
  };

  return <PageShell className="drone-show-workspace" title="Drone Show"
    status={tab === 'operate' && <StatusBadge tone={ready ? 'success' : 'info'}>{active ? PHASES[phase] || 'Active' : ready ? 'Ready' : 'Review'}</StatusBadge>}>
    <div className="drone-show-workspace__tabs" role="tablist" aria-label="Drone Show workspace">
      {['operate', 'setup'].map((key) => <button type="button" role="tab" key={key}
        id={`show-tab-${key}`} aria-controls={`show-panel-${key}`} aria-selected={tab === key}
        className={tab === key ? 'is-active' : ''} onClick={() => setParams({ tab: key })}>
        {key === 'operate' ? 'Operate' : 'Design / Setup'}</button>)}
    </div>
    {tab === 'operate' && (workspaceState.error || (operationState.error && !display.retained)) && <OperatorNotice tone="warning" title="Connection unavailable">Live observations unavailable. Commands check current aircraft state.</OperatorNotice>}
    {error && <OperatorNotice tone="warning" title="Check command status">{error}</OperatorNotice>}
    <ShowReceiptRecovery dispatch={dispatch} />
    {tab === 'operate' && <div className="drone-show-workspace__summary">
      <div className="drone-show-workspace__summary-heading">
        <div><span className="drone-show-workspace__eyebrow">Station show</span><strong>{packageInfo.available ? (packageInfo.filename || metrics.show_info?.filename || packageInfo.name || 'Installed show') : 'No show loaded'}</strong></div>
        <span className="drone-show-workspace__summary-state">{packageInfo.available ? 'Loaded' : 'Awaiting import'}</span>
      </div>
      <ShowMetrics workspace={workspace} />
    </div>}
    <section id={`show-panel-${tab}`} role="tabpanel" aria-labelledby={`show-tab-${tab}`}>
      {tab === 'operate' ? <div className="drone-show-workspace__operate">
        <div className="drone-show-workspace__operation-rail" role="status">
          <div className="drone-show-workspace__operation-title"><span className="drone-show-workspace__eyebrow">Operation</span><strong
            title={display.retained ? 'Last reported' : undefined}>{operationFresh || display.retained ? PHASES[phase] || phase : 'Outcome unconfirmed'}</strong><small>{operation?.mission_type != null ? getCommandName(operation.mission_type) : 'No show dispatched'}</small>{startStatus && <small>{startStatus}</small>}</div>
          <div className="drone-show-workspace__operation-progress" aria-label="Mission progress"><span style={{ width: `${operation?.progress_percent || 0}%` }} /></div>
          <div className="drone-show-workspace__operation-stats"><span><b>{operationFresh ? fleet.filter((d) => d.telemetry_fresh).length : 0}/{fleet.length}</b> live</span><span><b>{operation?.command?.executions?.succeeded || 0}</b> complete{!operationFresh ? ' · last known' : ''}</span></div>
        </div>
        <div className="drone-show-workspace__operate-grid">
          <OperatorCard className="drone-show-workspace__controls">
            <h2>Flight control</h2>
            <label className="drone-show-workspace__field">Position reference<select aria-label="Position reference" value={mode} disabled={active || busy} onChange={(e) => setMode(e.target.value)}>
              {SHOW_MODES.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
            </select></label>
            <ShowScheduleFields value={schedule} onChange={setSchedule} referenceNowMs={referenceNowMs} disabled={active || busy} />
            <div className="drone-show-workspace__action-grid">
              <button type="button" className="drone-show-workspace__action drone-show-workspace__action--launch" disabled={!canLaunch || busy} onClick={() => openReview('launch')}><MdFlightTakeoff />Launch show</button>
              <button type="button" className="drone-show-workspace__action drone-show-workspace__action--hold" disabled={recoveryDisabled('hold')} onClick={() => openReview('hold')}><MdPauseCircleOutline />Hold</button>
              <button type="button" className="drone-show-workspace__action drone-show-workspace__action--return" disabled={recoveryDisabled('rtl')} onClick={() => openReview('rtl')}><MdHome />Immediate RTL</button>
            </div>
            <details className="drone-show-workspace__advanced"><summary>Other actions</summary>
              <SequentialReturnControl compact targetIds={recoveryIds} targetNames={recoveryNames} contextKey={operation?.command_id || 'show'} />
              {['land', 'cancel'].map((action) => <button className="operator-button operator-button--ghost" type="button" key={action} disabled={recoveryDisabled(action)} onClick={() => openReview(action)}><MdStop />{ACTIONS[action]}</button>)}
            </details>
          </OperatorCard>
          <OperatorCard className="drone-show-workspace__readiness">
            <h2>Show setup</h2>
            <ReadinessRow label="Package & aircraft slots" ready={readiness.packageReady && readiness.mappingReady} detail={!readiness.mappingReady ? 'Review package and hardware assignments.' : null} action={!readiness.mappingReady ? <Link to="/mission-config?station=1">Open Mission Config</Link> : null} />
            <ReadinessRow label="Aircraft observations" ready={(operationFresh && readiness.fleetReady) || aircraftLastKnown}
              lastKnown={aircraftLastKnown} detail={aircraftLastKnown ? null : !operationFresh ? 'No live telemetry'
                : !readiness.fleetReady ? `${unreadyFleet.slice(0, 3).map(d => `${d.name}: ${!d.telemetry_fresh ? 'No live telemetry' : d.armed === true ? 'Armed' : 'Armed state unavailable'}`).join(' · ')}${unreadyFleet.length > 3 ? ` · +${unreadyFleet.length - 3} more; see aircraft list` : ''}`
                  : 'Aircraft connected and disarmed'} />
            <ReadinessRow label="Home / origin" ready={readiness.originReady} detail={readiness.originReady ? 'Shared launch reference set.' : 'Set the shared origin before global auto-correction.'} action={!readiness.originReady ? <Link to="/mission-config?station=1">Set origin</Link> : null} />
            <ReadinessRow label="Launch geometry" ready={readiness.geometryReady} caution={readiness.geometryState === 'review' || mode !== 'global-auto'} detail={mode !== 'global-auto' ? 'Manual placement mode.' : readiness.geometrySummary.worst_deviation != null ? `Worst ${Number(readiness.geometrySummary.worst_deviation).toFixed(1)} m · ${readiness.geometrySummary.warnings || 0} warning(s)` : 'Live positions are being checked.'} action={<a href="#launch-geometry" onClick={e => revealEvidence(e, 'launch-geometry')}>Review layout</a>} />
            <ReadinessRow label="Trajectory analysis" ready={readiness.analysisReady} caution={readiness.analysisStatus === 'WARNING'} status={readiness.analysisStatus === 'FAIL' ? 'Blocked' : readiness.analysisStatus === 'WARNING' ? 'Review' : null} detail={readiness.analysisStatus === 'UNKNOWN' ? 'Analysis not available.' : workspace?.validation?.findings?.[0]?.title || workspace?.validation?.issues?.[0]} action={<a href="#trajectory-analysis" onClick={e => revealEvidence(e, 'trajectory-analysis')}>View findings</a>} />
          </OperatorCard>
        </div>
        <details id="launch-geometry" className="drone-show-workspace__evidence-panel" open={layoutOpen} onToggle={event => setLayoutOpen(event.currentTarget.open)}>
          <summary>Launch geometry · expected vs live</summary>
          <div className="drone-show-workspace__layout-controls" role="group" aria-label="Launch layout view">
            {['plot', 'map'].map(view => <button type="button" key={view} aria-pressed={layoutView === view}
              onClick={() => setLayoutView(view)}>{view === 'plot' ? 'Plot' : 'Map'}</button>)}
            <Link to="/mission-config?station=1">Edit assignments ↗</Link>
          </div>
          <div className="drone-show-workspace__evidence-content">
            {layoutOpen && (layoutOriginReady ? layoutView === 'plot'
              ? <DeviationView drones={fleet} deviationData={geometryState.data} trajectoryPositionsByPosId={trajectoryPositionsByPosId} origin={originState.data}
                onDroneClick={hwId => navigate(`/mission-config?drone=${encodeURIComponent(hwId)}&edit=1`)} />
              : <DronePositionMap drones={fleet} deviationData={geometryState.data} trajectoryPositionsByPosId={trajectoryPositionsByPosId}
                originLat={originState.data.lat} originLon={originState.data.lon}
                onDroneClick={hwId => navigate(`/mission-config?drone=${encodeURIComponent(hwId)}&edit=1`)} />
              : <p><Link to="/mission-config?station=1">Set origin</Link> to review launch positions.</p>)}
          </div>
        </details>
        <details id="trajectory-analysis" className="drone-show-workspace__metrics-panel">
          <summary>Mission evidence</summary>
          <div className="drone-show-workspace__metric-details">
            <span>Max distance <b>{metrics.basic_metrics?.max_distance_from_launch_m != null ? `${metrics.basic_metrics.max_distance_from_launch_m} m` : '—'}</b></span>
            <span>Minimum separation <b>{metrics.safety_metrics?.min_inter_drone_distance_m != null ? `${metrics.safety_metrics.min_inter_drone_distance_m} m` : '—'}</b></span>
            <span>Safety <b>{metrics.safety_metrics?.safety_status || '—'}</b></span>
            <span>Trajectory <b>{readiness.analysisStatus}</b></span>
          </div>
          <ShowAnalysisDetails validation={workspace?.validation} metrics={metrics} />
        </details>
        {workspace?.plots?.filenames?.includes('combined_drone_paths.jpg') && <figure className="drone-show-workspace__preview-wrap"><figcaption>Trajectory preview</figcaption><ShowPlotImage expandable className="drone-show-workspace__preview" filename="combined_drone_paths.jpg" plots={workspace.plots} alt="Loaded show trajectory preview" /></figure>}
        <OperatorCard className="drone-show-workspace__fleet-status"><h2>Aircraft · {fleet.filter(d => d.telemetry_fresh).length}/{fleet.length} live</h2>
          <div className="drone-show-workspace__selection"><strong>{targetIds.length} selected · {targetIds.filter(id => !visibleFleet.some(d => String(d.hw_id) === id)).length} hidden</strong>
            <button className="operator-button" type="button" onClick={() => setTargetIds(fleet.map(d => String(d.hw_id)))}>Select all</button>
            <button className="operator-button" type="button" onClick={() => setTargetIds([])}>Clear</button>
          </div>
          <label className="drone-show-workspace__field">Find aircraft<input type="search" value={aircraftFilter} onChange={e => setAircraftFilter(e.target.value)} placeholder="Callsign, hardware or position" /></label>
          <div className="drone-show-workspace__table-wrap"><table className="drone-show-workspace__table"><thead><tr><th>Aircraft</th><th>Mode</th><th>Flight state</th><th>Battery</th><th>Link</th></tr></thead><tbody>
            {visibleFleet.map((d) => {
              const shown = display.aircraft.get(String(d.hw_id));
              const aircraft = shown?.value;
              return <tr key={d.hw_id}><th data-label="Aircraft"><label><input type="checkbox" aria-label={`Select ${d.name} H${d.hw_id}`}
              checked={targetIds.includes(String(d.hw_id))} onChange={() => setTargetIds(previous => previous.includes(String(d.hw_id))
                ? previous.filter(id => id !== String(d.hw_id)) : [...previous, String(d.hw_id)])} />{d.name}</label></th>
              <td data-label="Mode">{aircraft?.state || 'Unknown'}</td>
              <td data-label="Flight state">{aircraft?.armed === true ? 'Armed' : aircraft?.armed === false ? 'Disarmed' : 'Unknown'}</td>
              <td data-label="Battery">{aircraft?.battery_percent == null ? '—' : `${Math.round(aircraft.battery_percent)}%`}</td>
              <td data-label="Link">{aircraft ? shown.retained ? 'Last known' : 'Live' : 'Unavailable'}</td></tr>;
            })}
          </tbody></table></div>
        </OperatorCard>
      </div> : <div className="drone-show-workspace__setup">
        <ShowDesignSetup station={workspace} revision={revision} onRefresh={() => setRevision(value => value + 1)} />
      </div>}
    </section>
    <ConfirmDialog appearance="console" open={Boolean(review)} title={ACTIONS[review?.action] || 'Review command'}
      confirmLabel={ACTIONS[review?.action] || 'Confirm'} busyLabel={dispatch.checkingAction ? 'Checking receipt…' : undefined} busy={busy} onCancel={() => setReview(null)} onConfirm={execute}
      confirmDisabled={!review || review.scopeKey !== scopeKey || Boolean(dispatch.pending[review?.action]) || !dispatch.enabled || (review.action === 'launch' && !canLaunch)}
      message={review ? <div className="swarm-confirm-summary"><p>{review.ids.map((id) => fleet.find((d) => d.hw_id === id)?.name || `HW ${id}`).join(' · ')}</p>
        {review.action === 'launch' ? <><Px4MissionIndicators ids={review.ids} rows={px4.rows} now={px4.now} refresh={px4.refresh} /><p>{selectedMode.label} · {formatShowStart(review.command.trigger_time)}</p>
          <p>{getMissionExecutionPolicy(1, { isImmediate: review.command.trigger_time === 0 })}</p></>
          : <p>{review.action === 'hold' ? 'Ends the show and holds current positions. This is not a resumable pause.'
            : review.action === 'rtl' ? 'Returns all selected aircraft immediately using PX4 home and return height. Paths may overlap.'
              : review.action === 'land' ? 'Ends the show and lands at current positions.' : 'Cancels the show. Cancellation alone is not a verified Hold or landing.'}</p>}</div> : ''} />
  </PageShell>;
}
