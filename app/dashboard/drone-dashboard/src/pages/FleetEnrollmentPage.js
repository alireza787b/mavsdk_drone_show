import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import {
  FaArrowRight,
  FaArrowLeft,
  FaInfoCircle,
  FaCopy,
  FaHistory,
  FaSearch,
  FaSlidersH,
  FaBan,
  FaExclamationTriangle,
  FaPauseCircle,
  FaPlus,
  FaNetworkWired,
  FaRedoAlt,
  FaSatelliteDish,
  FaSyncAlt,
  FaTerminal,
} from 'react-icons/fa';
import { AircraftActions, AircraftMenuProvider, flightControls, useAircraftMenu } from '../components/AircraftMenu';
import { ActionButton } from '../components/ui/ActionButton';
import { useAuth } from '../contexts/AuthContext';
import { getBackendURL } from '../config/apiConfig';
import { useEnrollmentDecisions } from '../hooks/useEnrollmentDecisions';
import { EnrollmentAircraftMark, EnrollmentPairing } from '../components/enrollment/EnrollmentAircraft';
import useFetch from '../hooks/useFetch';
import EnrollmentHistory from '../components/enrollment/EnrollmentHistory';
import { canonicalHost } from '../utilities/networkAddress';
import {
  acceptFleetCandidate,
  finishEnrollmentDefinition,
  enrollmentDefinitionPath,
  ignoreFleetCandidate,
  recoverFleetCandidate,
  rejectFleetCandidate,
  replaceFleetCandidate,
} from '../services/fleetEnrollmentApiService';
import { buildGcsUrl, GCS_ROUTE_KEYS } from '../services/gcsApiService';
import {
  compareMissionIds,
  findDuplicatePositionAssignment,
  isPositiveIntegerId,
  formatDroneLabel,
  formatShowSlotLabel,
  normalizeComparableId,
  normalizeDroneConfigData,
} from '../utilities/missionIdentityUtils';
import AircraftConnectionsDialog from '../features/fleet-ops/AircraftConnectionsDialog';
import AircraftRecoveryDialog from '../features/fleet-ops/AircraftRecoveryDialog';
import AircraftConfigurationStatus, {
  configurationEvidenceFromHeartbeat,
} from '../features/fleet-ops/AircraftConfigurationStatus';
import AddressChoice, { resolveAddressChoice } from '../features/fleet-ops/AddressChoice';
import {
  ActionIconButton,
  ConfirmDialog,
  DocsLink,
  EmptyState,
  OperatorNotice,
  PageActionBar,
  PageShell,
  StatusBadge,
} from '../components/ui/OperatorPrimitives';
import '../styles/FleetEnrollmentPage.css';

const ACTIVE_STATE_SET = new Set(['pending_operator_review', 'conflict']);
const INSTALL_COMPANION_URL = 'https://raw.githubusercontent.com/alireza787b/mavsdk_drone_show/main/tools/install_companion.sh';

function companionStationAddress(value) {
  try {
    const url = new URL(value.includes('://') ? value.trim() : `http://${value.trim()}`);
    const host = canonicalHost(url.hostname);
    if (!host || ['localhost', '0.0.0.0'].includes(host) || host.startsWith('127.') || host.endsWith('.localhost')
      || !['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null;
    if (url.protocol === 'http:' && !url.port) url.port = '5030';
    return { host, port: url.protocol === 'http:' ? url.port || '80' : '5030', url: url.href.replace(/\/$/, '') };
  } catch {
    return null;
  }
}

function CompanionSetup() {
  const [address, setAddress] = useState(() => {
    const url = getBackendURL();
    return companionStationAddress(url) ? url : '';
  });
  const [copyState, setCopyState] = useState('');
  const commandInput = useRef(null);
  const station = companionStationAddress(address);
  const quote = value => `'${value.replaceAll("'", "'\\''")}'`;
  const command = station && `curl -fsSL ${INSTALL_COMPANION_URL} | sudo env MDS_GCS_API_PORT=${station.port} bash -s -- --gcs-ip ${quote(station.host)} --gcs-api-url ${quote(station.url)}`;

  async function copyCommand() {
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(command);
        setCopyState('Copied');
        return;
      } catch {
        // HTTP stations and denied clipboard permission can use the selection path.
      }
    }
    commandInput.current?.focus();
    commandInput.current?.select();
    try {
      if (document.execCommand?.('copy')) {
        setCopyState('Copied');
        return;
      }
    } catch {
      // Keep the command selected for the operator's own copy action.
    }
    setCopyState('Command selected. Copy it to the companion terminal.');
  }

  return <details className="enrollment-companion">
    <summary><FaTerminal aria-hidden="true" /> Set up a companion</summary>
    <div className="enrollment-companion__body">
      <label>Ground station address
        <input type="text" inputMode="url" value={address} placeholder="http://station.lan:5030"
          onChange={event => { setAddress(event.target.value); setCopyState(''); }} />
      </label>
      {command && <div className="enrollment-companion__command">
        <textarea readOnly rows={3} ref={commandInput} aria-label="Companion install command" value={command} spellCheck={false} />
        <ActionButton className="operator-button" aria-label="Copy install command" pendingLabel="Copying…" onClick={copyCommand}>
          <FaCopy aria-hidden="true" /> Copy
        </ActionButton>
      </div>}
      <p>{command ? 'Run on the companion. When it appears below, review and enroll it.' : 'Use the address the companion can reach.'}</p>
      {copyState && <span role="status">{copyState}</span>}
      <DocsLink route="/fleet-enrollment" label="Companion setup guide" />
    </div>
  </details>;
}

// Zero is a valid unassigned telemetry hint, but enrollment requires a positive slot.
function initialEnrollmentPosition(candidate, planned, fleet) {
  if (isPositiveIntegerId(planned?.pos_id)) return planned.pos_id;
  return [candidate.reported_pos_id, candidate.detected_pos_id, candidate.hw_id]
    .find(value => isPositiveIntegerId(value)
      && !findDuplicatePositionAssignment(fleet, candidate.hw_id, value)) || '';
}

function formatCandidateStateLabel(state) {
  switch (state) {
    case 'pending_operator_review':
      return 'Pending review';
    case 'conflict':
      return 'Conflict';
    case 'accepted':
      return 'Accepted';
    case 'rejected':
      return 'Rejected';
    case 'ignored':
      return 'Ignored';
    case 'superseded':
      return 'Superseded';
    default:
      return 'Unknown';
  }
}

function formatCandidateStateTone(state) {
  switch (state) {
    case 'conflict':
      return 'warning';
    case 'accepted':
      return 'success';
    case 'rejected':
      return 'danger';
    case 'ignored':
    case 'superseded':
      return 'muted';
    case 'pending_operator_review':
    default:
      return 'info';
  }
}

function formatRuntimeModeLabel(value) {
  const normalized = String(value || '').trim().toLowerCase();
  if (normalized === 'real') {
    return 'REAL';
  }
  if (normalized === 'sitl') {
    return 'SITL';
  }
  return 'Unknown';
}

function formatConflictReason(reason) {
  switch (reason) {
    case 'hw_id_already_in_fleet':
      return 'Hardware ID already exists in fleet config';
    case 'ip_already_in_fleet':
      return 'Control-plane IP already exists in fleet config';
    case 'duplicate_candidate_hw_id':
      return 'Another active candidate is using the same hardware ID';
    case 'duplicate_candidate_node_uuid':
      return 'Another hardware ID reports the same companion UUID';
    case 'missing_identity':
      return 'Candidate is missing a stable node identity';
    default:
      return String(reason || 'Unknown conflict');
  }
}

function formatHeartbeatSummary(candidate) {
  if (!candidate) {
    return 'Unknown';
  }
  const label = candidate.heartbeat_status
    ? candidate.heartbeat_status.replace(/^./, (value) => value.toUpperCase())
    : 'Unknown';
  if (candidate.heartbeat_age_sec === null || candidate.heartbeat_age_sec === undefined) {
    return label;
  }
  const seconds = candidate.heartbeat_age_sec;
  const age = seconds < 60 ? seconds + 's' : seconds < 3600 ? Math.floor(seconds / 60) + 'm' : Math.floor(seconds / 3600) + 'h';
  return label + ' · ' + age;
}

function buildCandidateSearchBlob(candidate) {
  return [
    candidate.candidate_id,
    candidate.callsign,
    candidate.hw_id,
    candidate.hostname,
    candidate.node_uuid,
    candidate.primary_control_ip,
    ...(candidate.ip_addresses || []),
    ...(candidate.endpoint_report?.addresses || []).map(entry => entry.ip),
    candidate.reported_pos_id,
    candidate.detected_pos_id,
    candidate.runtime_mode,
    candidate.registration_state,
    ...(candidate.conflict_reasons || []),
  ]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
}

function enrollmentIdentity(candidate) {
  return JSON.stringify([candidate?.candidate_id, candidate?.node_uuid, candidate?.hw_id,
    candidate?.runtime_mode, candidate?.registration_state]);
}

function hasAddressChange(candidate) {
  return candidate?.registration_state === 'accepted' && Boolean(candidate.endpoint_report?.addresses?.length);
}

function needsReview(candidate) {
  return ACTIVE_STATE_SET.has(candidate.registration_state) || hasAddressChange(candidate);
}

function filterCandidateByState(candidate, stateFilter) {
  if (stateFilter === 'all') {
    return true;
  }
  if (stateFilter === 'active') {
    return needsReview(candidate);
  }
  return candidate.registration_state === stateFilter;
}

function buildMutationNotice(responseData) {
  if (!responseData) {
    return null;
  }

  const warnings = Array.isArray(responseData.warnings) ? responseData.warnings : [];
  const postSync = responseData.post_sync || null;
  const candidate = responseData.candidate;
  const title = candidate?.hw_id
    ? formatDroneLabel(candidate.hw_id) + ' · ' + formatCandidateStateLabel(candidate.registration_state)
    : responseData.message || 'Enrollment saved';
  return {
    tone: warnings.length || responseData.status === 'warning' ? 'warning' : 'success',
    title, warnings,
    postSync,
  };
}

function EnrollmentNotice({ notice }) {
  if (!notice) {
    return null;
  }

  return (
    <OperatorNotice
      tone={notice.tone || 'info'}
      title={notice.title}
      action={notice.postSync?.required ? <Link to="/fleet-ops">Fleet Ops</Link> : null}
      className="fleet-enrollment-notice"
    >
      {notice.detail ? <span>{notice.detail}</span> : null}
      {notice.warnings?.length > 0 && <details className="fleet-enrollment-details">
        <summary>{notice.warnings.length === 1 ? '1 item to review' : notice.warnings.length + ' items to review'}</summary>
        <ul>{notice.warnings.map((warning, i) => <li key={i}>{warning}</li>)}</ul>
      </details>}
    </OperatorNotice>
  );
}

function CandidateStatePill({ state, addressChanged }) {
  return (
    <StatusBadge tone={addressChanged ? 'info' : formatCandidateStateTone(state)} className="fleet-enrollment-state-pill">
      {addressChanged ? 'Address review' : formatCandidateStateLabel(state)}
    </StatusBadge>
  );
}

function ActionDialog({
  isOpen,
  title,
  description,
  error,
  busy,
  confirmDisabled = false,
  onClose,
  onSubmit,
  submitLabel,
  tone = 'default',
  children,
}) {
  if (!isOpen) {
    return null;
  }

  return (
    <ConfirmDialog
      appearance="console"
      open={isOpen}
      title={title}
      message={(
        <div className="fleet-enrollment-dialog-content">
          {description ? <p className="fleet-enrollment-dialog-content__description">{description}</p> : null}
          {children}
          {error && <p role="alert">{error}</p>}
        </div>
      )}
      busy={busy}
      confirmDisabled={confirmDisabled}
      onCancel={onClose}
      onConfirm={onSubmit}
      confirmLabel={submitLabel}
      tone={tone === 'danger' ? 'danger' : 'neutral'}
    />
  );
}

function EnrollmentAircraftRow({ candidate, selected, onInspect, slotHint, showRuntime }) {
  const menu = useAircraftMenu();
  return <button type="button" className="enrollment-row" {...menu.bind(candidate.menuKey)}
    aria-pressed={selected} onClick={onInspect}>
    <EnrollmentAircraftMark />
    <span className="enrollment-row__identity">
      <strong title={candidate.callsign}>{candidate.callsign || formatDroneLabel(candidate.hw_id || '—')}</strong>
      <small>{candidate.callsign && 'H' + candidate.hw_id + ' · '}{candidate.hostname || candidate.candidate_id}</small>
    </span>
    <span className="enrollment-row__state">
      <CandidateStatePill state={candidate.registration_state} addressChanged={hasAddressChange(candidate)} />
      <small>{[showRuntime && formatRuntimeModeLabel(candidate.runtime_mode), slotHint].filter(Boolean).join(' · ')}</small>
    </span>
  </button>;
}

function FleetEnrollmentPage({ runtimeMode }) {
  const { user, role, authRequired, apiAuthEnabled } = useAuth();
  const scope = JSON.stringify([buildGcsUrl(GCS_ROUTE_KEYS.fleetCandidates), user?.username || user?.id || 'local']);
  return <EnrollmentQueue key={scope} scope={scope} runtimeMode={runtimeMode} canManageConnections={!authRequired || role === 'admin'}
    allowCredentialChange={apiAuthEnabled} />;
}

function EnrollmentQueue({ scope, runtimeMode, canManageConnections, allowCredentialChange }) {
  const decisions = useEnrollmentDecisions(scope);
  const inspector = useRef(null);
  const queue = useRef(null);
  const [searchParams, setSearchParams] = useSearchParams();
  const [refreshTick, setRefreshTick] = useState(0);
  const [searchQuery, setSearchQuery] = useState('');
  const [stateFilter, setStateFilter] = useState('active');
  const [runtimeFilter, setRuntimeFilter] = useState('current');
  const [selectedCandidateId, setSelectedCandidateId] = useState(null);
  const [dialogMode, setDialogMode] = useState(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [aircraftReview, setAircraftReview] = useState(null);
  const [dialogState, setDialogState] = useState({});
  const [dialogError, setDialogError] = useState(null);
  const [mutationNotice, setMutationNotice] = useState(null);
  const [busy, setBusy] = useState(false);

  const requestedCandidateId = searchParams.get('candidate');
  const requestedAircraft = normalizeComparableId(searchParams.get('aircraft'));
  const requestedReplaceTarget = normalizeComparableId(searchParams.get('replace'));

  const candidateEndpoint = useMemo(
    () => `${GCS_ROUTE_KEYS.fleetCandidates}?include_inactive=true&runtime_mode=${encodeURIComponent(runtimeFilter)}&_=${refreshTick}`,
    [refreshTick, runtimeFilter]
  );
  const { data: candidateResponse, loading: candidateLoading, error: candidateError } = useFetch(candidateEndpoint, 5000);
  const { data: fleetConfigResponse, error: fleetConfigError, loading: readingFleet, refresh: refreshFleet } = useFetch(GCS_ROUTE_KEYS.fleetConfig, 10000);

  const configData = useMemo(() => (
    Array.isArray(fleetConfigResponse) ? normalizeDroneConfigData(fleetConfigResponse) : []
  ), [fleetConfigResponse]);

  const allCandidates = useMemo(() => {
    const names = new Map(configData.map(row => [normalizeComparableId(row.hw_id), row.callsign]));
    const candidates = Array.isArray(candidateResponse?.candidates) ? candidateResponse.candidates : [];
    return candidates.map(row => ({
      ...row, menuKey: enrollmentIdentity(row),
      callsign: row.callsign || ((!runtimeMode || row.runtime_mode === runtimeMode) && names.get(normalizeComparableId(row.hw_id))) || '',
    }));
  }, [candidateResponse, configData, runtimeMode]);

  const filteredCandidates = useMemo(() => {
    const normalizedQuery = searchQuery.trim().toLowerCase();
    return allCandidates
      .filter(candidate => requestedAircraft ? normalizeComparableId(candidate.hw_id) === requestedAircraft
        : filterCandidateByState(candidate, stateFilter))
      .filter((candidate) => !normalizedQuery || buildCandidateSearchBlob(candidate).includes(normalizedQuery))
      .sort((left, right) => {
        const stateOrder = {
          conflict: 0,
          pending_operator_review: 1,
          accepted: 2,
          ignored: 3,
          rejected: 4,
          superseded: 5,
        };
        const stateDelta = (stateOrder[left.registration_state] ?? 99) - (stateOrder[right.registration_state] ?? 99);
        if (stateDelta !== 0) {
          return stateDelta;
        }
        return compareMissionIds(left.hw_id, right.hw_id);
      });
  }, [allCandidates, requestedAircraft, searchQuery, stateFilter]);

  useEffect(() => {
    if (!requestedAircraft && requestedCandidateId && allCandidates.some((candidate) => candidate.candidate_id === requestedCandidateId)) {
      setSelectedCandidateId(requestedCandidateId);
      return;
    }

    if (selectedCandidateId && filteredCandidates.some((candidate) => candidate.candidate_id === selectedCandidateId)) {
      return;
    }

    setSelectedCandidateId(filteredCandidates[0]?.candidate_id || null);
  }, [allCandidates, filteredCandidates, requestedAircraft, requestedCandidateId, selectedCandidateId]);

  const selectedCandidate = useMemo(
    () => (requestedAircraft ? filteredCandidates : allCandidates).find(candidate => candidate.candidate_id === selectedCandidateId) || null,
    [allCandidates, filteredCandidates, requestedAircraft, selectedCandidateId]
  );

  const projectEndpoint = selectedCandidate && enrollmentDefinitionPath(selectedCandidate.candidate_id) + '?refresh=' + refreshTick;
  const { data: definitionReview, loading: readingDefinition, error: definitionError } = useFetch(projectEndpoint);
  const reviewed = definitionReview?.candidate_id === selectedCandidate?.candidate_id ? definitionReview : null;
  const planned = reviewed?.definition;
  const accepted = selectedCandidate?.registration_state === 'accepted';
  const canReviewConnections = accepted && canManageConnections && candidateResponse?.decision_replay_supported
    && selectedCandidate.node_uuid && selectedCandidate.hw_id
    && (!runtimeMode || selectedCandidate.runtime_mode === runtimeMode);
  const showingAircraftReview = aircraftReview && canReviewConnections
    && aircraftReview.candidateId === selectedCandidate.candidate_id && aircraftReview.nodeUuid === selectedCandidate.node_uuid
    && aircraftReview.hwId === selectedCandidate.hw_id && aircraftReview.runtimeMode === selectedCandidate.runtime_mode;
  useEffect(() => {
    if (aircraftReview && !showingAircraftReview) setAircraftReview(null);
  }, [aircraftReview, showingAircraftReview]);
  const { data: heartbeatData, error: heartbeatError, refresh: refreshHeartbeats } = useFetch(accepted ? GCS_ROUTE_KEYS.fleetHeartbeats : null);
  const aircraftHeartbeat = heartbeatData?.heartbeats?.find(row => String(row.hw_id) === String(selectedCandidate?.hw_id));
  const configurationEvidence = configurationEvidenceFromHeartbeat(aircraftHeartbeat, selectedCandidate);
  const configurationCurrent = !heartbeatError && aircraftHeartbeat?.presence?.heartbeat_recent === true;
  function openAircraftReview(kind) {
    setAircraftReview({ kind, candidateId: selectedCandidate.candidate_id, nodeUuid: selectedCandidate.node_uuid,
      hwId: selectedCandidate.hw_id, runtimeMode: selectedCandidate.runtime_mode });
  }
  function refreshAircraftReview() {
    refreshFleet?.();
    refreshHeartbeats?.();
    setRefreshTick(value => value + 1);
  }

  const matchingConfiguredDrone = useMemo(() => (
    selectedCandidate
      ? configData.find((drone) => normalizeComparableId(drone.hw_id) === normalizeComparableId(selectedCandidate.hw_id)) || null
      : null
  ), [configData, selectedCandidate]);

  const replacementTargetDrone = useMemo(() => (
    requestedReplaceTarget
      ? configData.find((drone) => normalizeComparableId(drone.hw_id) === requestedReplaceTarget) || null
      : null
  ), [configData, requestedReplaceTarget]);

  const candidateCounts = useMemo(() => {
    const counts = {
      active: 0,
      pending_operator_review: 0,
      conflict: 0,
      accepted: 0,
      ignored: 0,
      rejected: 0,
      superseded: 0,
    };
    allCandidates.forEach((candidate) => {
      if (needsReview(candidate)) {
        counts.active += 1;
      }
      counts[candidate.registration_state] = (counts[candidate.registration_state] || 0) + 1;
    });
    return counts;
  }, [allCandidates]);

  const openDialog = (mode) => {
    if (!selectedCandidate) {
      return;
    }

    const target = mode === 'replace' ? replacementTargetDrone : mode === 'recover' ? matchingConfiguredDrone : null;
    const props = getAddressProps(mode, target);
    const { configuredIp: configured, reportedIp: reported } = props;
    const sameAsSaved = observed.filter(entry => entry.ip === canonicalHost(configured));
    const singleAddress = new Set(observed.map(entry => entry.ip)).size === 1;
    const preferred = singleAddress && (!configured || sameAsSaved.length) ? observed[0]
      : sameAsSaved.length === 1 ? sameAsSaved[0] : null;
    const suggested = preferred && !resolveAddressChoice({ ...props, value: { choice: preferred.id } }).error;
    const choice = suggested ? preferred.id : supportsEndpointObservation ? ''
      : reported && (!configured || configured === reported) ? 'reported' : configured && !reported ? 'gcs' : '';
    const address = {
      candidateIdentity, choice, custom: '',
      reviewed: choice === 'reported' ? reported : configured || '',
      suggested: !!suggested,
      suggestedChoice: suggested ? choice : '',
    };
    if (mode === 'accept') {
      setDialogState({
        callsign: planned?.callsign || '',
        pos_id: initialEnrollmentPosition(selectedCandidate, planned, configData),
        address,
        serial_port: planned?.serial_port || '',
        baudrate: planned?.baudrate ?? 0,
        color: '',
        notes: '',
        projectReview: reviewed?.review,
      });
    } else if (mode === 'replace') {
      setDialogState({
        target_hw_id: requestedReplaceTarget || '',
        address,
        serial_port: '',
        baudrate: '',
        notes: '',
        projectReview: reviewed?.review,
      });
    } else if (mode === 'recover') {
      setDialogState({
        address,
        addressOnly: accepted,
        previousAddress: matchingConfiguredDrone?.ip,
        serial_port: matchingConfiguredDrone?.serial_port ?? '',
        baudrate: matchingConfiguredDrone?.baudrate ?? '',
        notes: '',
        projectReview: reviewed?.review,
      });
    } else {
      setDialogState({ reason: '', candidateIdentity });
    }

    setDialogError(null);
    setDialogMode(mode);
  };

  const closeDialog = () => {
    if (busy) {
      return;
    }
    setDialogMode(null);
    setDialogState({});
  };

  const updateDialogState = (field, value) => {
    setDialogState((current) => ({ ...current, [field]: value }));
  };

  const normalizeOptionalString = (value) => {
    const normalized = typeof value === 'string' ? value.trim() : value;
    return normalized === '' ? undefined : normalized;
  };

  const normalizeOptionalInteger = (value) => {
    if (value === '' || value === null || value === undefined) {
      return undefined;
    }
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : undefined;
  };

  const addressTarget = dialogMode === 'recover' ? matchingConfiguredDrone : dialogMode === 'replace'
    ? configData.find(row => String(row.hw_id) === String(dialogState.target_hw_id)) : null;
  const candidateIdentity = enrollmentIdentity(selectedCandidate);
  const reviewChanged = dialogMode && (dialogState.address?.candidateIdentity || dialogState.candidateIdentity) !== candidateIdentity;
  useEffect(() => {
    if (!busy && reviewChanged) {
      setDialogMode(null);
      setMutationNotice({ tone: 'warning', title: 'Candidate changed', detail: 'Review the aircraft again.' });
    }
  }, [busy, reviewChanged]);
  const endpointReport = selectedCandidate?.endpoint_report;
  const interfaces = endpointReport?.addresses || [];
  const observed = interfaces.map(entry => {
    const network = entry.network === 'vpn' ? 'VPN' : 'LAN';
    const label = network + ' · ' + entry.interface;
    const needsInterface = interfaces.some(other => other.network === entry.network && other.interface !== entry.interface);
    return { ...entry, id: 'observed:' + entry.interface + ':' + entry.ip, label, displayLabel: needsInterface ? label : network };
  });
  const supportsEndpointObservation = selectedCandidate?.endpoint_observation_supported;
  const addressDraft = dialogState.address;
  const addressOnly = dialogMode === 'recover' && dialogState.addressOnly;
  const getAddressProps = (mode, target) => ({
    configuredIp: target?.ip || (mode === 'accept' ? planned?.ip : '') || '',
    reportedIp: supportsEndpointObservation ? '' : selectedCandidate?.primary_control_ip || '',
    observed,
    showUnavailable: !supportsEndpointObservation,
    occupied: [
      ...configData.filter(row => row !== target).map(row => ({ id: 'H' + row.hw_id, ip: row.ip })),
      ...Object.entries(selectedCandidate?.endpoint_conflicts || {}).map(([ip, id]) => ({ id, ip })),
    ],
  });
  const addressProps = getAddressProps(dialogMode, addressTarget);
  const observationChanged = addressDraft?.choice.startsWith('observed:') &&
    !observed.some(entry => entry.id === addressDraft.choice);
  const sourceChanged = addressDraft && (
    (addressDraft.choice === 'gcs' && addressDraft.reviewed !== addressProps.configuredIp) ||
    (addressDraft.choice === 'reported' && addressDraft.reviewed !== addressProps.reportedIp) ||
    (addressDraft.choice && addressDraft.choice === addressDraft.suggestedChoice &&
      addressDraft.reviewed !== addressProps.configuredIp) ||
    observationChanged);
  useEffect(() => {
    if (sourceChanged) {
      setDialogState(current => current.address === addressDraft
        ? { ...current, address: { ...addressDraft, choice: '', observationChanged } } : current);
    }
  }, [addressDraft, observationChanged, sourceChanged]);
  const reviewValue = sourceChanged ? { ...addressDraft, choice: '' } : addressDraft;
  const resolved = reviewValue ? resolveAddressChoice({ ...addressProps, value: reviewValue }) : {};
  const addressInvalid = !!addressDraft && (!!resolved.error || addressDraft.candidateIdentity !== candidateIdentity ||
    (dialogMode === 'replace' && !addressTarget) ||
    (addressOnly && (!hasAddressChange(selectedCandidate) ||
      addressTarget?.ip !== dialogState.previousAddress)));
  const keepAddress = addressOnly && resolved.address && canonicalHost(resolved.address) === canonicalHost(addressTarget?.ip);
  const addressChoices = addressDraft && <>
    {(observationChanged || addressDraft.observationChanged) &&
      <p role="status">The selected interface address is no longer current. Choose an address again.</p>}
    <AddressChoice {...addressProps} value={reviewValue} busy={busy}
      onChange={(choice, reviewed, error, custom) => updateDialogState('address', {
        ...addressDraft, choice, reviewed, custom, observationChanged: false, suggestedChoice: '',
      })} />
  </>;

  const matchingAddress = addressProps.reportedIp &&
    (!addressProps.configuredIp || addressProps.configuredIp === addressProps.reportedIp);
  const addressConflict = observed.some(entry => resolveAddressChoice({ ...addressProps, value: { choice: entry.id } }).error);
  const compactAddress = (matchingAddress || (addressDraft?.suggested && !addressConflict)) &&
    (reviewValue?.choice === 'custom' || !addressInvalid);
  const addressField = compactAddress ? (
    <details className="fleet-enrollment-route">
      <summary><span>Control address · Change</span><code>{resolved.address}</code></summary>
      {addressChoices}
    </details>
  ) : addressChoices;

  const pendingHere = decisions.pending.find(attempt => attempt.candidateId === selectedCandidateId);
  const stationRow = matchingConfiguredDrone || null;
  const saveEnrollment = (action, id, payload, review) => {
    if (candidateResponse?.decision_replay_supported) {
      return decisions.start(action, selectedCandidate, payload, review, stationRow);
    }
    const submit = action === 'accept' ? acceptFleetCandidate : recoverFleetCandidate;
    return submit(id, payload, review);
  };

  async function verifyAttempt(attempt, retry) {
    if (busy) return;
    setBusy(true);
    setMutationNotice(null);
    try {
      if (retry) {
        const result = await decisions.send(attempt);
        if (result) setMutationNotice(buildMutationNotice(result.data));
      } else {
        const receipt = await decisions.check(attempt);
        if (!receipt) {
          refreshFleet?.();
          return;
        }
        setMutationNotice({ tone: receipt.warnings?.length ? 'warning' : 'success', warnings: receipt.warnings,
          title: formatDroneLabel(attempt.hw) + ' · Enrollment recorded' });
        setStateFilter('all');
        const next = new URLSearchParams(searchParams);
        next.set('candidate', attempt.candidateId);
        setSearchParams(next, { replace: true });
      }
    } catch (error) {
      const detail = error.response?.data?.detail;
      setMutationNotice({ tone: 'warning', title: 'Review enrollment',
        detail: typeof detail === 'string' ? detail : error.message });
    } finally {
      setRefreshTick(value => value + 1);
      setBusy(false);
    }
  }

  const handleMutation = async () => {
    if (!selectedCandidate || !dialogMode || reviewChanged || addressInvalid || busy
      || (dialogMode === 'accept' && !isPositiveIntegerId(dialogState.pos_id))) {
      return;
    }

    if (keepAddress) {
      closeDialog();
      return;
    }
    setBusy(true);
    setDialogError(null);
    setMutationNotice(null);

    try {
      let response;
      const endpointReview = resolved.observation ? {
        node_uuid: endpointReport.node_uuid, hw_id: endpointReport.hw_id,
        runtime_mode: endpointReport.runtime_mode, interface: resolved.observation.interface,
      } : undefined;

      if (dialogMode === 'accept') {
        response = await saveEnrollment('accept',
          selectedCandidate.candidate_id,
          {
            pos_id: Number(dialogState.pos_id),
            ...(dialogState.callsign?.trim() && { callsign: dialogState.callsign.trim() }),
            ip: resolved.address,
            ...(endpointReview && { endpoint_review: endpointReview }),
            serial_port: dialogState.serial_port || '',
            baudrate: Number(dialogState.baudrate || 0),
            color: normalizeOptionalString(dialogState.color),
            notes: normalizeOptionalString(dialogState.notes),
          },
          dialogState.projectReview,
        );
      } else if (dialogMode === 'replace') {
        response = await replaceFleetCandidate(
          selectedCandidate.candidate_id,
          {
            target_hw_id: Number(dialogState.target_hw_id),
            ip: resolved.address,
            ...(endpointReview && { endpoint_review: endpointReview }),
            serial_port: normalizeOptionalString(dialogState.serial_port),
            baudrate: normalizeOptionalInteger(dialogState.baudrate),
            notes: normalizeOptionalString(dialogState.notes),
          },
          dialogState.projectReview,
        );
      } else if (addressOnly) {
        response = await saveEnrollment('recover', selectedCandidate.candidate_id,
          { ip: resolved.address, ...(endpointReview && { endpoint_review: endpointReview }) });
      } else if (dialogMode === 'recover') {
        response = await saveEnrollment('recover',
          selectedCandidate.candidate_id,
          {
            ip: resolved.address,
            ...(endpointReview && { endpoint_review: endpointReview }),
            serial_port: normalizeOptionalString(dialogState.serial_port),
            baudrate: normalizeOptionalInteger(dialogState.baudrate),
            notes: normalizeOptionalString(dialogState.notes),
          },
          dialogState.projectReview,
        );
      } else if (dialogMode === 'ignore') {
        response = await ignoreFleetCandidate(selectedCandidate.candidate_id, {
          reason: normalizeOptionalString(dialogState.reason),
        });
      } else {
        response = await rejectFleetCandidate(selectedCandidate.candidate_id, {
          reason: normalizeOptionalString(dialogState.reason),
        });
      }

      if (!response) {
        setDialogMode(null);
        setRefreshTick(value => value + 1);
        return;
      }
      const responseData = response.data;
      const notice = buildMutationNotice(responseData);
      setMutationNotice(addressOnly ? { ...notice, title: 'Address saved' } : notice);
      if (addressOnly) refreshFleet?.();
      setRefreshTick((value) => value + 1);
      setDialogMode(null);
      setDialogState({});
      if (['accept','replace','recover'].includes(dialogMode)) {
        setStateFilter('accepted');
        const next = new URLSearchParams(searchParams);
        next.set('candidate', selectedCandidate.candidate_id);
        next.delete('replace');
        setSearchParams(next, {replace: true});
      } else if (requestedReplaceTarget) {
        const nextParams = new URLSearchParams(searchParams);
        nextParams.delete('replace');
        setSearchParams(nextParams, { replace: true });
      }
    } catch (error) {
      const detail = error?.response?.data?.detail;
      const uncertain = !error.response || error.response.status === 408 || error.response.status >= 500;
      if (uncertain) {
        setMutationNotice({ tone: 'warning', title: 'Save unconfirmed', detail: 'Refresh Enrollment to check the aircraft.' });
        setDialogMode(null);
      } else {
        setDialogError(typeof detail === 'string' ? detail : 'Review the aircraft settings and try again.');
      }
    } finally {
      setBusy(false);
    }
  };

  const finishLink = async () => {
    if (!reviewed?.review || busy) return;
    setBusy(true);
    try {
      await finishEnrollmentDefinition(selectedCandidate.candidate_id, reviewed.review);
      setMutationNotice({tone: 'success', title: 'Aircraft definition saved'});
    } catch (error) {
      setMutationNotice({tone: 'warning', title: 'Review Mission Config',
        detail: error.response?.data?.detail || 'The aircraft definition could not be saved.'});
    } finally {
      setRefreshTick(value => value + 1);
      setBusy(false);
    }
  };

  const canAcceptAsNew = selectedCandidate
    && normalizeComparableId(selectedCandidate.hw_id)
    && !matchingConfiguredDrone;
  const canRecoverExisting = Boolean(selectedCandidate && matchingConfiguredDrone);
  const canReplaceExisting = Boolean(selectedCandidate && configData.length > 0 && !matchingConfiguredDrone);

  function inspect(candidate, openReview = true) {
    setSelectedCandidateId(candidate.candidate_id);
    if (!openReview && !requestedCandidateId) return;
    const next = new URLSearchParams(searchParams);
    next.set('candidate', candidate.candidate_id);
    setSearchParams(next, { replace: !openReview });
    if (openReview && window.matchMedia?.('(max-width: 760px)').matches) {
      requestAnimationFrame(() => inspector.current?.focus());
    }
  }

  function candidateActions(candidate) {
    const items = [{ label: 'Review aircraft', icon: FaInfoCircle, onSelect: () => inspect(candidate) }];
    if (candidate.menuKey !== candidateIdentity || busy || pendingHere) return items;
    if (accepted) {
      if (hasAddressChange(candidate) && matchingConfiguredDrone) {
        items.push({ label: 'Review address', icon: FaNetworkWired, onSelect: () => openDialog('recover') });
      }
      if (canReviewConnections) {
        items.push({ label: 'Manage addresses', icon: FaNetworkWired, onSelect: () => openAircraftReview('connections') });
      }
      if (stationMode && candidate.runtime_mode === stationMode) items.push(flightControls(candidate.hw_id));
    } else if (ACTIVE_STATE_SET.has(candidate.registration_state)) {
      items.push(
        canRecoverExisting
          ? { label: 'Recover aircraft', icon: FaRedoAlt, onSelect: () => openDialog('recover') }
          : { label: planned ? 'Link aircraft' : 'Enroll aircraft', icon: FaPlus, disabled: !canAcceptAsNew || readingDefinition,
            onSelect: () => openDialog('accept') },
        canReplaceExisting && { label: 'Replace existing slot', icon: FaArrowRight, onSelect: () => openDialog('replace') },
        { label: 'Ignore for now', icon: FaPauseCircle, onSelect: () => openDialog('ignore') },
        { label: 'Reject candidate', icon: FaBan, onSelect: () => openDialog('reject') },
      );
    }
    return items;
  }

  const pageStatusTone = candidateCounts.conflict > 0
    ? 'warning'
    : candidateCounts.active > 0
      ? 'info'
      : 'success';
  const stationMode = runtimeMode || (runtimeFilter === 'current' ? candidateResponse?.runtime_mode_filter : null);

  return (
    <PageShell
      className="fleet-enrollment-page"
      title="Enrollment"
      icon={<FaSatelliteDish />}
      docsRoute="/fleet-enrollment"
      status={<StatusBadge tone={candidateError || !candidateResponse ? 'muted' : pageStatusTone}>{candidateError || !candidateResponse ? 'Queue unknown' : candidateCounts.active + ' active'}</StatusBadge>}
      actions={(
        <PageActionBar
          primary={[
            stationMode === 'sitl' && <Link key="create" className="operator-button operator-button--ghost" to="/sitl-control">
              <FaPlus aria-hidden="true" /> Create simulator
            </Link>,
            <ActionIconButton key="refresh" icon={<FaSyncAlt />}
              phase={candidateLoading ? 'checking' : 'idle'} label="Refresh enrollment queue"
              onClick={() => setRefreshTick((value) => value + 1)}
            >
              Refresh
            </ActionIconButton>,
          ]}
          secondary={<>
            <ActionIconButton icon={<FaHistory />} label="Enrollment history" onClick={() => setHistoryOpen(true)}>History</ActionIconButton>
            <Link className="operator-button operator-button--ghost" to={requestedAircraft ? "/mission-config?drone=" + requestedAircraft : "/mission-config"}>
              Mission Config
            </Link>
          </>}
        />
      )}
    >
      {historyOpen && <EnrollmentHistory runtimeMode={runtimeFilter} onClose={() => setHistoryOpen(false)} />}
      {stationMode === 'real' && <CompanionSetup />}
      {requestedReplaceTarget && replacementTargetDrone ? (
        <OperatorNotice
          tone="info"
          title={`Replace ${formatDroneLabel(replacementTargetDrone.hw_id)}`}
          icon={<FaArrowRight />}
        >
          <span>
            Select the replacement aircraft for {formatShowSlotLabel(replacementTargetDrone.pos_id)}.
          </span>
        </OperatorNotice>
      ) : null}

      <EnrollmentNotice notice={mutationNotice} />
      {decisions.pending.filter(attempt => !(busy && dialogMode && attempt.candidateId === selectedCandidateId)).map(attempt => {
        const id = attempt.payload.request_id;
        const absent = decisions.missing === id;
        const canRetry = absent && selectedCandidateId === attempt.candidateId && !candidateError
          && Array.isArray(fleetConfigResponse) && !fleetConfigError && !readingFleet
          && !candidateLoading && candidateResponse?.decision_replay_supported && !readingDefinition && (!attempt.review || !definitionError)
          && selectedCandidate?.node_uuid === attempt.node && selectedCandidate?.hw_id === attempt.hw
          && selectedCandidate?.runtime_mode === attempt.mode && ACTIVE_STATE_SET.has(selectedCandidate.registration_state)
          && reviewed?.review === attempt.review && JSON.stringify(stationRow) === JSON.stringify(attempt.stationRow);
        return <div className="fleet-enrollment-receipt" key={id} role="status">
          <FaExclamationTriangle aria-hidden="true" />
          <strong>{formatDroneLabel(attempt.hw)} · {absent ? 'Save not recorded' : 'Save unconfirmed'}</strong>
          {canRetry && <ActionButton pendingLabel="Retrying…" className="operator-button" disabled={busy}
            onClick={() => verifyAttempt(attempt, true)}>Retry save</ActionButton>}
          {absent ? <button type="button" className="operator-button" disabled={busy} onClick={() => {
            decisions.forget(id);
            const next = new URLSearchParams(searchParams);
            next.set('candidate', attempt.candidateId);
            setSearchParams(next, { replace: true });
            setRefreshTick(value => value + 1);
          }}>Review aircraft</button> : <ActionButton pendingLabel="Checking…" className="operator-button" disabled={busy}
            onClick={() => verifyAttempt(attempt, false)}>Check save</ActionButton>}
        </div>;
      })}


      <div className={'fleet-enrollment-layout' + (selectedCandidate && (requestedCandidateId || requestedAircraft) ? ' has-open-review' : '')}>
        <section className="fleet-enrollment-list" ref={queue} aria-label="Fleet candidates">
          <header className="enrollment-list-title"><FaSatelliteDish aria-hidden="true" /><h2>Detected aircraft</h2></header>
      {!requestedAircraft && <section className="fleet-enrollment-toolbar" aria-label="Fleet enrollment filters">
        <label className="enrollment-search"><FaSearch aria-hidden="true" /><input type="search" aria-label="Search aircraft" value={searchQuery}
          onChange={event => setSearchQuery(event.target.value)} placeholder="Find aircraft" /></label>
        <details className="fleet-enrollment-filters">
          <summary><FaSlidersH aria-hidden="true" /> Filters{stateFilter !== 'active' && ' · ' + (stateFilter === 'all' ? 'All aircraft' : formatCandidateStateLabel(stateFilter))}
            {runtimeFilter !== 'current' && ' · ' + (runtimeFilter === 'all' ? 'All modes' : formatRuntimeModeLabel(runtimeFilter))}</summary>
          <div className="fleet-enrollment-filter-fields">
            <label className="fleet-enrollment-toolbar__filter">
              <span>Filter</span>
              <select value={stateFilter} onChange={(event) => setStateFilter(event.target.value)}>
                <option value="active">Active review queue</option>
                <option value="pending_operator_review">Pending only</option>
                <option value="conflict">Conflicts only</option>
                <option value="accepted">Accepted only</option>
                <option value="ignored">Ignored only</option>
                <option value="rejected">Rejected only</option>
                <option value="all">All candidates</option>
              </select>
            </label>
            <label className="fleet-enrollment-toolbar__filter">
              <span>Runtime</span>
              <select value={runtimeFilter} onChange={(event) => setRuntimeFilter(event.target.value)}>
                <option value="current">Current mode</option>
                <option value="real">REAL only</option>
                <option value="sitl">SITL only</option>
                <option value="all">All modes</option>
              </select>
            </label>
          </div>
        </details>
      </section>}
          {candidateLoading ? (
            <EmptyState title="Checking for aircraft" />
          ) : candidateError ? (
            <EmptyState
              title="Candidate state unavailable"
              detail="Refresh to check again."
              className="fleet-enrollment-empty-state--danger"
            />
          ) : filteredCandidates.length === 0 ? (
            <EmptyState icon={<EnrollmentAircraftMark />} title={requestedAircraft ? "Waiting for " + formatDroneLabel(requestedAircraft) : (searchQuery || stateFilter !== 'active') ? "No matching aircraft" : "No aircraft awaiting review"} detail={requestedAircraft || searchQuery || stateFilter !== 'active' ? undefined : "Only new aircraft appear here. See Fleet Ops for enrolled aircraft."} />
          ) : (
            <AircraftMenuProvider rowMenus members={filteredCandidates} keyFor={enrollmentIdentity} scope={runtimeFilter}
              onOpen={candidate => inspect(candidate, false)}>
              {filteredCandidates.map((candidate) => {
                const isSelected = candidate.candidate_id === selectedCandidateId;
                const slotHint = candidate.reported_pos_id
                  ? `${formatShowSlotLabel(candidate.reported_pos_id)}`
                  : candidate.detected_pos_id
                    ? `${formatShowSlotLabel(candidate.detected_pos_id)}`
                    : '';

                return (
                  <div key={candidate.menuKey} className={'enrollment-item' + (isSelected ? ' is-selected' : '')}>
                    <EnrollmentAircraftRow candidate={candidate} selected={isSelected} onInspect={() => inspect(candidate)}
                      slotHint={slotHint} showRuntime={runtimeFilter === 'all'} />
                    <AircraftActions id={candidate.menuKey} items={candidateActions(candidate)} />
                  </div>
                );
              })}
            </AircraftMenuProvider>
          )}
        </section>

        {selectedCandidate && <aside ref={inspector} tabIndex={-1} className="fleet-enrollment-inspector" aria-label="Candidate review inspector">
          <>
              {!requestedAircraft && <button type="button" className="enrollment-back operator-button" onClick={() => {
                const next = new URLSearchParams(searchParams);
                next.delete('candidate');
                setSearchParams(next, { replace: true });
                requestAnimationFrame(() => queue.current?.querySelector('[aria-pressed="true"]')?.focus());
              }}><FaArrowLeft aria-hidden="true" /> Aircraft list</button>}
              <EnrollmentPairing candidate={selectedCandidate} definition={planned} stationRow={matchingConfiguredDrone}
                status={<CandidateStatePill state={selectedCandidate.registration_state} addressChanged={hasAddressChange(selectedCandidate)} />}
                contact={formatHeartbeatSummary(selectedCandidate)} />
                  {selectedCandidate.registration_state === 'conflict' && selectedCandidate.conflict_reasons?.length ? (
                    <ul className="fleet-enrollment-conflict-list">
                      {selectedCandidate.conflict_reasons.map((reason) => (
                        <li key={reason}>{formatConflictReason(reason)}</li>
                      ))}
                    </ul>
                  ) : null}

              {selectedCandidate.conflict_reasons?.includes('duplicate_candidate_node_uuid') &&
                <p className="fleet-enrollment-dialog-content__description">If you deliberately changed this board's hardware ID, reject its older pending entry before reviewing the new one.</p>}

              <section className="fleet-enrollment-actions-panel">
                {pendingHere ? null : accepted ? <div className="fleet-enrollment-actions-grid">
                  {hasAddressChange(selectedCandidate) && matchingConfiguredDrone && <button type="button" className="operator-button operator-button--primary" disabled={busy}
                    onClick={() => openDialog('recover')}><FaNetworkWired aria-hidden="true" /> Review address</button>}
                  {reviewed?.state === 'missing' && <ActionButton pendingLabel="Saving…" className={hasAddressChange(selectedCandidate) ? 'operator-button' : 'operator-button operator-button--primary'} disabled={busy} onClick={finishLink}>
                    Save aircraft definition
                  </ActionButton>}
                  {canReviewConnections && <button type="button" className="operator-button" disabled={busy}
                    onClick={() => openAircraftReview('connections')}>
                    <FaNetworkWired aria-hidden="true" /> Manage addresses
                  </button>}
                  <Link className="operator-button" to={'/mission-config?drone=' + selectedCandidate.hw_id}>Mission Config</Link>
                </div> : ACTIVE_STATE_SET.has(selectedCandidate.registration_state) && <>
                {definitionError && <p role="status">Project definition unavailable. Enrollment can still be saved on this station.</p>}
                <div className="fleet-enrollment-controls">
                  {canRecoverExisting ? <button type="button" className="operator-button operator-button--primary" onClick={() => openDialog('recover')}>
                    <FaRedoAlt aria-hidden="true" /> Recover aircraft
                  </button> : <button type="button" className="operator-button operator-button--primary" disabled={!canAcceptAsNew || readingDefinition} onClick={() => openDialog('accept')}>
                    <FaPlus aria-hidden="true" /> {planned ? 'Link aircraft' : 'Enroll aircraft'}
                  </button>}
                  <details className="fleet-enrollment-details" open={requestedReplaceTarget ? true : undefined}>
                    <summary>More actions</summary>
                    <div className="fleet-enrollment-secondary">
                      {canReplaceExisting && <button type="button" className="operator-button" onClick={() => openDialog('replace')}>
                        <FaArrowRight aria-hidden="true" /> Replace existing slot
                      </button>}
                      <button type="button" className="operator-button" onClick={() => openDialog('ignore')}>
                        <FaPauseCircle aria-hidden="true" /> Ignore for now
                      </button>
                      <button type="button" className="operator-button" onClick={() => openDialog('reject')}>
                        <FaBan aria-hidden="true" /> Reject candidate
                      </button>
                    </div>
                  </details>
                </div></>}
              </section>
              {accepted && (configurationEvidence || canReviewConnections) &&
                <AircraftConfigurationStatus evidence={configurationEvidence} current={configurationCurrent}
                  onRecover={canReviewConnections && !busy && !pendingHere ? () => openAircraftReview('recovery') : undefined} />}
              <details className="fleet-enrollment-details">
                <summary>Identification &amp; network</summary>
                <div className="fleet-enrollment-inspector__grid">
                <section className="fleet-enrollment-panel">
                  <h3>Identity</h3>
                  <dl>
                    <div><dt>Candidate ID</dt><dd>{selectedCandidate.candidate_id}</dd></div>
                    <div><dt>Runtime</dt><dd>{formatRuntimeModeLabel(selectedCandidate.runtime_mode)}</dd></div>
                    <div><dt>Node UUID</dt><dd>{selectedCandidate.node_uuid || '—'}</dd></div>
                    <div><dt>Hardware ID</dt><dd>{selectedCandidate.hw_id || '—'}</dd></div>
                    <div><dt>Slot hint</dt><dd>{selectedCandidate.reported_pos_id ? formatShowSlotLabel(selectedCandidate.reported_pos_id) : selectedCandidate.detected_pos_id ? `${formatShowSlotLabel(selectedCandidate.detected_pos_id)} detected` : '—'}</dd></div>
                  </dl>
                </section>

                <section className="fleet-enrollment-panel">
                  <h3>Bootstrap / network</h3>
                  <dl>
                    <div><dt>Hostname</dt><dd>{selectedCandidate.hostname || '—'}</dd></div>
                    {(!supportsEndpointObservation || accepted) &&
                      <div><dt>{accepted ? 'Saved control address' : 'Reported control address'}</dt>
                        <dd>{selectedCandidate.primary_control_ip || '—'}</dd></div>}
                    {observed.length > 0 && <div><dt>Observed addresses</dt><dd>
                      {observed.map(entry => <div key={entry.id}>{entry.label} <code>{entry.ip}</code></div>)}
                    </dd></div>}
                    <div><dt>Network mode</dt><dd>{selectedCandidate.network_mode || '—'}</dd></div>
                    <div><dt>Repo / branch</dt><dd>{selectedCandidate.repo_url ? `${selectedCandidate.repo_url} @ ${selectedCandidate.branch || 'unknown'}` : (selectedCandidate.branch || '—')}</dd></div>
                    <div><dt>Bootstrap status</dt><dd>{selectedCandidate.bootstrap_status === 'pending_pixeagle'
                      ? 'Awaiting PixEagle camera setup' : selectedCandidate.bootstrap_status || '—'}</dd></div>
                    <div><dt>MAVLink routing</dt><dd>{selectedCandidate.mavlink_routing_mode || '—'}</dd></div>
                  </dl>
                </section>

                </div>
              </details>
          </>
        </aside>}
      </div>

      {showingAircraftReview && aircraftReview.kind === 'connections' &&
        <AircraftConnectionsDialog {...aircraftReview} onClose={() => setAircraftReview(null)} onSaved={refreshAircraftReview} />}
      {showingAircraftReview && aircraftReview.kind === 'recovery' &&
        <AircraftRecoveryDialog {...aircraftReview} operatorId={scope} allowCredentialChange={allowCredentialChange}
          repairEvidence={configurationCurrent ? configurationEvidence : null}
          onClose={() => setAircraftReview(null)} onSaved={refreshAircraftReview} />}

      <ActionDialog
        isOpen={dialogMode === 'accept'}
        title={(planned ? "Link " : "Enroll ") + formatDroneLabel(selectedCandidate?.hw_id)}
        busy={busy}
        onClose={closeDialog}
        error={dialogError}
        onSubmit={handleMutation}
        confirmDisabled={addressInvalid || !isPositiveIntegerId(dialogState.pos_id)}
        submitLabel={planned ? "Link aircraft" : "Enroll aircraft"}
      >
        <div className="fleet-enrollment-form-grid fleet-enrollment-link-fields">
          <label>
            <span>Callsign (optional)</span>
            <input type="text" maxLength={64} value={dialogState.callsign ?? ''}
              onChange={event => updateDialogState('callsign', event.target.value)} />
          </label>
          <label>
            <span>Position ID</span>
            <input type="number" min="1" disabled={Boolean(planned)} value={dialogState.pos_id ?? ''} onChange={(event) => updateDialogState('pos_id', event.target.value)} />
          </label>
          {addressField}
        </div>
        <details className="fleet-enrollment-details">
          <summary>Connection &amp; notes</summary>
          <div className="fleet-enrollment-form-grid">
          <label>
            <span>Serial port</span>
            <input type="text" value={dialogState.serial_port ?? ''} onChange={(event) => updateDialogState('serial_port', event.target.value)} placeholder="/dev/ttyAMA0 or blank for UDP" />
          </label>
          <label>
            <span>Baudrate</span>
            <input type="number" min="0" value={dialogState.baudrate ?? ''} onChange={(event) => updateDialogState('baudrate', event.target.value)} />
          </label>
          <label>
            <span>UI color</span>
            <input type="text" value={dialogState.color ?? ''} onChange={(event) => updateDialogState('color', event.target.value)} placeholder="Optional marker color" />
          </label>
        </div>
        <label className="fleet-enrollment-form-stack">
          <span>Notes</span>
          <textarea rows="3" value={dialogState.notes ?? ''} onChange={(event) => updateDialogState('notes', event.target.value)} />
        </label>
        </details>
      </ActionDialog>

      <ActionDialog
        isOpen={dialogMode === 'replace'}
        title="Replace existing slot"
        description={formatDroneLabel(selectedCandidate?.hw_id) + " will take the selected slot."}
        busy={busy}
        onClose={closeDialog}
        error={dialogError}
        onSubmit={handleMutation}
        confirmDisabled={addressInvalid}
        submitLabel="Replace slot"
      >
        <label className="fleet-enrollment-form-stack">
          <span>Target fleet member</span>
          <select value={dialogState.target_hw_id ?? ''} onChange={event => {
            const target = event.target.value;
            setDialogState(current => ({
              ...current, target_hw_id: target,
              address: { ...current.address, choice: '', reviewed: '', custom: '', suggested: false, suggestedChoice: '' },
            }));
          }}>
            <option value="">Select the failed slot</option>
            {configData.map((drone) => (
              <option key={drone.hw_id} value={drone.hw_id}>
                {`${formatShowSlotLabel(drone.pos_id)} · ${formatDroneLabel(drone.hw_id)}`}
              </option>
            ))}
          </select>
        </label>
        {addressField}
        <details className="fleet-enrollment-details">
          <summary>Connection &amp; notes</summary>
          <div className="fleet-enrollment-form-grid">
          <label>
            <span>Serial port override</span>
            <input type="text" value={dialogState.serial_port ?? ''} onChange={(event) => updateDialogState('serial_port', event.target.value)} placeholder="Keep target value" />
          </label>
          <label>
            <span>Baudrate override</span>
            <input type="number" min="0" value={dialogState.baudrate ?? ''} onChange={(event) => updateDialogState('baudrate', event.target.value)} placeholder="Keep target value" />
          </label>
        </div>
        <label className="fleet-enrollment-form-stack">
          <span>Notes</span>
          <textarea rows="3" value={dialogState.notes ?? ''} onChange={(event) => updateDialogState('notes', event.target.value)} />
        </label>
        </details>
      </ActionDialog>

      <ActionDialog
        isOpen={dialogMode === 'recover'}
        title={(addressOnly ? 'Address · ' : 'Recover ') + formatDroneLabel(selectedCandidate?.hw_id)}
        description={addressOnly ? undefined : `This board will replace the companion for ${formatDroneLabel(selectedCandidate?.hw_id)} and keep its existing show slot. Reject this candidate if it should not take that aircraft's identity.`}
        busy={busy}
        onClose={closeDialog}
        error={dialogError}
        onSubmit={handleMutation}
        confirmDisabled={addressInvalid}
        submitLabel={keepAddress ? 'Keep address' : addressOnly ? 'Save address' : 'Recover aircraft'}
      >
        {!addressOnly && <div className="fleet-enrollment-guidance fleet-enrollment-guidance--subtle">
          <FaRedoAlt />
          <div>
            <strong>Keeping {matchingConfiguredDrone ? `${formatShowSlotLabel(matchingConfiguredDrone.pos_id)} · ${formatDroneLabel(matchingConfiguredDrone.hw_id)}` : formatDroneLabel(selectedCandidate?.hw_id)}</strong>
          </div>
        </div>}
        {addressField}
        {!addressOnly && <details className="fleet-enrollment-details">
          <summary>Connection &amp; notes</summary>
          <div className="fleet-enrollment-form-grid">
          <label>
            <span>Serial port</span>
            <input type="text" value={dialogState.serial_port ?? ''} onChange={(event) => updateDialogState('serial_port', event.target.value)} />
          </label>
          <label>
            <span>Baudrate</span>
            <input type="number" min="0" value={dialogState.baudrate ?? ''} onChange={(event) => updateDialogState('baudrate', event.target.value)} />
          </label>
        </div>
        <label className="fleet-enrollment-form-stack">
          <span>Notes</span>
          <textarea rows="3" value={dialogState.notes ?? ''} onChange={(event) => updateDialogState('notes', event.target.value)} />
        </label>
        </details>}
      </ActionDialog>

      <ActionDialog
        isOpen={dialogMode === 'ignore'}
        title="Ignore candidate"
        description={formatDroneLabel(selectedCandidate?.hw_id) + " · Keep " + selectedCandidate?.candidate_id + " in history without changing fleet config."}
        busy={busy}
        onClose={closeDialog}
        error={dialogError}
        onSubmit={handleMutation}
        submitLabel="Ignore candidate"
      >
        <label className="fleet-enrollment-form-stack">
          <span>Reason (optional)</span>
          <textarea rows="3" value={dialogState.reason ?? ''} onChange={(event) => updateDialogState('reason', event.target.value)} />
        </label>
      </ActionDialog>

      <ActionDialog
        isOpen={dialogMode === 'reject'}
        title="Reject candidate"
        description={formatDroneLabel(selectedCandidate?.hw_id) + " · Reject " + selectedCandidate?.candidate_id + " if it is invalid, duplicated, or outside the managed fleet."}
        busy={busy}
        onClose={closeDialog}
        error={dialogError}
        onSubmit={handleMutation}
        submitLabel="Reject candidate"
        tone="danger"
      >
        <label className="fleet-enrollment-form-stack">
          <span>Reason (optional)</span>
          <textarea rows="3" value={dialogState.reason ?? ''} onChange={(event) => updateDialogState('reason', event.target.value)} />
        </label>
      </ActionDialog>
    </PageShell>
  );
}

export default FleetEnrollmentPage;
