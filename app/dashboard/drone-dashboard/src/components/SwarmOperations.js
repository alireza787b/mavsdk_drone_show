import Popover from '@mui/material/Popover';
import SwarmOtherActions from './SwarmOtherActions';
import { ActionButton } from './ui/ActionButton';
import { AircraftMenuProvider } from './AircraftMenu';
import { inspectedBranch, spacingObservations } from '../utilities/swarmSpacing';
import useBriefLossGrace from '../hooks/useBriefLossGrace';
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { FaArrowUp, FaPlay, FaRedoAlt, FaPause, FaLayerGroup, FaLink, FaChevronRight, FaRulerCombined, FaArrowsAlt, FaArrowDown, FaHome } from 'react-icons/fa';
import { fetchGcsResource } from '../services/gcsApiService';
import { isPreviewTransportLoss } from '../utilities/swarmPreview';
import { isAmbiguousSubmissionTransportFailure } from '../services/droneApiService';
import { getBackendURL } from '../config/apiConfig';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { useAuth } from '../contexts/AuthContext';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';
import { holdNodeStatus, memberFlightState, memberLabel, movementSummary, primarySwarmAction } from '../utilities/swarmOperationModel';
import { ConfirmDialog, StatusBadge } from './ui/OperatorPrimitives';
import SequentialReturnControl from './SequentialReturnControl';
import SwarmReturnControl from './SwarmReturnControl';
import SwarmJog from './SwarmJog';
import { useTakeoffOperation } from '../hooks/useTakeoffOperation';
import LiveFormation from './LiveFormation';
import SwarmFlightRows from './SwarmFlightRows';
import { LeaderLinkDetails, readLeaderLink } from './SwarmLinkObservation';
import useObservationClock from '../hooks/useObservationClock';
import SwarmFormationSource from './SwarmFormationSource';
import TakeoffDialog, { GROUND_OBSERVATION_MAX_AGE_MS } from './TakeoffDialog';
import { Px4ArmingDisclosure, usePx4Fleet } from './ui/Px4ArmingStatus';
import { px4ArmingVerdict } from '../utilities/px4Arming';
import CommandAircraftControl from '../features/fleet-overview/CommandAircraftControl';
import CommandAircraftPicker from '../features/fleet-overview/CommandAircraftPicker';
import useSwarmCommandScope, { swarmCommandScopeContext, swarmStationKey } from '../features/fleet-overview/useSwarmCommandScope';
import { swarmReferenceIds, swarmNamesSummary } from '../utilities/swarmCommandScope';
import { getFlightModeName } from '../constants/px4FlightModes';
import { swarmNodeStatus } from '../utilities/swarmDiagramModel';
import { formationReferenceLabel } from '../utilities/swarmDesignPresentation';
import { px4LandedState } from '../utilities/px4LandedState';
import '../styles/SwarmOperations.css';

const REVIEW_TIMEOUT_MS = 5000;
const PREVIEW = '/api/v1/swarm/runtime/preview';
const EMPTY_CLUSTERS = [];
const EMPTY_MEMBERS = [];
const LABELS = { takeoff: 'Takeoff', start: 'Start Swarm', hold: 'Hold selection', land: 'Land here', rtl: 'Immediate RTL' };
const TYPES = { takeoff: 10, start: 2, hold: 102, land: 101, rtl: 104 };
const RUNTIME_LABELS = { starting: 'Starting', active: 'Following', acquiring: 'Joining formation', settling: 'Settling',
  holding: 'Holding', partial: 'Partial', tracking_degraded: 'Link delayed', degraded: 'Degraded',
  pilot_takeover: 'Pilot takeover', stopped: 'Stopped', unconfirmed: 'Unconfirmed' };
const JOINING_PHASES = new Set(['ready', 'acquiring', 'settling', 'recovering']);
const FOLLOWING_PHASES = new Set(['active', 'tracking']);
const AIRBORNE_PHASES = new Set([...FOLLOWING_PHASES, 'acquiring', 'settling', 'tracking_degraded', 'holding', 'recovering']);
const RETURN_NODE_LABELS = {
  following: 'Following', holding: 'Holding', returning: 'Returning', approaching: 'Approaching', landing: 'Landing',
  land_requested: 'Land requested', grounded: 'Grounded · armed',
  takeover: 'Control changed', unconfirmed: 'Return unconfirmed',
  rtl_requested: 'PX4 Return requested', rtl_confirmed: 'In PX4 Return',
  rtl_unconfirmed: 'PX4 Return unconfirmed', rtl_rejected: 'PX4 Return rejected',
};
const RETURN_ATTENTION = new Set(['takeover', 'unconfirmed', 'rtl_unconfirmed', 'rtl_rejected']);
const REJOIN_SCOPE_CHANGED = 'Rejoin targets changed. Review again.';

// A terminal receipt can miss Hold by one heartbeat. A later observation
// may offer a new, reviewed Start. Never turn reconnection into a command.
function stoppedFollower(member, cluster, preview) {
  const node = preview?.runtime_nodes?.[member?.hw_id];
  if (!member?.available || member.smart_swarm_active !== false || !node?.command_id
      || member.last_control_command_id !== node.command_id || String(member.follow) === '0'
      || memberFlightState(member) !== 'Airborne') return false;
  const report = node.report;
  if (!report) return true;
  const upstream = cluster.members.find(m => m.hw_id === String(member.follow));
  const source = preview.runtime_nodes[member.follow];
  return report.phase === 'failed' && report.role === 'follower' && report.revision === preview.revision
    && String(report.follow) === String(member.follow) && Number(member.flight_mode) === 0x03040000
    && Number.isFinite(member.landed_state_age_ms) && member.landed_state_age_ms >= 0
    && member.landed_state_age_ms < GROUND_OBSERVATION_MAX_AGE_MS
    && upstream?.available && upstream.smart_swarm_active === true && memberFlightState(upstream) === 'Airborne'
    && !source?.stale && FOLLOWING_PHASES.has(source?.report?.phase);
}

function rejoinScopeCurrent(reviewed, data) {
  return !reviewed.rejoin || Object.entries(reviewed.rejoin).every(([id, commandId]) => {
    const node = data.runtime_nodes?.[id];
    const cluster = data.clusters.find(c => c.cluster_id === reviewed.clusterId);
    const member = cluster?.members.find(m => m.hw_id === id);
    const stopped = stoppedFollower(member, cluster, data);
    return (node?.review_required || node?.retry_available || stopped) && node?.command_id === commandId;
  });
}

function RejoinStatus({ followers, rows, members }) {
  const [anchor, setAnchor] = useState(null);
  const attention = followers.filter(member => !rows[member.hw_id]?.tracking);
  return <>
    <button type="button" className="operator-button operator-button--ghost" aria-label="Rejoin status"
      aria-haspopup="dialog" aria-expanded={Boolean(anchor)} data-rejoin-attention={attention.length > 0}
      onClick={event => setAnchor(event.currentTarget)}>
      <FaRedoAlt aria-hidden="true" /> Rejoin
    </button>
    {anchor && <Popover disableScrollLock open anchorEl={anchor} onClose={() => setAnchor(null)}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}>
      <section role="dialog" aria-label="Rejoin status" className="swarm-rejoin-status">
        <strong>{attention.length ? 'Rejoin unavailable' : 'All selected followers are following'}</strong>
        {attention.map(member => <div key={member.hw_id}>
          {memberLabel(member, members)} · {rows[member.hw_id]?.label}
        </div>)}
        {attention.length > 0 && <p>Check PX4 mode and Activity. A failed session needs fresh Hold and an active leader.</p>}
        <button type="button" className="operator-button operator-button--ghost" onClick={() => setAnchor(null)}>Close</button>
      </section>
    </Popover>}
  </>;
}

export default function SwarmOperations({ aircraftIntent, onAircraftIntentConsumed, onDesignAction }) {
  const [spacingVisible, setSpacingVisible] = useState(false);
  const consumed = useRef(null);
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState('');
  const [previewError, setPreviewError] = useState(false);
  const [selection, setSelection] = useState({ key: null, id: null });
  const [confirmation, setConfirmation] = useState(null);
  const [returnReviewOpen, setReturnReviewOpen] = useState(false);
  const [returnObservation, setReturnObservation] = useState(null);
  const height = preview?.runtime_mode === 'SITL' ? 7 : 10;
  const [busyLabel, setBusyLabel] = useState('');
  const [holdBusyLabel, setHoldBusyLabel] = useState('');
  const busy = Boolean(busyLabel);
  const [holdReceipt, setHoldReceipt] = useState(null);
  const [secondaryToolbar, setSecondaryToolbar] = useState(null);
  const [choosingRecipients, setChoosingRecipients] = useState(false);
  const [inspectedId, setInspectedId] = useState(null);
  const [jog, setJog] = useState(null);
  const [returnPending, setReturnPending] = useState(false);
  const previewSequence = useRef(0);
  const latestPreview = useRef(null);
  useLayoutEffect(() => { latestPreview.current = preview; }, [preview]);
  const [previewDelayed, setPreviewDelayed] = useState(false);
  const [pendingStart, setPendingStart] = useState(null);
  const [acceptedStart, setAcceptedStart] = useState(null);
  const submitting = useRef(false);
  const startSubmitting = useRef(false);
  const busyOwner = useRef(null);
  const holdSubmitting = useRef(false);
  const pendingHold = useRef(null);
  const retainedFlightContext = useRef(null);
  const intentEpoch = useRef(0);
  const scope = useRef(null);
  const { commandLifecycleCallbacks, commandMonitors = [] } = useCommandActivity();
  const auth = useAuth();

  useEffect(() => {
    let live = true;
    let timer;
    const controller = new AbortController();
    const poll = async () => {
      const requestedAtMs = Date.now();
      const seq = ++previewSequence.current;
      try {
        const response = await fetchGcsResource(PREVIEW, { signal: controller.signal, timeout: REVIEW_TIMEOUT_MS });
        if (live && seq === previewSequence.current) { setPreview({ ...response.data, receivedAtMs: Date.now(), requestedAtMs }); setPreviewError(false); setPreviewDelayed(false);
          setConfirmation(current => current?.useLastPreview ? { ...current, useLastPreview: false } : current); }
      } catch (error) {
        if (live && seq === previewSequence.current) {
          setPreviewError(true);
          setPreviewDelayed(isPreviewTransportLoss(error));
          if (!isPreviewTransportLoss(error) && error.response) latestPreview.current = null;
        }
      }
      finally { if (live) timer = setTimeout(poll, 2000); }
    };
    poll();
    return () => { live = false; controller.abort(); clearTimeout(timer); };
  }, []);

  const storageKey = swarmStationKey(getBackendURL(), preview?.runtime_mode);
  const operatorId = auth.user?.username || auth.user?.id || 'trusted-session';
  const returnStorageKey = storageKey && !auth.loading ? JSON.stringify([storageKey, operatorId, 'swarm-return']) : null;
  const pendingKey = returnStorageKey && selection.key === storageKey && selection.id
    ? JSON.stringify([storageKey, operatorId, selection.id, 'pending-start']) : null;
  useLayoutEffect(() => {
    if (!pendingKey) return;
    scope.current = pendingKey;
    setConfirmation(null);
    setError('');
    setPendingStart(null);
    setAcceptedStart(null);
    setHoldReceipt(null);
    try {
      const pending = JSON.parse(sessionStorage.getItem(pendingKey));
      if (pending?.reviewed?.action === 'start'
          && pending.reviewed.key === pending.command?.smart_swarm_start?.idempotency_key) setPendingStart(pending);
    } catch (_) { /* live command history remains available if browser storage is disabled */ }
    return () => {
      scope.current = null;
      intentEpoch.current += 1;
    };
  }, [pendingKey]);
  const rememberPending = (pending, key = pendingKey) => {
    if (scope.current === key) setPendingStart(pending);
    try {
      if (pending) sessionStorage.setItem(key, JSON.stringify(pending));
      else sessionStorage.removeItem(key);
    } catch (_) { /* storage is optional */ }
  };

  const acceptStart = (reviewed, key) => {
    if (scope.current === key) setAcceptedStart({ targets: reviewed.targets, at: Date.now() });
    rememberPending(null, key);
  };

  useEffect(() => {
    if (!pendingStart || pendingStart.needsReview) return undefined;
    const controller = new AbortController();
    const key = pendingStart.reviewed.key;
    let timer;
    let delay = 1500;
    async function reconcile() {
      if (!startSubmitting.current) {
        try {
          const { data } = await fetchGcsResource('/api/v1/commands/lookup', {
            params: { idempotency_key: key }, signal: controller.signal, timeout: REVIEW_TIMEOUT_MS,
          });
          if (controller.signal.aborted || pendingKey !== scope.current || startSubmitting.current) return;
          trackCommandReceipt(pendingStart.command, data, commandLifecycleCallbacks);
          acceptStart(pendingStart.reviewed, pendingKey);
          setConfirmation(current => current?.key === key ? null : current);
          setError('');
          return;
        } catch (_) { /* A missing receipt never authorizes another dispatch. */ }
      }
      delay = Math.min(8000, delay * 2);
      if (!controller.signal.aborted) timer = setTimeout(reconcile, delay);
    }
    timer = setTimeout(reconcile, delay);
    return () => { controller.abort(); clearTimeout(timer); };
    // Observe the stored command until its identity or receipt changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingStart, pendingKey]);
  const clusters = preview?.clusters || EMPTY_CLUSTERS;
  useEffect(() => {
    if (!storageKey || selection.key === storageKey) return;
    let saved = null;
    try { saved = sessionStorage.getItem(storageKey); } catch (_) { /* storage is optional */ }
    const requested = aircraftIntent?.id && clusters.find(c =>
      c.members.some(m => String(m.hw_id) === String(aircraftIntent.id)));
    setSelection({ key: storageKey, id: requested?.cluster_id || saved || clusters[0]?.cluster_id || null });
  }, [storageKey, selection.key, clusters, aircraftIntent]);
  const chooseCluster = (id) => {
    setInspectedId(null);
    setJog(null);
    setSelection({ key: storageKey, id });
    setConfirmation(null);
    setChoosingRecipients(false);
    try { sessionStorage.setItem(storageKey, id); } catch (_) { /* storage is optional */ }
  };
  // A disappeared explicit cluster is intentionally NOT replaced by another.
  const resolvingCluster = (!preview && !previewError) || (clusters.length > 0 && selection.key !== storageKey);
  const cluster = selection.key === storageKey
    ? clusters.find((item) => item.cluster_id === selection.id) : null;
  // Keep the saved relationship/selection visible across a failed preview,
  // without presenting cached flight or readiness fields as current evidence.
  const members = useMemo(() => previewError
    ? (cluster?.members || EMPTY_MEMBERS).map((member) => ({ ...member, available: false }))
    : cluster?.members || EMPTY_MEMBERS, [cluster, previewError]);
  const ids = members.map((m) => m.hw_id);
  const returnJob = returnObservation?.storageKey === returnStorageKey ? returnObservation.job : null;
  const returnInCluster = returnJob && returnJob.cluster_id === cluster?.cluster_id && returnJob.revision === preview?.revision;
  const activeReturn = returnInCluster && !returnObservation.stale
    && returnJob.target_drone_ids.length > 0 && returnJob.target_drone_ids.every(id => ids.includes(id))
    ? returnJob : null;
  const selectionScope = useSwarmCommandScope(cluster && storageKey && !auth.loading
    ? swarmCommandScopeContext(storageKey, cluster.cluster_id, operatorId) : null, ids);
  const pickerAircraft = members.map(member => ({ id: member.hw_id, label: memberLabel(member, members),
    raw: member, identity: { posId: member.pos_id }, availability: { available: member.available, label: member.available ? 'Available' : 'Telemetry delayed' } }));
  const states = useMemo(() => Object.fromEntries(members.map((m) => [m.hw_id, memberFlightState(m)])), [members]);
  const inspected = members.find((m) => m.hw_id === inspectedId);
  const px4 = usePx4Fleet(Boolean(inspectedId));
  const inspectedVerdict = px4ArmingVerdict(px4.rows[inspectedId], px4.now);
  const airborne = members.filter((m) => ['Airborne', 'Taking off', 'Returning', 'Landing'].includes(states[m.hw_id])).length;
  const evidenceNow = (preview?.observed_at_ms || Date.now()) + Math.max(0, Date.now() - (preview?.receivedAtMs || Date.now()));
  const now = useObservationClock();
  const groundObservations = members.map(member => {
    const state = px4LandedState(member?.landed_state);
    const age = member?.landed_state_age_ms;
    const available = member?.available && !previewError;
    const observed = available && Number.isFinite(age) && age >= 0
      && age + Math.max(0, now - preview.receivedAtMs) < GROUND_OBSERVATION_MAX_AGE_MS;
    const onGround = available && (member.armed === false || (observed && state === 'ON_GROUND'));
    const inAir = observed && member.armed === true && ['IN_AIR', 'LANDING', 'TAKING_OFF'].includes(state);
    return { key: member.hw_id, confirmed: observed && state === 'ON_GROUND' && member.armed === false,
      value: onGround ? 'grounded' : inAir ? 'airborne' : 'unknown' };
  });
  const flightContextKey = JSON.stringify([returnStorageKey, cluster?.cluster_id, preview?.revision]);
  const takeoff = useTakeoffOperation({
    contextKey: cluster && selectionScope.initialized ? flightContextKey : null, roster: ids,
    commandMonitors, members, receivedAtMs: preview?.receivedAtMs,
    onAccepted: payload => {
      if (!payload.uiMeta?.remainingOnly) selectionScope.choose(payload.target_drone_ids);
    },
  });
  // While the launch receipt is unresolved, recovery reviews use the exact launch roster.
  const launchIds = takeoff.progress && !takeoff.failure && takeoff.payload?.target_drone_ids;
  const commandScope = launchIds ? {
    ...selectionScope, ids: launchIds, missing: launchIds.filter(id => !ids.includes(id)),
  } : selectionScope;
  const canCommand = commandScope.initialized && commandScope.ids.length > 0 && !commandScope.missing.length;
  const monitor = commandMonitors.find((m) => m.missionType === 2
    && m.targetDrones?.some(id => commandScope.ids.includes(id)) && m.targetDrones.every(id => ids.includes(id)));
  const runtime = monitor?.swarmRuntime;
  const liveRuntime = !previewError && runtime && !monitor?.isTerminal && !monitor?.trackingIssue
    && Date.now() - monitor.updatedAtMs < 15000;
  let runtimeLabel = liveRuntime ? (commandScope.ids.some(id => !monitor.targetDrones.includes(id))
    ? `Partial · ${commandScope.ids.filter(id => runtime.active_hw_ids?.includes(id)).length}/${commandScope.ids.length} engaged`
    : RUNTIME_LABELS[runtime.state]) : null;
  // Keep the command layout stable across missing observations without promoting them to current flight evidence.
  const previousFlightContext = retainedFlightContext.current?.key === flightContextKey ? retainedFlightContext.current.rows : null;
  // The confirmation preview predates submission. A subsequent read owns the next state.
  const awaitingPreview = !previewError && acceptedStart && preview?.requestedAtMs <= acceptedStart.at;
  const starting = id => {
    if (awaitingPreview && acceptedStart.targets.includes(id)) return true;
    const node = preview?.runtime_nodes?.[id];
    return Boolean(node && !node.retry_available && !node.review_required && (node.starting ||
      (node.command_id === monitor?.commandId && liveRuntime && runtime.state === 'starting' && !node.report)));
  };
  const inactiveIds = new Set(members.filter(m => m.available && m.smart_swarm_active === false && !starting(m.hw_id)).map(m => m.hw_id));
  const flightContext = Object.fromEntries(groundObservations.map(({ key, value }) => {
    const evidence = preview?.runtime_nodes?.[key];
    const previous = previousFlightContext?.[key];
    const commandId = evidence ? evidence.command_id : previous?.commandId;
    const retained = previous?.commandId === commandId ? previous : null;
    const phase = !previewError && !evidence?.stale ? evidence?.report?.phase : null;
    const state = value !== 'unknown' ? value : retained?.state === 'grounded' ? 'grounded'
      : evidence?.review_required || AIRBORNE_PHASES.has(phase) ? 'airborne' : retained?.state || 'unknown';
    const inactive = inactiveIds.has(key);
    const following = !inactive && state === 'airborne' && !evidence?.review_required
      && (phase ? FOLLOWING_PHASES.has(phase) : Boolean(retained?.following));
    return [key, { commandId, state, following }];
  }));
  useEffect(() => { retainedFlightContext.current = { key: flightContextKey, rows: flightContext }; });
  const selectedFlightStates = commandScope.ids.map(id => flightContext[id]?.state);
  const airborneContext = canCommand && selectedFlightStates.includes('airborne') && !selectedFlightStates.includes('grounded');
  const returnOwnsTargets = returnInCluster && commandScope.ids.some(id => returnJob.target_drone_ids.includes(id));
  const linkNow = Number.isFinite(preview?.observed_at_ms)
    ? preview.observed_at_ms + Math.max(0, now - preview.requestedAtMs) : null;
  const links = Object.fromEntries(members.map(member => [member.hw_id, readLeaderLink(
    member, preview?.runtime_nodes?.[member.hw_id]?.command_id, linkNow,
  )]));
  const nodeStatuses = Object.fromEntries(members.map((member) => {
    const flight = states[member.hw_id];
    const returning = activeReturn?.target_drone_ids.includes(member.hw_id);
    if (['Returning', 'Landing', 'Grounded', 'Disarmed'].includes(flight) || (returning && flight === 'Taking off')) {
      return [member.hw_id, { tone: 'neutral', symbol: '—', label: flight }];
    }
    const returnState = returning && activeReturn.aircraft_states?.[member.hw_id];
    if (member.available && !['Unknown', 'Armed'].includes(flight) && RETURN_NODE_LABELS[returnState]) {
      const attention = RETURN_ATTENTION.has(returnState);
      return [member.hw_id, { tone: attention ? 'warning' : 'neutral', symbol: attention ? '?' : '—',
        label: RETURN_NODE_LABELS[returnState], returnOwned: true }];
    }
    const evidence = preview?.runtime_nodes?.[member.hw_id];
    if (member.available && starting(member.hw_id)) {
      return [member.hw_id, { tone: 'info', label: 'Joining', symbol: '…' }];
    }
    if (evidence?.retry_available) return [member.hw_id, { tone: 'warning', symbol: '↻', label: 'Retry available' }];
    if (evidence?.report?.phase === 'failed' && !evidence.review_required && flight === 'Airborne'
        && String(member.follow) !== '0' && member.last_control_command_id === evidence.command_id) {
      return [member.hw_id, { tone: 'warning', symbol: '?', label: 'Check mode', checkMode: true }];
    }
    // A previous flight's session remains in Activity after a fresh Takeoff.
    if (!previewError && flight === 'Airborne' && inactiveIds.has(member.hw_id)
        && evidence?.command_id && member.last_control_command_id === evidence.command_id
        && !evidence.report && !evidence.review_required) {
      return [member.hw_id, { tone: 'neutral', symbol: '—', label: flight }];
    }
    return [member.hw_id, evidence ? swarmNodeStatus(member, evidence.report, {
      stale: previewError || evidence.stale, hasSession: evidence.has_session, now: evidenceNow,
      reviewRequired: evidence.review_required && flightContext[member.hw_id]?.state !== 'grounded',
    }) : swarmNodeStatus(member, runtime?.nodes?.[member.hw_id], { stale: !liveRuntime, hasSession: Boolean(monitor && !monitor.isTerminal) })];
  }));
  const selectedNodes = commandScope.ids.map(id => nodeStatuses[id]).filter(Boolean);
  if (commandScope.ids.some(id => preview?.runtime_nodes?.[id]?.has_session)) {
    const engaged = selectedNodes.filter(node => node.tracking).length;
    runtimeLabel = !airborne || !selectedNodes.length ? null : engaged === commandScope.ids.length ? 'In formation'
      : selectedNodes.some(node => node.label === 'Joining') ? null : `${engaged}/${commandScope.ids.length} engaged`;
  }
  const runtimeAttention = selectedNodes.some(node => ['warning', 'danger'].includes(node.tone));
  const newerMission = holdReceipt && commandMonitors.some((m) => m.commandId !== holdReceipt.commandId
    && m.missionType !== 102 && !holdReceipt.knownCommandIds.includes(m.commandId)
    && m.updatedAtMs > holdReceipt.sentAtMs
    && m.targetDrones?.some((id) => ids.includes(id)));
  const heldScope = Boolean(!activeReturn && holdReceipt && holdReceipt.clusterId === cluster?.cluster_id && !newerMission
    && !members.some((m) => ['Returning', 'Landing', 'Taking off'].includes(states[m.hw_id])));
  const holdMonitor = heldScope
    ? commandMonitors.find((m) => m.commandId === holdReceipt.commandId) : null;
  const holdStatuses = Object.fromEntries(members.map((member) => [member.hw_id,
    holdNodeStatus({ ...member, available: member.available && !previewError }, holdMonitor?.executionDetails?.[member.hw_id])]));
  const holdConfirmed = Object.values(holdStatuses).filter((node) => node.label !== 'Hold unconfirmed').length;
  const leader = members.find(member => String(member.follow) === '0');
  const leaderRunning = leader && flightContext[leader.hw_id]?.following && !heldScope;
  const released = members.filter(m => leaderRunning && !previewError && inactiveIds.has(m.hw_id)
    && stoppedFollower(m, cluster, preview)).map(m => m.hw_id);
  const rejoinTargets = returnOwnsTargets || heldScope ? [] : commandScope.ids.filter(id => {
    if (starting(id)) return false;
    if (released.includes(id)) return true;
    if (!nodeStatuses[id]?.reviewRequired && !preview.runtime_nodes?.[id]?.retry_available) return false;
    const references = swarmReferenceIds(members, [id]);
    return references.length > 0 && references.every(reference =>
      flightContext[reference]?.state !== 'grounded' && (!preview.runtime_nodes?.[id]?.retry_available
        || flightContext[reference]?.following));
  });
  const joining = !rejoinTargets.length && !previewError && (
    commandScope.ids.some(id => {
      const node = preview?.runtime_nodes?.[id];
      // A shared session may be starting only for aircraft outside To.
      if (!node && liveRuntime && runtime.state === 'starting' && monitor.targetDrones.includes(id)) return true;
      return starting(id) || (node?.has_session && !node.stale && !node.review_required && JOINING_PHASES.has(node.report?.phase));
    })
  );
  const inactive = airborneContext && !joining && !rejoinTargets.length
    && commandScope.ids.every(id => states[id] === 'Airborne' && inactiveIds.has(id) && !nodeStatuses[id]?.tracking);
  const status = previewError ? 'Telemetry delayed' : previewDelayed ? 'Using last preview' : activeReturn ? 'Swarm Return'
    : heldScope ? `Hold · ${holdConfirmed}/${members.length} confirmed` : takeoff.progress ? 'Taking off' : inactive ? `${airborne} airborne · Swarm off` : runtimeLabel
      || (members.length ? `${airborne}/${members.length} airborne` : preview ? 'Select formation' : 'Loading…');
  const { value: displayStatus } = useBriefLossGrace({ status, warning: previewDelayed || previewError || ((activeReturn || runtimeLabel) && runtimeAttention) },
    !activeReturn && !heldScope && !selectedNodes.some(node => node.tone === 'danger' || node.reviewRequired || /Holding|Pilot control|Paused/.test(node.label))
      && (previewError || members.some(member => commandScope.ids.includes(member.hw_id) && member.available === false)),
    JSON.stringify([flightContextKey, commandScope.ids]));
  useEffect(() => {
    if (newerMission) pendingHold.current = null;
    if (holdReceipt && (newerMission || members.some((member) => ['Returning', 'Landing', 'Taking off'].includes(memberFlightState(member))))) {
      setHoldReceipt(null);
    }
  }, [holdReceipt, newerMission, members]);

  const review = (action, takeoffIds) => {
    const recovery = ['land', 'rtl', 'hold'].includes(action);
    if (!cluster || (busy && !recovery)) return;
    if (recovery) {
      intentEpoch.current += 1;
      busyOwner.current = null;
      setBusyLabel('');
    }
    if (action === 'start' && pendingStart) { setConfirmation(pendingStart.reviewed); return; }
    if (!canCommand) return;
    const rejoining = action === 'start' && rejoinTargets.length > 0;
    const targets = rejoining ? rejoinTargets : [...(action === 'takeoff' && takeoffIds ? takeoffIds : commandScope.ids)];
    const references = action === 'start' ? swarmReferenceIds(members, targets) : [];
    setError('');
    setConfirmation({ action, targets, references, remainingOnly: Boolean(takeoffIds), excluded: [], revision: preview.revision,
      ...(rejoining && {
        rejoin: Object.fromEntries(targets.map(id => [id, preview.runtime_nodes[id].command_id])),
        unchangedSelection: commandScope.ids.filter(id => !targets.includes(id) && !references.includes(id)),
      }),
      clusterId: cluster.cluster_id, key: `swarm-${Date.now()}-${Math.random().toString(16).slice(2)}` });
  };
  const verifyFormation = (reviewed, current) => {
    const currentCluster = current?.clusters?.find(c => c.cluster_id === reviewed.clusterId);
    if (!currentCluster || selection.id !== reviewed.clusterId || current.revision !== reviewed.revision
        || !reviewed.targets.every(id => currentCluster.members.some(member => member.hw_id === id))) {
      throw new Error('Formation changed. Review the targets again.');
    }
    if (!rejoinScopeCurrent(reviewed, current)) throw new Error(REJOIN_SCOPE_CHANGED);
  };
  const freshReview = async (reviewed) => {
    const optional = !reviewed.rejoin && ['start', 'takeoff'].includes(reviewed.action);
    if (optional && reviewed.useLastPreview) {
      verifyFormation(reviewed, latestPreview.current);
      return;
    }

    const requestedAt = Date.now();
    const seq = ++previewSequence.current;
    const requestedScope = scope.current;
    const epoch = intentEpoch.current;
    const read = () => fetchGcsResource(PREVIEW, { timeout: optional ? 1500 : REVIEW_TIMEOUT_MS });
    let current;
    try {
      ({ data: current } = await read());
    } catch (error) {
      if (requestedScope !== scope.current || epoch !== intentEpoch.current) throw error;
      if (!isPreviewTransportLoss(error)) {
        // A station refusal must not turn into a lost-read fallback on retry.
        if (optional && error.response) latestPreview.current = null;
        throw error;
      }
      if (optional) {
        // Only the extra browser snapshot was lost. Never infer a new owner or
        // change recipients from cached data, and never retry the command here.
        verifyFormation(reviewed, latestPreview.current);
        setPreviewDelayed(true);
        return;
      }
      // A rejoin needs a current predecessor. Retry the observation only.
      ({ data: current } = await read());
    }
    if (requestedScope !== scope.current || intentEpoch.current !== epoch) throw new Error('Operation context changed.');
    if (!Array.isArray(current?.clusters)) throw new Error('Invalid preview. Review the formation again.');
    if (seq === previewSequence.current) {
      const observed = { ...current, receivedAtMs: Date.now(), requestedAtMs: requestedAt };
      latestPreview.current = observed;
      setPreview(observed);
      setPreviewError(false);
      setPreviewDelayed(false);
    } else {
      verifyFormation(reviewed, latestPreview.current);
    }
    verifyFormation(reviewed, current);
  };
  const send = async () => {
    if (!confirmation || confirmation.action === 'takeoff') return;
    const submitLock = confirmation.action === 'start' ? startSubmitting : submitting;
    if (submitLock.current) return;
    const checkingPending = pendingStart && !pendingStart.needsReview;
    const reviewed = { ...confirmation };
    const startLabel = reviewed.rejoin ? 'Rejoin' : 'Start';
    if (reviewed.action !== 'start') takeoff.stopPreparation();
    const sendEpoch = intentEpoch.current;
    const sendScope = pendingKey;
    const operation = {};
    busyOwner.current = operation;
    submitLock.current = true;
    let posted = false;
    setBusyLabel(reviewed.action === 'start' && checkingPending ? 'Checking receipt…' : 'Sending…');
    try {
      if (reviewed.action === 'start' && checkingPending) {
        const { data } = await fetchGcsResource('/api/v1/commands/lookup', {
          params: { idempotency_key: reviewed.key },
        });
        if (scope.current !== sendScope) return;
        trackCommandReceipt(pendingStart.command, data, commandLifecycleCallbacks);
        acceptStart(pendingStart.reviewed, sendScope);
        if (busyOwner.current === operation) setConfirmation(null);
        return;
      }
      if (reviewed.action === 'start') await freshReview(reviewed);
      if (scope.current !== sendScope || intentEpoch.current !== sendEpoch) return;
      if (['land', 'rtl', 'hold'].includes(reviewed.action)) rememberPending(null, sendScope);
      let command = { mission_type: TYPES[reviewed.action], trigger_time: 0,
        target_drone_ids: reviewed.targets, idempotency_key: reviewed.key,
        uiMeta: { operatorLabel: reviewed.rejoin ? 'Rejoin' : LABELS[reviewed.action], targetLabel: `Cluster ${reviewed.clusterId}` } };
      if (reviewed.action === 'start') command.smart_swarm_start = {
        cluster_id: reviewed.clusterId, revision: reviewed.revision,
        target_hw_ids: reviewed.targets, idempotency_key: reviewed.key,
        accept_swarm_readiness_advisories: true,
      };
      if (reviewed.action === 'start') {
        command = pendingStart?.command || command;
        rememberPending({ reviewed, command }, sendScope);
      }
      posted = true;
      setHoldReceipt(null);
      await submitCommandWithLifecycleFeedback(command, {
        ...commandLifecycleCallbacks,
        onReceiptChecking: () => { if (busyOwner.current === operation) setBusyLabel('Checking receipt…'); },
      });
      if (reviewed.action === 'start' && intentEpoch.current === sendEpoch) acceptStart(reviewed, sendScope);
      if (scope.current !== sendScope) return;
      if (busyOwner.current === operation) setConfirmation(null);
    } catch (exc) {
      if (scope.current !== sendScope || intentEpoch.current !== sendEpoch) return;
      if (reviewed.action === 'start' && checkingPending) {
        if (exc?.response?.status === 404) {
          rememberPending({ ...pendingStart, needsReview: true }, sendScope);
          setError(`Command not found. Review before confirming ${startLabel} again.`);
        } else setError('Command status unavailable. Check again.');
        return;
      }
      const detail = exc?.response?.data?.detail;
      const uncertain = posted && reviewed.action === 'start' && isAmbiguousSubmissionTransportFailure(exc);
      if (reviewed.action === 'start' && !uncertain && (posted || !pendingStart)) rememberPending(null, sendScope);
      if (busyOwner.current !== operation) return;
      setError(!posted && isPreviewTransportLoss(exc) ? 'Preview delayed. No command sent. Try again.'
        : uncertain ? `${startLabel} status unconfirmed. Check the same command.`
        : typeof detail === 'string' ? detail : detail?.message || exc.message || 'Command not confirmed. Check aircraft status.');
    } finally {
      submitLock.current = false;
      if (busyOwner.current === operation) { busyOwner.current = null; setBusyLabel(''); }
    }
  };
  const beginReturn = () => {
    intentEpoch.current += 1;
    busyOwner.current = null;
    setBusyLabel('');
    setConfirmation(null);
    rememberPending(null, pendingKey);
    setHoldReceipt(null);
    takeoff.stopPreparation();
    return intentEpoch.current;
  };

  const holdSwarm = async () => {
    if (!cluster || !ids.length || holdSubmitting.current) return;
    const sendScope = pendingKey;
    const targets = [...ids];
    const owners = members.map(m => m.last_control_command_id || null);
    const fingerprint = JSON.stringify([sendScope, targets, owners]);
    if (pendingHold.current?.fingerprint !== fingerprint) pendingHold.current = {
      fingerprint,
      command: { mission_type: TYPES.hold, trigger_time: 0, target_drone_ids: targets,
        idempotency_key: `hold-${Date.now()}-${Math.random().toString(36).slice(2)}`,
        uiMeta: { operatorLabel: 'Hold Swarm', targetLabel: `Cluster ${cluster.cluster_id}` } },
    };
    takeoff.stopPreparation();
    setJog(null);
    // A recovery has its own lane: a late readiness reply must not post Start
    // after Hold, and an unresolved routine POST must not trap this control.
    intentEpoch.current += 1;
    busyOwner.current = null;
    setBusyLabel('');
    setConfirmation(null);
    rememberPending(null, sendScope);
    holdSubmitting.current = true;
    setHoldBusyLabel('Sending Hold…');
    setError('');
    const sentAtMs = Date.now();
    const knownCommandIds = commandMonitors.map((m) => m.commandId);
    setHoldReceipt({ clusterId: cluster.cluster_id, commandId: null, sentAtMs, knownCommandIds });
    try {
      const receipt = await submitCommandWithLifecycleFeedback(pendingHold.current.command, {
        ...commandLifecycleCallbacks,
        onReceiptChecking: () => setHoldBusyLabel('Checking receipt…'),
      });
      if (scope.current === sendScope) {
        setHoldReceipt({ clusterId: cluster.cluster_id, commandId: receipt.command_id, sentAtMs, knownCommandIds });
        pendingHold.current = null;
      }
    } catch (exc) {
      if (scope.current !== sendScope) return;
      const detail = exc?.response?.data?.detail;
      setError(typeof detail === 'string' ? detail : detail?.message || 'Hold unconfirmed. Check aircraft status and retry.');
    } finally {
      holdSubmitting.current = false;
      setHoldBusyLabel('');
    }
  };
  const contextKey = `${selection.id}:${preview?.revision}`;
  const checkReceipt = Boolean(pendingStart && !pendingStart.needsReview);
  const confirmationLabel = confirmation?.rejoin ? 'Rejoin' : LABELS[confirmation?.action] || 'Confirm';
  const toolbarRejoining = pendingStart ? Boolean(pendingStart.reviewed.rejoin) : rejoinTargets.length > 0;
  const toolbarOperation = toolbarRejoining ? 'Rejoin' : 'Start';
  const toolbarLabel = pendingStart
    ? (pendingStart.needsReview ? `Review ${toolbarOperation}` : `Check ${toolbarOperation} command`)
    : toolbarRejoining ? 'Rejoin' : 'Start Swarm';
  const StartActionIcon = toolbarRejoining ? FaRedoAlt : FaPlay;
  const waitingForFollowers = activeReturn?.state === 'rejoining';
  const holdButton = <ActionButton phase={holdBusyLabel ? 'pending' : 'idle'} pendingLabel={holdBusyLabel} type="button" className="operator-button operator-button--ghost"
    disabled={Boolean(holdBusyLabel) || !cluster} title="Hold the entire displayed cluster, regardless of To"
    onClick={holdSwarm}><FaPause aria-hidden="true" /> Hold all</ActionButton>;
  const selectedStates = commandScope.ids.map(id => states[id]);
  const progress = selectedStates.some(state => state === 'Landing') ? 'Landing'
    : selectedStates.some(state => state === 'Returning') ? 'Returning'
      : selectedStates.some(state => state === 'Taking off') ? 'Climbing'
        : joining ? 'Joining' : null;
  const canReturn = leaderRunning && commandScope.ids.includes(leader.hw_id) && commandScope.ids.length > 1;
  const returning = returnOwnsTargets || returnPending;
  const primary = primarySwarmAction({
    returning, takeoffProgress: takeoff.progress, pendingStart, progress, canCommand,
    rejoining: rejoinTargets.length > 0, canReturn, flightStates: selectedFlightStates,
    allFollowing: commandScope.ids.every(id => flightContext[id]?.following),
  });
  const groupLanding = primary === 'progress' && progress === 'Landing'
    && members.every(m => ['Landing', 'Grounded'].includes(states[m.hw_id]));
  const canJog = canCommand && selectedStates.includes('Airborne') && !returning && !takeoff.progress;
  const jogKey = JSON.stringify([flightContextKey, commandScope.ids]);
  const branch = inspectedBranch(members, inspectedId);
  const spacing = spacingVisible ? spacingObservations(members, linkNow, preview?.observed_at_ms) : null;
  const aircraftNames = useCallback((aircraftIds) => aircraftIds.map(id => memberLabel(members.find(m => m.hw_id === id) || { hw_id: id }, members)), [members]);
  const requestJog = useCallback(id => {
    if (!commandScope.ids.includes(id)) {
      setError(`${aircraftNames([id])[0]} is outside To. Choose aircraft before Jog.`);
    } else if (canJog && states[id] === 'Airborne') {
      setJog({ key: jogKey, id });
    } else {
      setError(`Jog unavailable for ${aircraftNames([id])[0]}. Check flight status.`);
    }
  }, [aircraftNames, canJog, commandScope.ids, jogKey, states]);
  useEffect(() => {
    if (!aircraftIntent || consumed.current === aircraftIntent || !storageKey || selection.key !== storageKey) return;
    const id = String(aircraftIntent.id);
    const requested = clusters.find(c => c.members.some(m => String(m.hw_id) === id));
    if (requested && requested.cluster_id !== selection.id) {
      setSelection({ key: storageKey, id: requested.cluster_id });
      return;
    }
    if (requested && !commandScope.initialized) return;
    consumed.current = aircraftIntent;
    if (!requested) setError('Aircraft unavailable in the active formation.');
    else if (aircraftIntent.action === 'inspect') setInspectedId(requested.members.find(m => String(m.hw_id) === id).hw_id);
    else if (aircraftIntent.action === 'jog') requestJog(id);
    onAircraftIntentConsumed?.();
  }, [aircraftIntent, clusters, commandScope.initialized, onAircraftIntentConsumed, requestJog, selection.id, selection.key, storageKey]);
  const aircraftAction = (action, id) => {
    if (action === 'inspect') setInspectedId(id);
    else if (action === 'jog') requestJog(id);
    else onDesignAction?.(action, id);
  };
  const flightRows = Object.fromEntries(members.map(m => {
    const id = m.hw_id;
    const node = heldScope ? holdStatuses[id] : nodeStatuses[id];
    const label = takeoff.statuses[id] || (node.label === 'Retry available' ? (m.available ? states[id] : 'Telemetry delayed') : released.includes(id) ? (node.checkMode ? 'Rejoin required' : 'Independent')
      : node.returnOwned || heldScope || node.tone !== 'neutral' ? node.label : states[id]);
    return [id, { ...node, label, tone: node.label === 'Retry available' && m.available ? 'neutral' : node.tone,
      tracking: node.tracking && !released.includes(id) && !takeoff.statuses[id] }];
  }));
  const { value: displayInspected, retained: lastSeen } = useBriefLossGrace(
    { member: inspected, phase: flightRows[inspectedId]?.label }, inspected?.available === false, String(inspectedId || ''));
  const selectedFollowers = members.filter(m => String(m.follow) !== '0' && commandScope.ids.includes(m.hw_id));
  const startAction = <ActionButton data-rejoin-attention={toolbarRejoining} pendingLabel="Checking…" type="button" className={`operator-button operator-button--${primary === 'start' ? 'primary' : 'ghost'}`}
    disabled={busy || (!canCommand && !pendingStart)} onClick={() => review('start')}><StartActionIcon aria-hidden="true" /> {toolbarLabel}</ActionButton>;
  const previewChoice = previewDelayed && confirmation && !confirmation.rejoin && !pendingStart
    && ['start', 'takeoff'].includes(confirmation.action) && (
      <label className="swarm-ops__preview-choice">
        <input type="checkbox" checked={Boolean(confirmation.useLastPreview)} disabled={busy}
          onChange={event => {
            setConfirmation({ ...confirmation, useLastPreview: event.target.checked });
            setError('');
          }} />
        <span>Skip station refresh for this attempt <small>Preview {Number.isFinite(preview?.receivedAtMs) ? `${Math.max(0, Math.floor((now - preview.receivedAtMs) / 1000))} s old` : 'age unknown'} · Aircraft checks stay on</small></span>
      </label>
    );
  const grounded = ids.filter(id => states[id] === 'Grounded');
  const selectedGrounded = grounded.filter(id => commandScope.ids.includes(id));
  const remaining = selectedGrounded.length ? selectedGrounded : grounded;

  return (
    <section className="swarm-ops operator-console" aria-label="Swarm operations">
      <header className="swarm-ops__header">
        <div>{resolvingCluster && <span role="status">Loading formation…</span>}{clusters.length === 1 && cluster && <strong>Cluster {cluster.cluster_id}</strong>}{!resolvingCluster && (clusters.length > 1 || !cluster) && <label>
          <select aria-label="Swarm formation" value={cluster?.cluster_id || ''} disabled={busy || returnReviewOpen || Boolean(takeoff.progress) || returning}
            onChange={(e) => chooseCluster(e.target.value)}>
            {!cluster && <option value="">Select formation</option>}
            {clusters.map((c) => <option key={c.cluster_id} value={c.cluster_id}>Cluster {c.cluster_id} · {c.members.length} drones</option>)}
          </select>
        </label>}</div>
        {cluster && (!groupLanding || displayStatus.warning) &&
          <StatusBadge tone={displayStatus.warning ? 'warning' : 'neutral'}>{displayStatus.status}</StatusBadge>}
        <SwarmOtherActions>
          <a href="/globe-view">Globe</a>
          {remaining.length > 0 && canCommand && selectedStates.includes('Airborne') && !returning && !takeoff.progress &&
            <button type="button" className="operator-button operator-button--ghost"
              disabled={busy} onClick={() => review('takeoff', remaining)}>
              <FaArrowUp aria-hidden="true" /> Takeoff remaining · {swarmNamesSummary(aircraftNames(remaining))}
            </button>}
          {['takeoff', 'select', 'following'].includes(primary) && startAction}
          <button className="operator-button operator-button--ghost" type="button" disabled={busy || !canCommand} onClick={() => review('hold')}>
            {selectedFlightStates.some(state => state === 'airborne') && commandScope.ids.some(id => flightContext[id]?.following)
              ? 'Stop following' : LABELS.hold}
          </button>
          <div className="swarm-ops__secondary-toolbar" ref={setSecondaryToolbar} />
        </SwarmOtherActions>
      </header>
      <div className="swarm-ops__targets">
        {cluster && commandScope.initialized && <CommandAircraftControl ids={commandScope.ids} aircraft={pickerAircraft} totalCount={ids.length}
          review={{ unresolvedIds: commandScope.missing, hiddenIds: [] }}
          disabled={!commandScope.initialized || Boolean(confirmation) || returnReviewOpen || busy || Boolean(takeoff.progress) || returning}
          onOpen={() => setChoosingRecipients(true)} />}
      </div>
      <div className="swarm-ops__actions">
        {primary === 'takeoff' && <ActionButton pendingLabel="Checking…" type="button" className="operator-button operator-button--primary"
          disabled={busy || !canCommand} onClick={() => review('takeoff')}><FaArrowUp aria-hidden="true" /> Takeoff</ActionButton>}
        {primary === 'takeoffProgress' && takeoff.progress}
        {(primary === 'start' || (primary === 'return' && !returning && toolbarRejoining)) && startAction}
        {primary === 'progress' && <strong role="status">{progress === 'Joining' ? 'Joining formation' : progress}</strong>}
        {primary === 'following' && <strong role="status">Following</strong>}
        {cluster && primary === 'select' && <button type="button" className="operator-button operator-button--primary"
          disabled={!commandScope.initialized} onClick={() => setChoosingRecipients(true)}>Select aircraft</button>}
        {primary === 'return' && !returning && !toolbarRejoining && selectedFollowers.length > 0 &&
          <RejoinStatus followers={selectedFollowers} rows={flightRows} members={members} />}
        <SequentialReturnControl targetIds={commandScope.ids} targetNames={aircraftNames(commandScope.ids)}
          compact contextKey={contextKey} buttonLabel="Sequential RTL" disabled={!canCommand}
          toolbarTarget={secondaryToolbar}
          onReviewImmediateReturn={() => review('rtl')}
          validateReview={async () => {
            const epoch = beginReturn();
            await freshReview({ clusterId: selection.id, revision: preview.revision, targets: commandScope.ids });
            if (epoch !== intentEpoch.current) throw new Error('Newer recovery requested. Review Return again.');
            setHoldReceipt(null);
          }} />
        <SwarmReturnControl groundedIds={groundObservations.filter(item => item.confirmed).map(item => item.key)}
          observedAt={linkNow} holdButton={waitingForFollowers ? holdButton : null} key={returnStorageKey} storageKey={returnStorageKey} targetIds={commandScope.ids}
          members={members} clusterId={cluster?.cluster_id} revision={preview?.revision}
          recoveryRevision={intentEpoch.current} disabled={!canCommand} primary={primary === 'return'} toolbarTarget={canReturn ? secondaryToolbar : null} onReceiptChange={setReturnPending}
          onRecovery={(action, reviewedIds) => {
            if (action === 'holdAll') return holdSwarm();
            if (JSON.stringify(reviewedIds) !== JSON.stringify(commandScope.ids)) {
              setError('Aircraft changed. Review the selection.');
              return;
            }
            review(action);
          }}
          onReviewChange={setReturnReviewOpen} onActiveReturnChange={setReturnObservation}
          onBeforeManagedReturn={beginReturn} />
      </div>
      <SwarmJog runtimeMode={preview?.runtime_mode?.toLowerCase()} key={flightContextKey} context={flightContextKey} open={jog?.key === jogKey && !returning} initialId={jog?.id}
        members={members} targets={commandScope.ids}
        sampleAgeMs={Math.max(0, linkNow - preview?.observed_at_ms)}
        telemetryDelayed={Boolean(previewError)} nodes={preview?.runtime_nodes} onClose={() => setJog(null)} onHoldAll={holdSwarm} />
      <AircraftMenuProvider members={members} scope={flightContextKey} onAction={aircraftAction}
        canEdit={() => Boolean(onDesignAction)} canJog={id => states[id] === 'Airborne' && !returning && !takeoff.progress}>
        <div className="swarm-ops__live">
          <LiveFormation key={flightContextKey} scope={flightContextKey} members={members} observedAt={linkNow} sampleAt={preview?.observed_at_ms}
            statuses={flightRows} targets={commandScope.ids} inspected={inspectedId} onInspect={setInspectedId}
            branch={branch} spacing={spacing} onToggleSpacing={() => setSpacingVisible(shown => !shown)} />
          <SwarmFlightRows simulated={preview?.runtime_mode === 'SITL'} key={flightContextKey + '-rows'} members={members} statuses={flightRows} links={links}
            revision={preview?.revision} nodes={preview?.runtime_nodes}
            branch={branch} inspected={inspectedId} onInspect={setInspectedId} />
        </div>
      </AircraftMenuProvider>
      <div role="group" aria-label="Flight controls" className="swarm-ops__recovery">
        {!waitingForFollowers && holdButton}
        {!waitingForFollowers && <button type="button" className="operator-button operator-button--ghost" disabled={!canCommand}
          onClick={() => review('land')}><FaArrowDown aria-hidden="true" /> Land here</button>}
        <button type="button" className="operator-button operator-button--ghost" disabled={!canCommand}
          title="Each aircraft returns to its own home" onClick={() => review('rtl')}><FaHome aria-hidden="true" /> RTL</button>
        {canJog && <button type="button" className="operator-button operator-button--ghost"
          onClick={() => setJog({ key: jogKey })}><FaArrowsAlt aria-hidden="true" /> Jog</button>}
      </div>
      {inspected && <div className="swarm-ops__inspection" aria-label="Aircraft details">
        <strong>{memberLabel(inspected, members)}</strong><span>{movementSummary(inspected, members)}</span>
        <span>Flight · {lastSeen && 'Last seen · '}{displayInspected.phase}</span>
        <p>PX4 mode: {displayInspected.member?.available ? getFlightModeName(displayInspected.member.flight_mode) : 'Unknown'}</p>
        {flightRows[inspectedId]?.reviewRequired && <p>Following needs your confirmation. Select Rejoin to review.</p>}
        {flightRows[inspectedId]?.label === 'Check mode' && <p>Rejoin unavailable. Check PX4 Hold, leader activity and the last command.</p>}
        {preview?.runtime_nodes?.[inspectedId]?.report?.detail && <p>{preview.runtime_nodes[inspectedId].report.detail}</p>}
        <LeaderLinkDetails follow={inspected.follow} observation={links[inspectedId]}
          holding={inspected.available === true ? inspected.armed === true && Number(inspected.flight_mode) === 0x03040000 : null} />
        {inspected.available && inspected.armed === false && <Px4ArmingDisclosure hwId={inspectedId} verdict={inspectedVerdict} observation={px4.rows[inspectedId] || null}
          refresh={px4.refresh} />}
        {inspected.available && inspected.readiness_summary && <details><summary>MDS observation</summary><span>{inspected.readiness_summary}</span></details>}
        <button type="button" className="operator-button operator-button--ghost" onClick={() => setInspectedId(null)}>Close details</button>
      </div>}
      <SwarmFormationSource
        planHref={`/swarm-design?tab=formation${cluster ? `&drone=${encodeURIComponent(cluster.cluster_id)}` : ''}`}
        captureHref={`/swarm-design?tab=formation&capture=1${cluster ? `&drone=${encodeURIComponent(cluster.cluster_id)}` : ''}&capture_targets=1${commandScope.ids.map(id => `&target_hw_ids=${encodeURIComponent(id)}`).join('')}`}
        disabled={busy} captureDisabled={!cluster || members.length < 2} />

      {!resolvingCluster && !cluster && preview && <p role="status">{clusters.length ? 'Select a saved formation.' : <a href="/swarm-design?tab=formation">Create a formation</a>}</p>}
      {error && !confirmation && <p role="alert">{error}</p>}
      {choosingRecipients && <CommandAircraftPicker selectedIds={commandScope.ids} configuredIds={ids} aircraft={pickerAircraft}
        preset={{ label: 'Cluster', ariaLabel: 'Use entire cluster', ids, Icon: FaLayerGroup, title: 'Use the entire displayed formation' }}
        showAllConfigured={false} help="To applies to Takeoff, Start, Swarm Return, Sequential RTL and individual actions. Hold all stops the whole formation."
        onClose={() => setChoosingRecipients(false)} onApply={next => { commandScope.choose(next); setChoosingRecipients(false); }} />}
      <TakeoffDialog reviewOption={previewChoice} onTargetsChange={() => setConfirmation(current => current ? { ...current, useLastPreview: false } : current)} operation={takeoff} onSubmitted={() => setConfirmation(null)} open={confirmation?.action === 'takeoff'}
        command={confirmation ? { mission_type: 10, trigger_time: 0, target_drone_ids: confirmation.targets,
          idempotency_key: confirmation.key, takeoff_altitude: height,
          uiMeta: { operatorLabel: 'Takeoff', remainingOnly: confirmation.remainingOnly, targetLabel: `Cluster ${confirmation.clusterId}` } } : null}
        heightAdvisory={cluster?.altitude_warning} advisoryReceivedAtMs={preview?.receivedAtMs} aircraft={members} beforeSubmit={payload => freshReview({ ...confirmation, targets: payload.target_drone_ids })}
        onClose={() => setConfirmation(null)} />
      <ConfirmDialog appearance="console" open={Boolean(confirmation) && confirmation.action !== 'takeoff'} title={confirmationLabel}
        confirmLabel={confirmation?.action === 'start' && checkReceipt ? 'Check command' : confirmation ? `Confirm ${confirmationLabel}` : 'Confirm'} busy={busy}
        busyLabel={busyLabel} allowDismissWhileBusy
        cancelLabel={busy ? 'Close' : 'Cancel'}
        onCancel={() => {
          busyOwner.current = null;
          setBusyLabel('');
          setConfirmation(null);
        }} onConfirm={send}
        message={confirmation ? <div className="swarm-ops__confirmation">
          <div className="swarm-ops__review-targets">
            <strong title={`${confirmation.targets.length} aircraft`}>{confirmation.rejoin
              ? `Rejoin · ${aircraftNames(confirmation.targets).join(' · ')}` : swarmNamesSummary(aircraftNames(confirmation.targets))}</strong>
            <small title={`Not commanded: ${swarmNamesSummary(members.filter(m => !confirmation.targets.includes(m.hw_id)).map(m => memberLabel(m, members))) || 'None'}`}>
              {confirmation.targets.length}/{members.length} aircraft</small>
          </div>
          {confirmation.rejoin && confirmation.targets.map(id => {
            const node = preview?.runtime_nodes?.[id];
            const reason = node?.review_required && node.report?.detail;
            return reason && <small key={id}>{confirmation.targets.length > 1 && `${aircraftNames([id])[0]} · `}{reason}</small>;
          })}
          {confirmation.rejoin && confirmation.references?.length > 0 &&
            <small><FaLink aria-hidden="true" /> Leader reference · {aircraftNames(confirmation.references).join(' · ')}</small>}
          {confirmation.unchangedSelection?.length > 0 && <small>Unchanged · {aircraftNames(confirmation.unchangedSelection).join(' · ')}</small>}
          {confirmation.action === 'start' && !confirmation.rejoin && <>
            {(confirmation.references || []).length > 0 && <small className="swarm-ops__references" title="Read-only leader references. No command is sent to these aircraft."><FaLink aria-hidden="true" /> Leader reference: {swarmNamesSummary(confirmation.references.map(id => aircraftNames([id])[0]))}</small>}
            <details className="swarm-ops__review-checks">
              <summary className="operator-review-trigger"><FaRulerCombined aria-hidden="true" />
                <span>Spacing</span><FaChevronRight className="operator-review-chevron" aria-hidden="true" />
              </summary><ul>{members.filter((m) => confirmation.targets.includes(m.hw_id)).map((m) => <li key={m.hw_id}>{memberLabel(m, members)} · {movementSummary(m, members)} · {formationReferenceLabel(m.frame)}</li>)}</ul></details></>}
          {confirmation.action === 'start' && previewChoice}
          {confirmation.action === 'hold' && <p>Hold the selected aircraft and stop any active following.</p>}
          {confirmation.action === 'land' && <p>Land at current positions.</p>}
          {confirmation.action === 'rtl' && <p><strong>PX4 return destinations</strong> · Home, rally or mission landing. Paths may cross.</p>}
          {busy && <small>Closing does not cancel the command.</small>}
          {error && <p role="alert">{error}</p>}
        </div> : ''} />
    </section>
  );
}
