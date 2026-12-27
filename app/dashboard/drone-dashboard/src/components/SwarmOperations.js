import useBriefLossGrace from '../hooks/useBriefLossGrace';
import SwarmHeightAdvisory from './SwarmHeightAdvisory';
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FaArrowUp, FaPlay, FaRedoAlt, FaPause, FaEllipsisH, FaLayerGroup, FaLink, FaChevronRight, FaRulerCombined, FaArrowsAlt, FaArrowDown, FaHome } from 'react-icons/fa';
import { fetchGcsResource } from '../services/gcsApiService';
import { isAmbiguousSubmissionTransportFailure } from '../services/droneApiService';
import { getBackendURL } from '../config/apiConfig';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { useAuth } from '../contexts/AuthContext';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';
import { holdNodeStatus, memberFlightState, memberLabel, movementSummary } from '../utilities/swarmOperationModel';
import { ConfirmDialog, StatusBadge } from './ui/OperatorPrimitives';
import SequentialReturnControl from './SequentialReturnControl';
import SwarmReturnControl from './SwarmReturnControl';
import PrecisionMoveDialog from './PrecisionMoveDialog';
import LiveFormation from './LiveFormation';
import SwarmClusterDiagram from './SwarmClusterDiagram';
import { LeaderLinkDetails, readLeaderLink } from './SwarmLinkObservation';
import useObservationClock from '../hooks/useObservationClock';
import SwarmFormationSource from './SwarmFormationSource';
import TakeoffDialog, { GROUND_OBSERVATION_MAX_AGE_MS } from './TakeoffDialog';
import { Px4ArmingDisclosure, Px4MissionIndicators, usePx4Fleet } from './ui/Px4ArmingStatus';
import { px4ArmingVerdict } from '../utilities/px4Arming';
import CommandAircraftControl from '../features/fleet-overview/CommandAircraftControl';
import CommandAircraftPicker from '../features/fleet-overview/CommandAircraftPicker';
import useSwarmCommandScope, { swarmCommandScopeContext } from '../features/fleet-overview/useSwarmCommandScope';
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
const LABELS = { takeoff: 'Takeoff', start: 'Start Swarm', hold: 'Stop following', land: 'Land here', rtl: 'Immediate RTL' };
const TYPES = { takeoff: 10, start: 2, hold: 102, land: 101, rtl: 104 };
const RUNTIME_LABELS = { starting: 'Starting', active: 'Following', acquiring: 'Joining formation', settling: 'Settling',
  holding: 'Holding', partial: 'Partial', tracking_degraded: 'Link delayed', degraded: 'Degraded',
  pilot_takeover: 'Pilot takeover', stopped: 'Stopped', unconfirmed: 'Unconfirmed' };
const FOLLOWING_PHASES = new Set(['active', 'tracking']);
const AIRBORNE_PHASES = new Set([...FOLLOWING_PHASES, 'acquiring', 'settling', 'tracking_degraded', 'holding', 'recovering']);
const RETURN_NODE_LABELS = {
  following: 'Following', holding: 'Holding', returning: 'Returning', approaching: 'Approaching', landing: 'Landing',
  takeover: 'Control changed', unconfirmed: 'Return unconfirmed',
  rtl_requested: 'PX4 Return requested', rtl_confirmed: 'In PX4 Return',
  rtl_unconfirmed: 'PX4 Return unconfirmed', rtl_rejected: 'PX4 Return rejected',
};
const RETURN_ATTENTION = new Set(['takeover', 'unconfirmed', 'rtl_unconfirmed', 'rtl_rejected']);
const REJOIN_SCOPE_CHANGED = 'Rejoin targets changed. Review again.';

function rejoinScopeCurrent(reviewed, data) {
  return !reviewed.rejoin || Object.entries(reviewed.rejoin).every(([id, commandId]) => {
    const node = data.runtime_nodes?.[id];
    return (node?.review_required || node?.retry_available) && node.command_id === commandId;
  });
}

export default function SwarmOperations() {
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
  const [advanced, setAdvanced] = useState(false);
  const [secondaryToolbar, setSecondaryToolbar] = useState(null);
  const [choosingRecipients, setChoosingRecipients] = useState(false);
  const [inspectedId, setInspectedId] = useState(null);
  const [jog, setJog] = useState(null);
  const [moving, setMoving] = useState(false);
  const [pendingStart, setPendingStart] = useState(null);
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
      try {
        const response = await fetchGcsResource(PREVIEW, { signal: controller.signal, timeout: REVIEW_TIMEOUT_MS });
        if (live) { setPreview({ ...response.data, receivedAtMs: Date.now(), requestedAtMs }); setPreviewError(false); }
      } catch (_) { if (live) setPreviewError(true); }
      finally { if (live) timer = setTimeout(poll, 2000); }
    };
    poll();
    return () => { live = false; controller.abort(); clearTimeout(timer); };
  }, []);

  const storageKey = preview ? `mds-swarm:${getBackendURL()}:${preview.runtime_mode || 'unknown'}` : null;
  const pendingKey = storageKey ? `${storageKey}:pending-start` : null;
  const operatorId = auth.user?.username || auth.user?.id || 'trusted-session';
  const returnStorageKey = storageKey && !auth.loading ? JSON.stringify([storageKey, operatorId, 'swarm-return']) : null;
  useEffect(() => {
    if (!pendingKey) return;
    scope.current = pendingKey;
    setConfirmation(null);
    setError('');
    setPendingStart(null);
    setHoldReceipt(null);
    try {
      const pending = JSON.parse(sessionStorage.getItem(pendingKey));
      if (pending?.reviewed?.action === 'start'
          && pending.reviewed.key === pending.command?.smart_swarm_start?.idempotency_key) setPendingStart(pending);
    } catch (_) { /* live command history remains available if browser storage is disabled */ }
  }, [pendingKey]);
  const rememberPending = (pending, key = pendingKey) => {
    if (scope.current === key) setPendingStart(pending);
    try {
      if (pending) sessionStorage.setItem(key, JSON.stringify(pending));
      else sessionStorage.removeItem(key);
    } catch (_) { /* storage is optional */ }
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
          rememberPending(null, pendingKey);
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
    setSelection({ key: storageKey, id: saved || clusters[0]?.cluster_id || null });
  }, [storageKey, selection.key, clusters]);
  const chooseCluster = (id) => {
    setSelection({ key: storageKey, id });
    setConfirmation(null);
    setChoosingRecipients(false);
    try { sessionStorage.setItem(storageKey, id); } catch (_) { /* storage is optional */ }
  };
  // A disappeared explicit cluster is intentionally NOT replaced by another.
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
  const commandScope = useSwarmCommandScope(cluster && !auth.loading
    ? swarmCommandScopeContext(storageKey, cluster.cluster_id, operatorId) : null, ids);
  const canCommand = commandScope.initialized && commandScope.ids.length > 0 && !commandScope.missing.length;
  const pickerAircraft = members.map(member => ({ id: member.hw_id, label: member.callsign || `Drone ${member.hw_id}`,
    raw: member, identity: { posId: member.pos_id }, availability: { available: member.available, label: member.available ? 'Available' : 'Telemetry delayed' } }));
  const states = Object.fromEntries(members.map((m) => [m.hw_id, memberFlightState(m)]));
  const inspected = members.find((m) => m.hw_id === inspectedId);
  const { value: displayInspected } = useBriefLossGrace(inspected, inspected?.available === false, String(inspectedId || ''));
  const px4 = usePx4Fleet(Boolean(inspectedId) || confirmation?.action === 'start');
  const inspectedVerdict = px4ArmingVerdict(px4.rows[inspectedId], px4.now);
  const airborne = members.filter((m) => ['Airborne', 'Taking off', 'Returning', 'Landing'].includes(states[m.hw_id])).length;
  const monitor = commandMonitors.find((m) => m.missionType === 2
    && m.targetDrones?.length > 0 && m.targetDrones.every((id) => ids.includes(id)));
  const runtime = monitor?.swarmRuntime;
  const liveRuntime = !previewError && runtime && !monitor?.isTerminal && !monitor?.trackingIssue
    && Date.now() - monitor.updatedAtMs < 15000;
  let runtimeLabel = liveRuntime ? (monitor.targetDrones.length < ids.length
    ? `Partial · ${runtime.active_hw_ids?.length || 0}/${ids.length} engaged`
    : RUNTIME_LABELS[runtime.state]) : null;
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
    return { key: member.hw_id, value: onGround ? 'grounded' : inAir ? 'airborne' : 'unknown' };
  });
  const flightContextKey = JSON.stringify([returnStorageKey, cluster?.cluster_id, preview?.revision]);
  // Keep the command layout stable across missing observations without promoting them to current flight evidence.
  const previousFlightContext = retainedFlightContext.current?.key === flightContextKey ? retainedFlightContext.current.rows : null;
  const flightContext = Object.fromEntries(groundObservations.map(({ key, value }) => {
    const evidence = preview?.runtime_nodes?.[key];
    const previous = previousFlightContext?.[key];
    const commandId = evidence ? evidence.command_id : previous?.commandId;
    const retained = previous?.commandId === commandId ? previous : null;
    const phase = !previewError && !evidence?.stale ? evidence?.report?.phase : null;
    const state = value !== 'unknown' ? value : retained?.state === 'grounded' ? 'grounded'
      : evidence?.review_required || AIRBORNE_PHASES.has(phase) ? 'airborne' : retained?.state || 'unknown';
    const following = state === 'airborne' && !evidence?.review_required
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
    if (member.available && !evidence?.retry_available && evidence?.command_id === monitor?.commandId
      && liveRuntime && runtime.state === 'starting' && (!evidence?.report || evidence.report.phase === 'ready')) {
      return [member.hw_id, { tone: 'info', label: 'Connecting', symbol: '…' }];
    }
    if (evidence?.retry_available) return [member.hw_id, { tone: 'warning', symbol: '↻', label: 'Retry available' }];
    return [member.hw_id, evidence ? swarmNodeStatus(member, evidence.report, {
      stale: previewError || evidence.stale, hasSession: evidence.has_session, now: evidenceNow,
      reviewRequired: evidence.review_required && flightContext[member.hw_id]?.state !== 'grounded',
    }) : swarmNodeStatus(member, runtime?.nodes?.[member.hw_id], { stale: !liveRuntime, hasSession: Boolean(monitor && !monitor.isTerminal) })];
  }));
  if (preview?.runtime_nodes && members.some(m => preview.runtime_nodes[m.hw_id]?.has_session)) {
    const engaged = Object.values(nodeStatuses).filter(node => ['Following', 'Leading'].includes(node.label)).length;
    runtimeLabel = !airborne ? null : engaged === members.length ? 'In formation'
      : !engaged && liveRuntime && runtime.state === 'starting' ? 'Connecting' : `${engaged}/${members.length} engaged`;
  }
  const runtimeAttention = Object.values(nodeStatuses).some(node => ['warning', 'danger'].includes(node.tone));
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
  const status = previewError ? 'Telemetry delayed' : activeReturn ? 'Swarm Return'
    : heldScope ? `Hold · ${holdConfirmed}/${members.length} confirmed` : runtimeLabel
      || (members.length ? `${airborne}/${members.length} airborne` : preview ? 'Select formation' : 'Loading…');
  const { value: displayStatus } = useBriefLossGrace({ status, warning: previewError || ((activeReturn || runtimeLabel) && runtimeAttention) },
    previewError || members.some(member => member.available === false), String(cluster?.cluster_id || ''));
  const displayNodes = { members, nodeStatuses };
  const rejoinTargets = returnOwnsTargets || heldScope ? [] : commandScope.ids.filter(id => {
    if (!nodeStatuses[id]?.reviewRequired && !preview.runtime_nodes?.[id]?.retry_available) return false;
    const references = swarmReferenceIds(members, [id]);
    return references.length > 0 && references.every(reference =>
      flightContext[reference]?.state !== 'grounded' && (!preview.runtime_nodes?.[id]?.retry_available
        || flightContext[reference]?.following));
  });
  useEffect(() => {
    if (holdReceipt && (newerMission || members.some((member) => ['Returning', 'Landing', 'Taking off'].includes(memberFlightState(member))))) {
      setHoldReceipt(null);
    }
  }, [holdReceipt, newerMission, members]);

  const review = (action) => {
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
    const targets = rejoining ? rejoinTargets : [...commandScope.ids];
    const references = action === 'start' ? swarmReferenceIds(members, targets) : [];
    setError('');
    setConfirmation({ action, targets, references, excluded: [], revision: preview.revision,
      ...(rejoining && {
        rejoin: Object.fromEntries(targets.map(id => [id, preview.runtime_nodes[id].command_id])),
        unchangedSelection: commandScope.ids.filter(id => !targets.includes(id) && !references.includes(id)),
      }),
      clusterId: cluster.cluster_id, key: `swarm-${Date.now()}-${Math.random().toString(16).slice(2)}` });
  };
  const freshReview = async (reviewed) => {
    const requestedAt = Date.now();
    const requestedScope = scope.current;
    const response = await fetchGcsResource(PREVIEW, { timeout: REVIEW_TIMEOUT_MS });
    const current = response.data;
    if (requestedScope !== scope.current) throw new Error('Operation context changed.');
    const currentCluster = current.clusters.find((c) => c.cluster_id === reviewed.clusterId);
    if (current.revision !== reviewed.revision || !currentCluster
        || selection.id !== reviewed.clusterId) throw new Error('Formation changed. Review the targets again.');
    if (reviewed.targets) {
      const targets = currentCluster.members.map((member) => member.hw_id);
      if (!reviewed.targets.every(id => targets.includes(id))) throw new Error('Formation changed. Review the targets again.');
    }
    if (!rejoinScopeCurrent(reviewed, current)) throw new Error(REJOIN_SCOPE_CHANGED);
    setPreview({ ...current, receivedAtMs: Date.now(), requestedAtMs: requestedAt });
    return true;
  };
  const send = async () => {
    if (!confirmation || confirmation.action === 'takeoff') return;
    const submitLock = confirmation.action === 'start' ? startSubmitting : submitting;
    if (submitLock.current) return;
    const checkingPending = pendingStart && !pendingStart.needsReview;
    const reviewed = { ...confirmation };
    const startLabel = reviewed.rejoin ? 'Rejoin' : 'Start';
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
        rememberPending(null, sendScope);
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
      if (reviewed.action === 'start' && intentEpoch.current === sendEpoch) rememberPending(null, sendScope);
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
      const uncertain = reviewed.action === 'start' && isAmbiguousSubmissionTransportFailure(exc);
      if (reviewed.action === 'start' && !uncertain && (posted || !pendingStart)) rememberPending(null, sendScope);
      if (busyOwner.current !== operation) return;
      setError(uncertain ? `${startLabel} status unconfirmed. Check the same command.`
        : typeof detail === 'string' ? detail : detail?.message || exc.message || 'Command not confirmed. Check aircraft status.');
    } finally {
      submitLock.current = false;
      if (busyOwner.current === operation) { busyOwner.current = null; setBusyLabel(''); }
    }
  };
  const holdSwarm = async () => {
    if (!cluster || !ids.length || holdSubmitting.current) return;
    const sendScope = pendingKey;
    const targets = [...ids];
    const fingerprint = `${sendScope}:${cluster.cluster_id}:${targets.join(',')}`;
    if (pendingHold.current?.fingerprint !== fingerprint) pendingHold.current = {
      fingerprint,
      command: { mission_type: TYPES.hold, trigger_time: 0, target_drone_ids: targets,
        idempotency_key: `hold-${Date.now()}-${Math.random().toString(36).slice(2)}`,
        uiMeta: { operatorLabel: 'Hold Swarm', targetLabel: `Cluster ${cluster.cluster_id}` } },
    };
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
    : rejoinTargets.some(id => preview.runtime_nodes?.[id]?.retry_available) ? 'Retry followers'
      : toolbarRejoining ? 'Rejoin' : 'Start Swarm';
  const leader = members.find(member => String(member.follow) === '0');
  const jogTarget = leader && commandScope.ids.includes(leader.hw_id) ? leader.hw_id : null;
  const submitJog = async (data, options = {}) => {
    if (moving || jogTarget !== jog?.id || jog.context !== contextKey) return false;
    setMoving(true);
    try {
      const result = await submitCommandWithLifecycleFeedback({ ...data, target_drone_ids: [jog.id],
        uiMeta: { ...data.uiMeta, targetLabel: memberLabel(leader) } }, commandLifecycleCallbacks);
      const accepted = result?.accepted_for_tracking === true;
      if (accepted && options.closeOnSuccess !== false) setJog(null);
      return accepted;
    } catch (failure) {
      setError(failure.message || 'Leader movement unconfirmed');
      return false;
    } finally { setMoving(false); }
  };
  const StartActionIcon = toolbarRejoining ? FaRedoAlt : FaPlay;
  const waitingForFollowers = activeReturn?.state === 'rejoining';
  const holdButton = <button type="button" className="operator-button operator-button--ghost"
    disabled={Boolean(holdBusyLabel) || !cluster} title="Hold the entire displayed cluster, regardless of To"
    onClick={holdSwarm}><FaPause aria-hidden="true" /> {holdBusyLabel || 'Hold all'}</button>;
  const startInPrimary = pendingStart || rejoinTargets.length > 0 || !canCommand
    || !commandScope.ids.every(id => flightContext[id]?.following);
  const startAction = <button type="button" className={`operator-button operator-button--${airborneContext ? 'primary' : 'ghost'}`}
    disabled={busy || (!canCommand && !pendingStart)} onClick={() => review('start')}><StartActionIcon aria-hidden="true" /> {toolbarLabel}</button>;
  const aircraftNames = (aircraftIds) => aircraftIds.map(id => members.find(member => member.hw_id === id)?.callsign || `Drone ${id}`);
  const heightAdvisory = <SwarmHeightAdvisory warning={cluster?.altitude_warning} targetIds={commandScope.ids}
    aircraft={members} receivedAtMs={preview?.receivedAtMs} />;

  return (
    <section className="swarm-ops operator-console" aria-label="Swarm operations">
      <header className="swarm-ops__header">
        <div><h3>Swarm</h3>{clusters.length === 1 && cluster && <small>Cluster {cluster.cluster_id} · {members.length} aircraft</small>}{(clusters.length > 1 || !cluster) && <label>
          <select aria-label="Swarm formation" value={cluster?.cluster_id || ''} disabled={busy || returnReviewOpen}
            onChange={(e) => chooseCluster(e.target.value)}>
            {!cluster && <option value="">Select formation</option>}
            {clusters.map((c) => <option key={c.cluster_id} value={c.cluster_id}>Cluster {c.cluster_id} · {c.members.length} drones</option>)}
          </select>
        </label>}</div>
        <StatusBadge tone={displayStatus.warning ? 'warning' : 'neutral'}>{displayStatus.status}</StatusBadge>
        <button type="button" className="operator-button operator-button--ghost swarm-ops__overflow"
          aria-label="Other actions" title="Other actions" aria-expanded={advanced}
          onClick={() => setAdvanced(!advanced)}><FaEllipsisH aria-hidden="true" /></button>
      </header>
      <div className="swarm-ops__targets">
        <CommandAircraftControl ids={commandScope.ids} aircraft={pickerAircraft} totalCount={ids.length}
          review={{ unresolvedIds: commandScope.missing, hiddenIds: [] }}
          disabled={!commandScope.initialized || Boolean(confirmation) || returnReviewOpen || busy}
          onOpen={() => setChoosingRecipients(true)} />
      </div>
      {!airborneContext && !returnOwnsTargets && heightAdvisory}
      <div className="swarm-ops__actions">
        {!airborneContext && !returnOwnsTargets && <button type="button" className="operator-button operator-button--primary"
          disabled={busy || !canCommand} onClick={() => review('takeoff')}><FaArrowUp aria-hidden="true" /> Takeoff</button>}
        {startInPrimary && !returnOwnsTargets && startAction}
        {jogTarget && airborneContext && !returnOwnsTargets && <button type="button" className="operator-button operator-button--ghost"
          onClick={() => setJog({ id: jogTarget, context: contextKey })}><FaArrowsAlt aria-hidden="true" /> Jog D{jogTarget}</button>}
        <button type="button" className="operator-button operator-button--ghost" disabled={!canCommand}
          onClick={() => review('land')}><FaArrowDown aria-hidden="true" /> Land here</button>
        <button type="button" className="operator-button operator-button--ghost" disabled={!canCommand}
          onClick={() => review('rtl')}><FaHome aria-hidden="true" /> RTL</button>
        {!waitingForFollowers && holdButton}
        <SequentialReturnControl targetIds={commandScope.ids} targetNames={commandScope.ids.map(id => memberLabel(members.find(m => m.hw_id === id) || { hw_id: id }))}
          compact contextKey={contextKey} buttonLabel="Sequential RTL" disabled={!canCommand}
          toolbarTarget={advanced ? secondaryToolbar : null}
          onReviewImmediateReturn={() => review('rtl')}
          validateReview={async () => {
            const epoch = intentEpoch.current;
            await freshReview({ clusterId: selection.id, revision: preview.revision, targets: commandScope.ids });
            if (epoch !== intentEpoch.current) throw new Error('Newer recovery requested. Review Return again.');
            setHoldReceipt(null);
          }} />
        <SwarmReturnControl holdButton={waitingForFollowers ? holdButton : null} key={returnStorageKey} storageKey={returnStorageKey} targetIds={commandScope.ids}
          members={members} clusterId={cluster?.cluster_id} revision={preview?.revision}
          recoveryRevision={intentEpoch.current} disabled={!canCommand} primary={airborneContext} secondary={Boolean(startInPrimary)}
          toolbarTarget={advanced ? secondaryToolbar : null}
          onReviewChange={setReturnReviewOpen} onActiveReturnChange={setReturnObservation}
          onBeforeManagedReturn={() => {
            intentEpoch.current += 1;
            busyOwner.current = null;
            setBusyLabel('');
            setConfirmation(null);
            rememberPending(null, pendingKey);
            setHoldReceipt(null);
          }} />
      </div>
      {jog && jog.context === contextKey && jog.id === jogTarget && airborneContext && !returnOwnsTargets &&
        <PrecisionMoveDialog isOpen initialMode="live_jog" targetCount={1} targetHwId={jog.id} targetLabel={memberLabel(leader)}
          targetDescriptor={`Leader D${jog.id}`}
          liveMonitor={commandMonitors.find(m => m.missionType === 112 && m.targetDrones?.length === 1
            && m.targetDrones[0] === jog.id && !m.isTerminal)} submitting={moving} scopeLocked onClose={() => setJog(null)}
          onEditTargetScope={() => setJog(null)} onSubmit={submitJog} onSubmitHold={submitJog} />}
      <div className="swarm-ops__live">
      <LiveFormation members={members} observedAt={linkNow} sampleAt={preview?.observed_at_ms} statuses={nodeStatuses} targets={commandScope.ids} inspected={inspectedId} onInspect={setInspectedId} />
      <SwarmClusterDiagram members={displayNodes.members} links={links} selectedId={inspectedId} onSelect={setInspectedId}
        heightWarning={cluster?.altitude_warning} heightIds={commandScope.ids} heightReceivedAtMs={preview?.receivedAtMs}
        statuses={Object.fromEntries(displayNodes.members.map((m) => {
          const node = heldScope ? holdStatuses[m.hw_id] : displayNodes.nodeStatuses[m.hw_id];
          const label = node.returnOwned || node.tone !== 'neutral' ? node.label
            : heldScope ? node.label : states[m.hw_id];
          return [m.hw_id, { ...node,
            label: `${label}${m.available && Number.isFinite(m.relative_altitude_m) ? ` · ${m.relative_altitude_m.toFixed(1)} m` : ''}${m.available && Number.isFinite(m.battery_remaining) ? ` · ${Math.round(m.battery_remaining)}%` : ''}` }];
        }))} />
      </div>
      {inspected && <div className="swarm-ops__inspection" aria-label="Aircraft details">
        <strong>{memberLabel(inspected)}</strong><span>{movementSummary(inspected)}</span>
        <p>PX4 mode: {displayInspected?.available ? getFlightModeName(displayInspected.flight_mode) : 'Unknown'}</p>
        <p>{preview?.runtime_nodes?.[inspectedId]?.report?.detail || 'Following reason unknown'}</p>
        <LeaderLinkDetails follow={inspected.follow} observation={links[inspectedId]}
          holding={inspected.available === true ? inspected.armed === true && Number(inspected.flight_mode) === 0x03040000 : null} />
        <Px4ArmingDisclosure hwId={inspectedId} verdict={inspectedVerdict} observation={px4.rows[inspectedId] || null}
          refresh={px4.refresh} />
        {inspected.available && inspected.readiness_summary && <details><summary>MDS observation</summary><span>{inspected.readiness_summary}</span></details>}
        {(airborneContext || returnOwnsTargets) && heightAdvisory}
        <button type="button" className="operator-button operator-button--ghost" onClick={() => setInspectedId(null)}>Close details</button>
      </div>}
      <SwarmFormationSource
        planHref={`/swarm-design?tab=formation${cluster ? `&drone=${encodeURIComponent(cluster.cluster_id)}` : ''}`}
        captureHref={`/swarm-design?tab=formation&capture=1${cluster ? `&drone=${encodeURIComponent(cluster.cluster_id)}` : ''}&capture_targets=1${commandScope.ids.map(id => `&target_hw_ids=${encodeURIComponent(id)}`).join('')}`}
        disabled={busy} captureDisabled={!cluster || members.length < 2} />

      {advanced && <div className="swarm-ops__advanced">
        <a href="/globe-view">Globe</a>
        {!startInPrimary && startAction}
        {['hold'].map((action) => <button className="operator-button operator-button--ghost" type="button" key={action} disabled={busy || !canCommand} onClick={() => review(action)}>{LABELS[action]}</button>)}
        <div className="swarm-ops__secondary-toolbar" ref={setSecondaryToolbar} />
      </div>}
      {!cluster && preview && <p role="status">{clusters.length ? 'Select a saved formation.' : <a href="/swarm-design?tab=formation">Create a formation</a>}</p>}
      {error && !confirmation && <p role="alert">{error}</p>}
      {choosingRecipients && <CommandAircraftPicker selectedIds={commandScope.ids} configuredIds={ids} aircraft={pickerAircraft}
        preset={{ label: 'Cluster', ariaLabel: 'Use entire cluster', ids, Icon: FaLayerGroup, title: 'Use the entire displayed formation' }}
        showAllConfigured={false} help="To applies to Takeoff, Start, Swarm Return, Sequential RTL and individual actions. Hold all stops the whole formation."
        onClose={() => setChoosingRecipients(false)} onApply={next => { commandScope.choose(next); setChoosingRecipients(false); }} />}
      <TakeoffDialog open={confirmation?.action === 'takeoff'}
        command={confirmation ? { mission_type: 10, trigger_time: 0, target_drone_ids: confirmation.targets,
          idempotency_key: confirmation.key, takeoff_altitude: height,
          uiMeta: { operatorLabel: 'Takeoff', targetLabel: `Cluster ${confirmation.clusterId}` } } : null}
        heightAdvisory={cluster?.altitude_warning} advisoryReceivedAtMs={preview?.receivedAtMs} aircraft={members} beforeSubmit={payload => freshReview({ ...confirmation, targets: payload.target_drone_ids })}
        onAccepted={payload => commandScope.choose(payload.target_drone_ids)} onClose={() => setConfirmation(null)} />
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
            <small title={`Not commanded: ${swarmNamesSummary(members.filter(m => !confirmation.targets.includes(m.hw_id)).map(memberLabel)) || 'None'}`}>
              {confirmation.targets.length}/{members.length} aircraft</small>
          </div>
          {confirmation.unchangedSelection?.length > 0 && <small>Unchanged · {aircraftNames(confirmation.unchangedSelection).join(' · ')}</small>}
          {confirmation.action === 'start' && confirmation.rejoin && <div className="swarm-ops__rejoin-summary">
            <small>Will rejoin · {aircraftNames(confirmation.targets).join(' · ')}</small>
            {((confirmation.references || []).length + (confirmation.unchangedSelection || []).length) > 0 && <small>Already following · {aircraftNames([...(confirmation.references || []), ...(confirmation.unchangedSelection || [])]).join(' · ')}</small>}
          </div>}
          {confirmation.action === 'start' && !confirmation.rejoin && <SwarmHeightAdvisory warning={cluster?.altitude_warning} targetIds={confirmation.targets} referenceIds={confirmation.references || []} aircraft={members} receivedAtMs={preview?.receivedAtMs} />}
          {confirmation.action === 'start' && !confirmation.rejoin && <>
            {(confirmation.references || []).length > 0 && <small className="swarm-ops__references" title="Read-only leader references. No command is sent to these aircraft."><FaLink aria-hidden="true" /> Leader reference: {swarmNamesSummary(confirmation.references.map(id => members.find(m => m.hw_id === id)?.callsign || `H${id}`))}</small>}
            <Px4MissionIndicators ids={confirmation.targets} rows={px4.rows} now={px4.now} refresh={px4.refresh} />
            <details className="swarm-ops__review-checks">
              <summary className="operator-review-trigger"><FaRulerCombined aria-hidden="true" />
                <span>Spacing</span><FaChevronRight className="operator-review-chevron" aria-hidden="true" />
              </summary><ul>{members.filter((m) => confirmation.targets.includes(m.hw_id)).map((m) => <li key={m.hw_id}>Drone {m.hw_id}: {movementSummary(m)} · {formationReferenceLabel(m.frame)}</li>)}</ul></details></>}
          {confirmation.action === 'hold' && <p>Stop following and command Hold.</p>}
          {confirmation.action === 'land' && <p>Land at current positions.</p>}
          {confirmation.action === 'rtl' && <p><strong>PX4 return destinations</strong> · Home, rally or mission landing. Paths may cross.</p>}
          {busy && <small>Closing does not cancel the command.</small>}
          {error && <p role="alert">{error}</p>}
        </div> : ''} />
    </section>
  );
}
