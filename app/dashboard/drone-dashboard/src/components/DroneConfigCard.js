import React, { useState, useEffect, memo } from 'react';
import PropTypes from 'prop-types';
import { AircraftActions, flightControls, useAircraftMenu } from './AircraftMenu';
import DroneGitStatus from './DroneGitStatus';
import InfoHint from './InfoHint';
import LegacyGcsAddress from './missionConfig/LegacyGcsAddress';
import { ConfirmDialog } from './ui';
import { toast } from 'react-toastify';
import {
  FaCheckCircle,
  FaCircle,
  FaChevronRight,
  FaCodeBranch,
  FaEdit,
  FaExchangeAlt,
  FaExclamationCircle,
  FaExclamationTriangle,
  FaInfoCircle,
  FaLink,
  FaPlusCircle,
  FaSave,
  FaSignal,
  FaTimes,
  FaTimesCircle,
  FaTrash,
} from 'react-icons/fa';
import {
  areGitRevisionsEquivalent,
  buildKnownPositionIds,
  formatCompactDroneIdentity,
  formatDroneLabel,
  formatShowSlotLabel,
  findDuplicatePositionAssignment,
  isPositiveIntegerId,
  normalizeComparableId,
  normalizeRuntimeIp,
} from '../utilities/missionIdentityUtils';
import {
  buildMissionConfigFormState,
  coerceMissionCustomFieldValueForEditor,
  createMissionCustomFieldDraft,
  createMissionCustomFieldDraftFromTemplate,
  CUSTOM_FIELD_TEMPLATE_OPTIONS,
  CUSTOM_FIELD_TYPES,
  CUSTOM_FIELD_TYPE_OPTIONS,
  formatMissionCustomFieldValue,
  getMissionConfigCustomFields,
  getMissionCustomFieldTemplate,
  getPromotedMissionConfigField,
  humanizeMissionConfigFieldKey,
  normalizeMissionCustomFieldKey,
  SERIAL_PORT_OPTIONS,
  serializeMissionConfigFormState,
  validateMissionCustomFields,
} from '../utilities/missionConfigFields';
import { buildMissionSlotStatusPresentation, getMissionSlotEvidence } from '../utilities/missionSlotStatus';
import { getPlotThemeColors } from '../utilities/plotThemeColors';
import '../styles/DroneConfigCard.css';

const BAUDRATE_OPTIONS = [
  { value: '0', label: '0 (SITL / no serial)' },
  { value: '9600', label: '9600' },
  { value: '57600', label: '57600 (Standard)' },
  { value: '115200', label: '115200 (High Speed)' },
  { value: '921600', label: '921600 (Very High Speed)' },
];

const HEX_COLOR_PATTERN = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;
const RGB_COLOR_PATTERN = /^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$/i;
const DEFAULT_MARKER_COLOR_FALLBACK = [95, 185, 255];

const toHexColorPair = (value) => Math.max(0, Math.min(255, Number(value) || 0))
  .toString(16)
  .padStart(2, '0');

const buildHexColor = (red, green, blue) => `#${[
  toHexColorPair(red),
  toHexColorPair(green),
  toHexColorPair(blue),
].join('')}`;

const resolveColorInputValue = (candidate, fallback = DEFAULT_MARKER_COLOR_FALLBACK) => {
  const normalized = String(candidate || '').trim();
  const normalizedFallback = Array.isArray(fallback) ? '' : String(fallback || '').trim();
  const colorCandidate = normalized || normalizedFallback;
  if (HEX_COLOR_PATTERN.test(colorCandidate)) {
    return colorCandidate.length === 4
      ? buildHexColor(
        parseInt(`${colorCandidate[1]}${colorCandidate[1]}`, 16),
        parseInt(`${colorCandidate[2]}${colorCandidate[2]}`, 16),
        parseInt(`${colorCandidate[3]}${colorCandidate[3]}`, 16)
      )
      : colorCandidate;
  }

  const rgbMatch = colorCandidate.match(RGB_COLOR_PATTERN);
  if (rgbMatch) {
    return buildHexColor(rgbMatch[1], rgbMatch[2], rgbMatch[3]);
  }

  return buildHexColor(...DEFAULT_MARKER_COLOR_FALLBACK);
};

function normalizeRuntimeModeValue(value) {
  const normalized = String(value || '').trim().toLowerCase();
  if (['real', 'hardware', 'production'].includes(normalized)) {
    return 'real';
  }
  if (['sitl', 'sim', 'simulation', 'simulated'].includes(normalized)) {
    return 'sitl';
  }
  return null;
}

function getCustomFieldValuePreview(field) {
  if (!field) {
    return 'Not set';
  }

  return formatMissionCustomFieldValue(field.value, field.type);
}

/**
 * Read-only view of a drone card: Shows the drone's config data and status.
 */
const DroneReadOnlyView = memo(function DroneReadOnlyView({
  drone,
  gitStatus,
  gcsGitStatus,
  isNew,
  ipMismatch,
  heartbeatData,
  heartbeatStatus,
  heartbeatStatusClass,
  heartbeatAgeSec,
  heartbeatIP,
  networkInfo,
  onEdit,
  onRemove,
  onReplace,
  navigationLocked,
  configPosId,
  assignedPosId,
  autoPosId,
  onAcceptConfigFromAuto,
  onAcceptConfigFromHb,
}) {
  const menu = useAircraftMenu();
  const slotPresentation = buildMissionSlotStatusPresentation(configPosId, assignedPosId, autoPosId);
  const [expanded, setExpanded] = useState(!menu.rowMenus || slotPresentation.tone === 'review');
  const [activeInspector, setActiveInspector] = useState(slotPresentation.tone === 'review' ? 'slot' : null);

  /**
   * Returns the correct heartbeat status icon based on `heartbeatStatus`.
   */
  const getHeartbeatIcon = () => {
    switch (heartbeatStatusClass) {
      case 'online':
        return (
          <FaCircle
            className="status-icon online"
            data-help={`${heartbeatStatus}: drone is actively reporting to the GCS`}
            aria-label={heartbeatStatus}
          />
        );
      case 'stale':
        return (
          <FaExclamationTriangle
            className="status-icon stale"
            data-help={`${heartbeatStatus}: link evidence is delayed and needs operator attention`}
            aria-label={heartbeatStatus}
          />
        );
      case 'offline':
        return (
          <FaTimesCircle
            className="status-icon offline"
            data-help={`${heartbeatStatus}: no recent heartbeat or telemetry evidence`}
            aria-label={heartbeatStatus}
          />
        );
      default:
        return (
          <FaCircle
            className="status-icon no-heartbeat"
            data-help={`${heartbeatStatus}: no heartbeat evidence is available yet`}
            aria-label={heartbeatStatus}
          />
        );
    }
  };

  /**
   * Wi-Fi icon based on a numeric `strength`.
   */
  const getWifiIcon = (strength) => {
    if (strength >= 80) {
      return (
          <FaSignal
            className="wifi-icon strong"
            data-help="Strong Wi-Fi Signal"
            aria-label="Strong Wi-Fi Signal"
          />
      );
    }
    if (strength >= 50) {
      return (
          <FaSignal
            className="wifi-icon medium"
            data-help="Medium Wi-Fi Signal"
            aria-label="Medium Wi-Fi Signal"
          />
      );
    }
    if (strength > 0) {
      return (
          <FaSignal
            className="wifi-icon weak"
            data-help="Weak Wi-Fi Signal"
            aria-label="Weak Wi-Fi Signal"
          />
      );
    }
    return (
      <FaSignal
        className="wifi-icon none"
        data-help="No Wi-Fi Signal"
        aria-label="No Wi-Fi Signal"
      />
    );
  };

  const normalizedHwId = normalizeComparableId(drone.hw_id);
  const canReplace = ['offline', 'unknown'].includes(heartbeatStatusClass) && onReplace;
  const items = [
    { label: 'Aircraft details', icon: FaInfoCircle, onSelect: () => { setExpanded(true); setActiveInspector('slot'); } },
    { label: 'Edit aircraft', icon: FaEdit, onSelect: onEdit },
    { label: 'Enrollment', icon: FaLink, to: '/fleet-enrollment?aircraft=' + encodeURIComponent(normalizedHwId), disabled: navigationLocked },
    canReplace && { label: 'Replace aircraft', icon: FaExchangeAlt, onSelect: onReplace, disabled: navigationLocked },
    flightControls(normalizedHwId, navigationLocked),
    { label: 'Remove aircraft', icon: FaTrash, onSelect: onRemove },
  ];
  const normalizedPosId = normalizeComparableId(drone.pos_id, normalizedHwId);
  const compactIdentity = formatCompactDroneIdentity(normalizedPosId, normalizedHwId, 'Unassigned');
  const isRoleSwap = normalizedHwId !== normalizedPosId;
  const serialPortLabel = drone.serial_port ? drone.serial_port : 'SITL / none';
  const baudrateLabel = drone.baudrate === '0' || drone.baudrate === 0 ? '0 (SITL / no serial)' : (drone.baudrate || '57600');
  const promotedField = getPromotedMissionConfigField(drone);
  const customFieldEntries = getMissionConfigCustomFields(drone);
  const secondaryCustomFieldEntries = promotedField
    ? customFieldEntries.filter((field) => field.key !== promotedField.key)
    : customFieldEntries;
  const visibleCustomFieldEntries = secondaryCustomFieldEntries.slice(0, 3);
  const hiddenCustomFieldCount = Math.max(secondaryCustomFieldEntries.length - visibleCustomFieldEntries.length, 0);
  const normalizedHeartbeatIp = normalizeRuntimeIp(heartbeatIP);
  const wifiSsid = typeof networkInfo?.wifi?.ssid === 'string' ? networkInfo.wifi.ssid.trim() : '';
  const ethernetInterface = typeof networkInfo?.ethernet?.interface === 'string'
    ? networkInfo.ethernet.interface.trim()
    : '';
  const usbModemInterface = typeof networkInfo?.usb_modem?.interface === 'string'
    ? networkInfo.usb_modem.interface.trim()
    : '';
  const cellularInterface = typeof networkInfo?.cellular?.interface === 'string'
    ? networkInfo.cellular.interface.trim()
    : '';
  const primaryLink = networkInfo?.primary_link && typeof networkInfo.primary_link === 'object'
    ? networkInfo.primary_link
    : null;
  const primaryLinkLabel = typeof primaryLink?.label === 'string' ? primaryLink.label.trim() : '';
  const primaryLinkInterface = typeof primaryLink?.interface === 'string' ? primaryLink.interface.trim() : '';
  const primaryLinkName = typeof primaryLink?.ssid === 'string' && primaryLink.ssid.trim()
    ? primaryLink.ssid.trim()
    : typeof primaryLink?.connection_name === 'string' && primaryLink.connection_name.trim()
      ? primaryLink.connection_name.trim()
      : primaryLinkInterface;
  const internetReachable = networkInfo?.internet?.reachable;
  const wifiSignalStrength = Number(networkInfo?.wifi?.signal_strength_percent);
  const hasWifiSignal = Number.isFinite(wifiSignalStrength);
  const hasRuntimeConnectivity = Boolean(wifiSsid || ethernetInterface || usbModemInterface || cellularInterface || primaryLinkInterface || hasWifiSignal);
  const isSitlProfile = !drone.serial_port && ['', '0'].includes(String(drone.baudrate ?? '0'));
  const inferredSitlMode = isSitlProfile && !hasRuntimeConnectivity;
  const declaredRuntimeMode = normalizeRuntimeModeValue(heartbeatStatus !== 'No Heartbeat' ? heartbeatData?.runtime_mode : null);
  const effectiveRuntimeMode = declaredRuntimeMode || (inferredSitlMode ? 'sitl' : 'real');
  const showSimulatedNetworkFallback = effectiveRuntimeMode === 'sitl' && !hasRuntimeConnectivity;
  const trajectorySourceLabel = normalizedPosId
    ? `Source Drone ${normalizedPosId}.csv`
    : 'Source file pending';
  const isGitInSync = typeof gitStatus?.in_sync_with_gcs === 'boolean'
    ? gitStatus.in_sync_with_gcs
    : Boolean(
        gcsGitStatus?.commit
        && gitStatus?.commit
        && areGitRevisionsEquivalent(gitStatus.commit, gcsGitStatus.commit)
      );
  const runtimePathLabel = normalizedHeartbeatIp || drone.ip || 'Pending';
  const runtimeLinkLabel = showSimulatedNetworkFallback
    ? 'SITL / simulated'
    : primaryLinkLabel
      ? `${primaryLinkLabel}${primaryLinkName ? ` ${primaryLinkName}` : ''}`
      : wifiSsid
      ? `Wi-Fi ${wifiSsid}`
      : usbModemInterface
        ? `4G USB ${usbModemInterface}`
        : cellularInterface
          ? `Cellular ${cellularInterface}`
      : ethernetInterface
        ? `Ethernet ${ethernetInterface}`
        : hasWifiSignal
          ? `Wi-Fi ${wifiSignalStrength}%`
          : 'Link telemetry unavailable';
  const gitCompactLabel = isGitInSync ? 'Synced' : gitStatus?.branch ? 'Review' : 'Unknown';
  const hasSecondaryDetails = Boolean(
    secondaryCustomFieldEntries.length
    || gitStatus
    || networkInfo
    || drone.ip
    || drone.serial_port
    || drone.baudrate
  );
  const slotIndicatorValue = slotPresentation.tone === 'verified'
    ? 'Aligned'
    : slotPresentation.tone === 'review'
      ? 'Review'
      : 'Pending';
  const slotIndicatorTone = slotPresentation.tone === 'verified'
    ? 'good'
    : slotPresentation.tone === 'review'
      ? 'review'
      : 'neutral';
  const slotIndicatorNote = slotPresentation.configStr
    ? `P${slotPresentation.configStr}`
    : 'No slot';
  const runtimeModeLabel = effectiveRuntimeMode === 'sitl' ? 'SITL' : 'REAL';
  const runtimeModeLongLabel = effectiveRuntimeMode === 'sitl' ? 'SITL / simulated' : 'REAL / hardware';
  const runtimeModeSourceLabel = declaredRuntimeMode
    ? 'Declared by node heartbeat'
    : 'Inferred from current profile';
  const runtimeBadgeTone = effectiveRuntimeMode === 'sitl' ? 'simulated' : 'hardware';
  const linkIndicatorValue = showSimulatedNetworkFallback
    ? 'Simulated'
    : primaryLinkLabel
      ? primaryLinkLabel
      : wifiSsid
      ? 'Wi-Fi'
      : usbModemInterface
        ? '4G USB'
        : cellularInterface
          ? 'Cellular'
      : ethernetInterface
        ? 'Ethernet'
        : hasWifiSignal
          ? 'Wi-Fi'
          : 'Review';
  const linkIndicatorTone = showSimulatedNetworkFallback || primaryLinkLabel || wifiSsid || ethernetInterface || usbModemInterface || cellularInterface || hasWifiSignal
    ? 'good'
    : 'review';
  const linkIndicatorNote = showSimulatedNetworkFallback
    ? runtimePathLabel
    : primaryLinkName
      ? primaryLinkName
      : wifiSsid
      ? wifiSsid
      : usbModemInterface
        ? usbModemInterface
        : cellularInterface
          ? cellularInterface
      : ethernetInterface
        ? ethernetInterface
        : runtimePathLabel;
  const gitIndicatorNote = gitStatus?.branch
    ? `${gitStatus.branch} · ${gitStatus.commit ? gitStatus.commit.slice(0, 7) : 'n/a'}`
    : 'No git report';
  const inspectorButtons = [
    {
      key: 'slot',
      icon: slotPresentation.tone === 'verified' ? FaCheckCircle : FaExclamationTriangle,
      label: 'Slot',
      value: slotIndicatorValue,
      note: slotIndicatorNote,
      tone: slotIndicatorTone,
      title: `${slotPresentation.headline}. ${slotPresentation.detail}`,
    },
    {
      key: 'link',
      icon: FaSignal,
      label: 'Link',
      value: linkIndicatorValue,
      note: linkIndicatorNote,
      tone: linkIndicatorTone,
      title: `Runtime connectivity. ${runtimeLinkLabel}.`,
    },
    {
      key: 'git',
      icon: FaCodeBranch,
      label: 'Git',
      value: gitCompactLabel,
      note: gitIndicatorNote,
      tone: isGitInSync ? 'good' : 'review',
      title: isGitInSync ? 'Drone git revision matches GCS.' : 'Drone git revision differs from GCS or needs review.',
    },
    ...(secondaryCustomFieldEntries.length > 0
      ? [{
        key: 'fields',
        icon: FaInfoCircle,
        label: 'Fields',
        value: `${secondaryCustomFieldEntries.length} saved`,
        note: secondaryCustomFieldEntries[0]?.label || 'Additional fields',
        tone: 'neutral',
        title: `${secondaryCustomFieldEntries.length} additional mission-config field${secondaryCustomFieldEntries.length === 1 ? '' : 's'} saved.`,
      }]
      : []),
  ];
  const toggleInspector = (key) => {
    setActiveInspector((current) => (current === key ? null : key));
  };

  const renderSlotInspectorPanel = () => (
    <div className={`position-status ${slotPresentation.tone}`}>
      <div className="position-summary">
        <div>
          <div className="position-headline">{slotPresentation.headline}</div>
          <p className="position-detail">{slotPresentation.detail}</p>
        </div>
        {slotPresentation.tone === 'verified' && (
          <FaCheckCircle
            className="status-icon all-good"
            data-help="Mission slot sources are aligned"
          />
        )}
      </div>

      <div className="position-source-list">
        {slotPresentation.chips.map((chip) => (
          <div
            key={`${chip.label}-${chip.rawValue || 'missing'}`}
            className={`position-source-chip ${chip.tone}`}
            data-help={`${chip.label === 'Cfg' ? 'Configured slot' : chip.label === 'HB' ? 'Heartbeat slot' : 'Auto-detected slot'}: ${chip.value}`}
          >
            <span className="position-source-chip-label">{chip.label}</span>
            <span className="position-source-chip-value">{chip.value}</span>
          </div>
        ))}
      </div>

      <div className="slot-inspector-meta">
        <div className="slot-inspector-meta__row">
          <span className="slot-inspector-meta__label">Source file</span>
          <span className="slot-inspector-meta__value">{trajectorySourceLabel}</span>
        </div>
        <div className="slot-inspector-meta__row">
          <span className="slot-inspector-meta__label">Identity</span>
          <span className="slot-inspector-meta__value">{compactIdentity}</span>
        </div>
      </div>

      {(slotPresentation.actions.acceptAutoValue || slotPresentation.actions.acceptAssignedValue) && (
        <div className="accept-buttons">
          {slotPresentation.actions.acceptAutoValue && (
            <button
              type="button"
              className="accept-button"
              onClick={() => onAcceptConfigFromAuto?.(slotPresentation.actions.acceptAutoValue)}
              data-help="Accept auto-detected show slot"
              aria-label="Accept auto-detected show slot"
            >
              <FaCheckCircle />
              Use Auto {`P${slotPresentation.actions.acceptAutoValue}`}
            </button>
          )}
          {slotPresentation.actions.acceptAssignedValue && (
            <button
              type="button"
              className="accept-button accept-assigned-btn"
              onClick={() => onAcceptConfigFromHb?.(slotPresentation.actions.acceptAssignedValue)}
              data-help="Accept heartbeat-assigned show slot"
              aria-label="Accept heartbeat-assigned show slot"
            >
              <FaCheckCircle />
              Use HB {`P${slotPresentation.actions.acceptAssignedValue}`}
            </button>
          )}
        </div>
      )}

      {slotPresentation.footnote && (
        <small className="position-footnote">{slotPresentation.footnote}</small>
      )}
    </div>
  );

  const renderLinkInspectorPanel = () => (
    <div className="drone-inspector-panel__stack">
      <div className="info-section">
        <div className="info-row">
          <span className="info-label">Runtime mode</span>
          <span className="info-value" data-help={runtimeModeSourceLabel}>{runtimeModeLongLabel}</span>
        </div>
        <div className="info-row">
          <span className="info-label">Telemetry path</span>
          <span className={`info-value ${ipMismatch ? 'mismatch' : ''}`}>
            {runtimePathLabel}
            {ipMismatch && heartbeatIP && (
              <FaExclamationCircle
                data-help={`IP mismatch: heartbeat path is ${heartbeatIP}`}
                aria-label={`IP mismatch: heartbeat path is ${heartbeatIP}`}
              />
            )}
          </span>
        </div>
        <div className="info-row">
          <span className="info-label">Serial transport</span>
          <span className="info-value">{serialPortLabel} · {baudrateLabel}</span>
        </div>
        <LegacyGcsAddress aircraft={drone} />
      </div>

      <div className="network-section">
        <div className="network-header">
          <FaSignal />
          Runtime Connectivity
        </div>
        <div className="network-content">
          {showSimulatedNetworkFallback ? (
            <>
              <div className="network-row">
                <span className="network-label">Runtime mode</span>
                <span className="network-value">
                  {runtimeModeLongLabel}
                  <span className={`network-status ${declaredRuntimeMode ? 'connected' : 'simulated'}`}>
                    {declaredRuntimeMode ? 'Declared' : 'Inferred'}
                  </span>
                </span>
              </div>
              <div className="network-row">
                <span className="network-label">Telemetry path</span>
                <span className="network-value">{normalizedHeartbeatIp || drone.ip || 'Mission-config runtime path'}</span>
              </div>
              <div className="network-row">
                <span className="network-label">Physical links</span>
                <span className="network-value">Wi-Fi and Ethernet telemetry are not reported in SITL.</span>
              </div>
            </>
          ) : networkInfo ? (
            <>
              <div className="network-row">
                <span className="network-label">Primary link</span>
                <span className="network-value">
                  {primaryLinkLabel || runtimeLinkLabel}
                  <span className={`network-status ${primaryLink ? 'connected' : 'unknown'}`}>
                    {primaryLinkInterface || 'Unknown'}
                  </span>
                </span>
              </div>
              <div className="network-row">
                <span className="network-label">Internet</span>
                <span className="network-value">
                  {networkInfo?.internet?.target || 'N/A'}
                  <span className={`network-status ${internetReachable === true ? 'connected' : internetReachable === false ? 'disconnected' : 'unknown'}`}>
                    {internetReachable === true ? 'Reachable' : internetReachable === false ? 'No route' : 'Unknown'}
                  </span>
                </span>
              </div>
              <div className="network-row">
                <span className="network-label">Wi-Fi network</span>
                <span className="network-value">
                  {networkInfo?.wifi?.ssid || 'N/A'}
                  <span className={`network-status ${networkInfo?.wifi?.ssid ? 'connected' : 'disconnected'}`}>
                    {networkInfo?.wifi?.ssid ? 'Connected' : 'Disconnected'}
                  </span>
                </span>
              </div>
              <div className="network-row">
                <span className="network-label">Signal</span>
                <span className="network-value">
                  {networkInfo?.wifi?.signal_strength_percent ?? 'N/A'}%
                  {getWifiIcon(networkInfo?.wifi?.signal_strength_percent)}
                </span>
              </div>
              <div className="network-row">
                <span className="network-label">USB / 4G</span>
                <span className="network-value">
                  {usbModemInterface || cellularInterface || 'N/A'}
                  <span className={`network-status ${usbModemInterface || cellularInterface ? 'connected' : 'unknown'}`}>
                    {usbModemInterface || cellularInterface ? 'Active' : 'Unknown'}
                  </span>
                </span>
              </div>
              <div className="network-row">
                <span className="network-label">Ethernet</span>
                <span className="network-value">
                  {networkInfo?.ethernet?.interface || 'N/A'}
                  <span className={`network-status ${networkInfo?.ethernet?.interface ? 'connected' : 'unknown'}`}>
                    {networkInfo?.ethernet?.interface ? 'Active' : 'Unknown'}
                  </span>
                </span>
              </div>
            </>
          ) : (
            <div className="network-row">
              <span className="network-label">Status</span>
              <span className="network-value">
                Runtime network telemetry unavailable
                <span className="network-status unknown">Unknown</span>
              </span>
            </div>
          )}
        </div>
      </div>
    </div>
  );

  const renderFieldsInspectorPanel = () => (
    <div className="custom-field-section">
      <div className="custom-field-section-header">
        <span className="custom-field-section-title">Additional Fields</span>
        <span className="custom-field-section-count">
          {secondaryCustomFieldEntries.length} saved
        </span>
      </div>
      <div className="custom-field-list">
        {visibleCustomFieldEntries.map((field) => (
          <div key={field.key} className="custom-field-row">
            <span className="custom-field-label">
              {field.label}
              {field.isPromoted && <span className="custom-field-badge">Promoted</span>}
            </span>
            <span className="custom-field-value">{getCustomFieldValuePreview(field)}</span>
          </div>
        ))}
        {hiddenCustomFieldCount > 0 && (
          <div className="custom-field-overflow">
            +{hiddenCustomFieldCount} more field{hiddenCustomFieldCount === 1 ? '' : 's'} available in edit mode
          </div>
        )}
      </div>
    </div>
  );

  const renderActiveInspectorPanel = () => {
    if (activeInspector === 'slot') {
      return renderSlotInspectorPanel();
    }

    if (activeInspector === 'link') {
      return renderLinkInspectorPanel();
    }

    if (activeInspector === 'git') {
      return (
        <DroneGitStatus
          gitStatus={gitStatus}
          gcsGitStatus={gcsGitStatus}
          droneName={`Drone ${drone.hw_id}`}
        />
      );
    }

    if (activeInspector === 'fields' && secondaryCustomFieldEntries.length > 0) {
      return renderFieldsInspectorPanel();
    }

    return null;
  };

  return (
    <>
      {isNew && (
        <div className="new-drone-badge" aria-label="Draft Assignment">
          <FaPlusCircle /> Draft assignment
        </div>
      )}

      {/* Card Header */}
      <div className="drone-card-header">
        <button type="button" className="drone-card-summary" {...menu.bind(normalizedHwId)}
          aria-expanded={expanded} onClick={() => setExpanded(current => !current)}>
          <span className="drone-id-section">
            <strong className="drone-title" title={drone.callsign}>{drone.callsign || compactIdentity}</strong>
            <span className="identity-kicker">{drone.callsign ? compactIdentity : formatDroneLabel(normalizedHwId)}
              {slotPresentation.tone === 'review' && ' · Review slot'}
            </span>
          </span>
          <span className={`status-badge ${heartbeatStatusClass}`} title={heartbeatAgeSec !== null ? `Last heartbeat ${heartbeatAgeSec}s ago` : undefined}>
            {getHeartbeatIcon()}
            <span className="status-text">{heartbeatStatus}</span>
          </span>
          <FaChevronRight aria-hidden="true" />
        </button>
        <AircraftActions id={normalizedHwId} items={items} />
      </div>
      {expanded && <>
        <div className="drone-content">
          <div className="identity-meta-row">
            <span
              className={`assignment-badge ${isRoleSwap ? 'role-swap' : 'default'}`}
              data-help={isRoleSwap ? 'Hardware ID and assigned show slot differ. This is a slot reassignment, not a physical replacement.' : 'Hardware ID and assigned show slot match.'}
            >
              {isRoleSwap ? 'Reassigned slot' : 'Own slot'}
            </span>
            <span
              className={`identity-runtime-chip ${runtimeBadgeTone}`}
              data-help={`${runtimeModeLongLabel}. ${runtimeModeSourceLabel}.`}
            >
              {runtimeModeLabel}
            </span>
            {promotedField && promotedField.key !== 'callsign' && (
              <div className="promoted-field-chip">
                <span className="promoted-field-label">{promotedField.label}</span>
                <span className="promoted-field-value">{getCustomFieldValuePreview(promotedField)}</span>
              </div>
            )}
          </div>
          <div className="operator-indicator-grid" aria-label="Operator card indicators">
            {inspectorButtons.map((indicator) => {
              const IndicatorIcon = indicator.icon;
              return (
                <button
                  key={indicator.key}
                  type="button"
                  className={`operator-indicator operator-indicator--${indicator.tone}${activeInspector === indicator.key ? ' is-active' : ''}`}
                  onClick={() => toggleInspector(indicator.key)}
                  aria-expanded={activeInspector === indicator.key}
                  data-help={`${indicator.title} ${indicator.note || ''}`.trim()}
                >
                  <span className="operator-indicator__topline">
                    <IndicatorIcon className="operator-indicator__icon" />
                    <span className="operator-indicator__label">{indicator.label}</span>
                  </span>
                  <span className="operator-indicator__value">{indicator.value}</span>
                </button>
              );
            })}
          </div>
          {hasSecondaryDetails && activeInspector && (
            <div className="drone-card-details-rail">
              <div className="drone-card-details-rail__header">
                <strong>{inspectorButtons.find((indicator) => indicator.key === activeInspector)?.label || 'Details'}</strong>
              </div>
              <div className="drone-card-details-rail__content">
                {renderActiveInspectorPanel()}
              </div>
            </div>
          )}

        </div>

        {/* Edit / Remove / Replace action buttons */}
        <div className="button-group">
          <button
            className="action-button secondary"
            onClick={onEdit}
            data-help="Edit drone configuration"
            aria-label="Edit drone configuration"
          >
            <FaEdit /> Edit
          </button>
          {canReplace && (
            <button
              className="action-button replace"
              onClick={onReplace}
              disabled={navigationLocked}
              data-help="Replace this drone with a spare"
              aria-label="Replace this drone"
            >
              <FaExchangeAlt /> Replace
            </button>
          )}
          <button
            className="action-button danger"
            onClick={onRemove}
            data-help="Remove this drone"
            aria-label="Remove this drone"
          >
            <FaTrash /> Remove
          </button>
        </div>
      </>}
    </>
  );
});

function buildHeartbeatPresencePresentation(heartbeatData, heartbeatAgeSec) {
  const presence = heartbeatData?.presence && typeof heartbeatData.presence === 'object'
    ? heartbeatData.presence
    : null;
  const presenceState = String(presence?.state || heartbeatData?.presence_state || '').trim().toLowerCase();
  const ageSec = heartbeatAgeSec;

  const longOffline = Boolean(presence?.long_offline);
  const byState = {
    live: { label: 'Live', statusClass: 'online', cardClass: 'status-online' },
    blocked: { label: 'Live blocked', statusClass: 'stale', cardClass: 'status-stale' },
    recently_lost: { label: 'Recent loss', statusClass: 'stale', cardClass: 'status-stale' },
    stale: { label: 'Stale', statusClass: 'stale', cardClass: 'status-stale' },
    offline: { label: longOffline ? 'Long offline' : 'Offline', statusClass: 'offline', cardClass: 'status-offline' },
    never_seen: { label: 'Never seen', statusClass: 'unknown', cardClass: 'status-unknown' },
  };
  const liveSec = presence?.thresholds?.live_sec ?? 20;
  const snapshotExpired = ['live', 'blocked'].includes(presenceState)
    && ageSec !== null && ageSec > liveSec;
  if (byState[presenceState] && !snapshotExpired) {
    return {
      ...byState[presenceState],
      ageSec,
    };
  }

  if (ageSec === null || ageSec === undefined) {
    return { label: 'Never seen', statusClass: 'unknown', cardClass: 'status-unknown', ageSec: null };
  }
  if (ageSec < 20) {
    return { label: 'Live', statusClass: 'online', cardClass: 'status-online', ageSec };
  }
  if (ageSec < 60) {
    return { label: 'Stale', statusClass: 'stale', cardClass: 'status-stale', ageSec };
  }
  return { label: 'Offline', statusClass: 'offline', cardClass: 'status-offline', ageSec };
}

/**
 * Edit form: Allows user to modify hardware ID, IP, pos_id, etc.
 */
const DroneEditForm = memo(function DroneEditForm({
  droneData,
  errors,
  customFieldErrors,
  ipMismatch,
  heartbeatIP,
  onFieldChange,
  onCustomFieldChange,
  onCustomFieldKeyCommit,
  onAddCustomField,
  onRemoveCustomField,
  onAcceptIp,
  onSave,
  onCancel,
  hwIdOptions,
  configData,
  assignedPosId,
  autoPosId,
  onAcceptPos,
  onAcceptPosAuto,
}) {
  const [showPosChangeDialog, setShowPosChangeDialog] = useState(false);
  const [editDefinitions, setEditDefinitions] = useState(false);
  const [originalPosId] = useState(
    normalizeComparableId(droneData.pos_id, normalizeComparableId(droneData.hw_id))
  );
  const [useCustomSerialPort, setUseCustomSerialPort] = useState(
    () => !SERIAL_PORT_OPTIONS.some((option) => option.value === (droneData.serial_port ?? ''))
  );
  const [useCustomBaudrate, setUseCustomBaudrate] = useState(
    () => !BAUDRATE_OPTIONS.some((option) => option.value === String(droneData.baudrate ?? ''))
  );

  const currentHwId = normalizeComparableId(droneData.hw_id);
  const currentPosId = normalizeComparableId(droneData.pos_id);
  const isRoleSwap = currentHwId && currentPosId && currentHwId !== currentPosId;
  const hwIdSuggestions = Array.from(
    new Set((hwIdOptions || []).map((value) => normalizeComparableId(value)).filter(Boolean))
  ).sort((left, right) => Number.parseInt(left, 10) - Number.parseInt(right, 10));
  const knownPositionIds = buildKnownPositionIds(configData, [droneData.pos_id, assignedPosId, autoPosId]);
  const duplicatePositionDrone = findDuplicatePositionAssignment(configData, currentHwId, currentPosId);
  const hwIdInputId = `hw-id-input-${currentHwId || 'draft'}`;
  const hwIdSuggestionListId = `hw-id-suggestions-${currentHwId || 'draft'}`;
  const posIdInputId = `pos-id-input-${currentHwId || 'draft'}`;
  const posIdSuggestionListId = `pos-id-suggestions-${currentHwId || 'draft'}`;
  const serialPortValue = useCustomSerialPort
    ? 'CUSTOM'
    : (droneData.serial_port || '');
  const baudrateValue = useCustomBaudrate
    ? 'CUSTOM'
    : String(droneData.baudrate || '');
  const customFields = Array.isArray(droneData.custom_fields) ? droneData.custom_fields : [];

  const handleAddCustomFieldSelection = (event) => {
    const { value } = event.target;
    if (!value) {
      return;
    }
    if (value === '__custom__') setEditDefinitions(true);
    onAddCustomField(value === '__custom__' ? null : value);
  };

  /** Generic onChange for other fields. */
  const handleGenericChange = (e) => {
    onFieldChange(e);
  };

  const handleIdentityChange = (name) => (event) => {
    onFieldChange({
      target: {
        name,
        value: normalizeComparableId(event.target.value),
      },
    });
  };

  const handleSerialPortChange = (event) => {
    const { value } = event.target;
    if (value === 'CUSTOM') {
      setUseCustomSerialPort(true);
      if (SERIAL_PORT_OPTIONS.some((option) => option.value === (droneData.serial_port ?? ''))) {
        onFieldChange({
          target: {
            name: 'serial_port',
            value: '',
          },
        });
      }
      return;
    }

    setUseCustomSerialPort(false);
    onFieldChange({
      target: {
        name: 'serial_port',
        value,
      },
    });
  };

  const handleBaudrateChange = (event) => {
    const { value } = event.target;
    if (value === 'CUSTOM') {
      setUseCustomBaudrate(true);
      if (BAUDRATE_OPTIONS.some((option) => option.value === String(droneData.baudrate ?? ''))) {
        onFieldChange({
          target: {
            name: 'baudrate',
            value: '',
          },
        });
      }
      return;
    }

    setUseCustomBaudrate(false);
    onFieldChange({
      target: {
        name: 'baudrate',
        value,
      },
    });
  };

  const handleCustomFieldTypeChange = (fieldId, nextType) => {
    const field = customFields.find((entry) => entry.id === fieldId);
    const nextValue = coerceMissionCustomFieldValueForEditor(
      nextType,
      field ? field.value : ''
    );

    onCustomFieldChange(fieldId, {
      type: nextType,
      value: nextValue,
    });
  };

  const renderCustomFieldValueControl = (field) => {
    const normalizedKey = normalizeMissionCustomFieldKey(field.key);
    const fieldTemplate = getMissionCustomFieldTemplate(normalizedKey);

    if (field.type === CUSTOM_FIELD_TYPES.BOOLEAN) {
      return (
        <select
          value={field.value === true ? 'true' : 'false'}
          onChange={(event) =>
            onCustomFieldChange(field.id, { value: event.target.value === 'true' })
          }
          className="form-select"
          aria-label={`${field.key || 'Custom field'} value`}
        >
          <option value="false">False</option>
          <option value="true">True</option>
        </select>
      );
    }

    if (field.type === CUSTOM_FIELD_TYPES.JSON) {
      return (
        <textarea
          value={field.value}
          onChange={(event) => onCustomFieldChange(field.id, { value: event.target.value })}
          className="form-textarea form-textarea-json"
          rows={4}
          spellCheck={false}
          placeholder='{"value": "example"}'
          aria-label={`${field.key || 'Custom field'} JSON value`}
        />
      );
    }

    if (field.type === CUSTOM_FIELD_TYPES.COLOR || normalizedKey === 'marker_color') {
      const colorValue = String(field.value || '').trim();
      const safeColorValue = resolveColorInputValue(colorValue, getPlotThemeColors().primary);
      return (
        <div className="custom-color-field">
          <input
            type="color"
            value={safeColorValue}
            onChange={(event) => onCustomFieldChange(field.id, { value: event.target.value })}
            className="custom-color-picker"
            aria-label={`${field.key || 'Marker color'} picker`}
          />
          <input
            type="text"
            value={field.value}
            onChange={(event) => onCustomFieldChange(field.id, { value: event.target.value })}
            className="form-input"
            placeholder={fieldTemplate?.placeholder || 'Theme primary color'}
            spellCheck={false}
            aria-label={`${field.key || 'Marker color'} value`}
          />
        </div>
      );
    }

    return (
      <input
        type={field.type === CUSTOM_FIELD_TYPES.NUMBER ? 'number' : 'text'}
        value={field.value}
        onChange={(event) => onCustomFieldChange(field.id, { value: event.target.value })}
        className="form-input"
        inputMode={field.type === CUSTOM_FIELD_TYPES.NUMBER ? 'decimal' : undefined}
        placeholder={fieldTemplate?.placeholder || (field.type === CUSTOM_FIELD_TYPES.NUMBER ? 'Enter numeric value' : 'Enter value')}
        aria-label={`${field.key || 'Custom field'} value`}
      />
    );
  };

  const handleSaveRequest = () => {
    if (currentPosId && originalPosId && currentPosId !== originalPosId) {
      setShowPosChangeDialog(true);
      return;
    }

    onSave();
  };

  const handleCancelPosChange = () => {
    setShowPosChangeDialog(false);
  };

  const handleConfirmPosChange = () => {
    setShowPosChangeDialog(false);
    onSave();
  };

  return (
    <>
      <ConfirmDialog open={showPosChangeDialog} title="Change show slot" appearance="console"
        message={<><p>Slot <strong>{originalPosId} → {currentPosId}</strong></p><p>This selects a different show trajectory, not a replacement aircraft.</p></>}
        confirmLabel="Apply slot" onConfirm={handleConfirmPosChange} onCancel={handleCancelPosChange} />

      <div className="drone-edit-form">
        <div className="form-header">
          <div className="form-header-kicker">Edit aircraft</div>
          <h3>{`${formatDroneLabel(currentHwId, 'New Drone')} · ${formatShowSlotLabel(currentPosId, 'Show Slot Unassigned')}`}</h3>
        </div>

        {/* Form Section */}
        <div className="form-section">
          <div className="form-section-block">
            <div className="form-section-title">Identity
              <InfoHint hoverable placement="bottom" label="About aircraft and slot IDs"
                content="Hardware ID identifies the physical aircraft. Position ID selects its show slot and trajectory." />
            </div>
            <div className="form-grid">
              <div className="form-field">
                <label className="form-label" htmlFor={hwIdInputId}>
                  Hardware ID
                </label>
                <input
                  id={hwIdInputId}
                  type="text"
                  name="hw_id"
                  value={droneData.hw_id || ''}
                  onChange={handleIdentityChange('hw_id')}
                  className="form-input"
                  list={hwIdSuggestionListId}
                  inputMode="numeric"
                  placeholder="Enter physical drone ID"
                  aria-label="Hardware ID"
                />
                <datalist id={hwIdSuggestionListId}>
                  {hwIdSuggestions.map((id) => (
                    <option key={id} value={id}>{formatDroneLabel(id)}</option>
                  ))}
                </datalist>
                {errors.hw_id && <span className="error-message">{errors.hw_id}</span>}
              </div>

              <div className="form-field">
                <label className="form-label" htmlFor={posIdInputId}>
                  Position ID
                </label>
                <input
                  id={posIdInputId}
                  type="text"
                  name="pos_id"
                  value={droneData.pos_id || ''}
                  onChange={handleIdentityChange('pos_id')}
                  className="form-input"
                  list={posIdSuggestionListId}
                  inputMode="numeric"
                  placeholder="Enter show slot / trajectory slot"
                  aria-label="Position ID"
                />
                <datalist id={posIdSuggestionListId}>
                  {knownPositionIds.map((id) => (
                    <option key={id} value={id}>{`Show Slot ${id}`}</option>
                  ))}
                </datalist>
                {errors.pos_id && <span className="error-message">{errors.pos_id}</span>}
                {duplicatePositionDrone && (
                  <div className="field-warning">
                    {`${formatShowSlotLabel(currentPosId)} is already assigned to ${formatDroneLabel(duplicatePositionDrone.hw_id)}.`}
                  </div>
                )}
              </div>
            </div>

            {(!currentPosId || isRoleSwap) && (
              <div className="assignment-status-callout">
                {isRoleSwap
                  ? `${formatDroneLabel(currentHwId)} is assigned to ${formatShowSlotLabel(currentPosId)}.`
                  : 'Assign a show slot before saving.'}
              </div>
            )}
          </div>

          <div className="form-section-block">
            <div className="form-section-title">Network & Transport</div>
            <div className="form-grid">
              <div className="form-field">
                <label className="form-label">IP Address</label>
                <div className="input-with-icon">
                  <input
                    type="text"
                    name="ip"
                    value={droneData.ip || ''}
                    onChange={handleGenericChange}
                    className={`form-input ${ipMismatch ? 'input-invalid' : ''}`}
                    placeholder="Enter IP Address"
                    aria-label="IP Address"
                  />
                  {ipMismatch && (
                    <FaExclamationCircle
                      className="warning-icon"
                      data-help={`IP mismatch: Heartbeat IP=${heartbeatIP}`}
                      aria-label={`IP mismatch: Heartbeat IP=${heartbeatIP}`}
                    />
                  )}
                </div>
                {errors.ip && <span className="error-message">{errors.ip}</span>}
              </div>

              <div className="form-field">
                <label className="form-label">Serial Port</label>
                <select
                  name="serial_port"
                  value={serialPortValue}
                  onChange={handleSerialPortChange}
                  className="form-select"
                  aria-label="Serial Port"
                >
                  {SERIAL_PORT_OPTIONS.map((option) => (
                    <option key={option.value || 'blank'} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                  <option value="CUSTOM">Custom...</option>
                </select>
                {serialPortValue === 'CUSTOM' && (
                  <input
                    type="text"
                    name="serial_port"
                    value={droneData.serial_port || ''}
                    onChange={handleGenericChange}
                    className="form-input"
                    placeholder="e.g., /dev/ttyUSB0"
                    aria-label="Custom Serial Port"
                  />
                )}
              </div>

              <div className="form-field">
                <label className="form-label">Baudrate</label>
                <select
                  name="baudrate"
                  value={baudrateValue}
                  onChange={handleBaudrateChange}
                  className="form-select"
                  aria-label="Baudrate"
                >
                  {BAUDRATE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                  <option value="CUSTOM">Custom...</option>
                </select>
                {baudrateValue === 'CUSTOM' && (
                  <input
                    type="text"
                    name="baudrate"
                    value={droneData.baudrate || ''}
                    onChange={handleGenericChange}
                    className="form-input"
                    placeholder="e.g., 38400"
                    aria-label="Custom Baudrate"
                  />
                )}
                {errors.baudrate && <span className="error-message">{errors.baudrate}</span>}
              </div>
            </div>
            <LegacyGcsAddress aircraft={droneData} />
          </div>

          <div className="form-section-block">
            <div className="form-section-header">
              <div className="form-section-title">Additional mission fields
                <InfoHint hoverable placement="bottom" label="About additional mission fields"
                  content="Add a callsign, color, notes or a field of your own. A JSON export retains these values. CSV carries the six core fields." />
              </div>
              <div className="custom-field-add-controls">
                <select
                  value=""
                  onChange={handleAddCustomFieldSelection}
                  className="form-select custom-field-template-select"
                  data-help="Add a predefined mission field or create a custom one"
                  aria-label="Add additional mission field"
                >
                  <option value="" disabled>Add field...</option>
                  {CUSTOM_FIELD_TEMPLATE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                {customFields.length > 0 && <button
                  type="button" className="project-action"
                  aria-pressed={editDefinitions} onClick={() => setEditDefinitions(value => !value)}
                ><FaEdit aria-hidden="true" /> Names &amp; types</button>}
              </div>
            </div>

            {customFields.length > 0 ? (
              <div className={`custom-field-editor-list${editDefinitions ? '' : ' custom-field-editor-list--values'}`}>
                {customFields.map((field) => {
                  const fieldError = customFieldErrors?.[field.id] || {};
                  const normalizedPreviewKey = normalizeMissionCustomFieldKey(field.key);
                  const fieldTemplate = getMissionCustomFieldTemplate(normalizedPreviewKey);
                  const showDefinition = editDefinitions || !field.key || Boolean(fieldError.key);
                  return (
                    <div key={field.id} className="custom-field-editor-card">
                      <div className={`custom-field-editor-grid${showDefinition ? '' : ' custom-field-editor-grid--value'}`}>
                        {showDefinition && <><div className="form-field">
                          <label className="form-label">Field name</label>
                          <input
                            type="text"
                            value={field.key}
                            onChange={(event) =>
                              onCustomFieldChange(field.id, { key: event.target.value })
                            }
                            onBlur={() => onCustomFieldKeyCommit(field.id)}
                            className={`form-input ${fieldError.key ? 'input-invalid' : ''}`}
                            placeholder={fieldTemplate?.key || 'e.g., callsign'}
                            spellCheck={false}
                            aria-label="Additional field name"
                          />
                          {normalizedPreviewKey && normalizedPreviewKey !== field.key.trim() && (
                            <span className="field-help-preview">Saved key · {normalizedPreviewKey}</span>
                          )}
                          {fieldError.key && <span className="error-message">{fieldError.key}</span>}
                        </div>

                        <div className="form-field custom-field-type">
                          <label className="form-label">Type</label>
                          <select
                            value={field.type}
                            onChange={(event) =>
                              handleCustomFieldTypeChange(field.id, event.target.value)
                            }
                            className="form-select"
                            aria-label="Additional field type"
                          >
                            {CUSTOM_FIELD_TYPE_OPTIONS.map((option) => (
                              <option key={option.value} value={option.value}>
                                {option.label}
                              </option>
                            ))}
                          </select>
                        </div></>}

                        <div className="form-field custom-field-value-field">
                          <label className="form-label">
                            {humanizeMissionConfigFieldKey(field.key || 'value')}
                          </label>
                          {renderCustomFieldValueControl(field)}
                          {fieldError.value && <span className="error-message">{fieldError.value}</span>}
                        </div>

                        {showDefinition && <button
                          type="button"
                          className="custom-field-remove-button"
                          onClick={() => onRemoveCustomField(field.id)}
                          data-help="Remove additional field"
                          aria-label={`Remove ${field.key || 'additional field'}`}
                        >
                          <FaTrash />
                        </button>}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>

          {ipMismatch && heartbeatIP && (
            <div className="mismatch-message">
              {`Heartbeat is reporting IP ${heartbeatIP}, which differs from the saved IP.`}
              <button
                type="button"
                className="action-button success"
                onClick={onAcceptIp}
                data-help="Accept heartbeat IP"
                aria-label="Accept heartbeat IP"
              >
                <FaCheckCircle /> Accept
              </button>
            </div>
          )}

          {assignedPosId &&
            assignedPosId !== currentPosId &&
            assignedPosId !== '0' && (
              <div className="mismatch-message">
                {`Heartbeat reports Show Slot ${assignedPosId}, which differs from the current config.`}
                <button
                type="button"
                className="action-button success"
                onClick={onAcceptPos}
                data-help="Accept heartbeat-assigned show slot"
                aria-label="Accept heartbeat-assigned show slot"
                >
                  <FaCheckCircle /> Accept
                </button>
              </div>
            )}

          {autoPosId && autoPosId !== '0' && autoPosId !== currentPosId && (
            <div className="mismatch-message">
              {`Auto-detection suggests Show Slot ${autoPosId}.`}
              <button
                type="button"
                className="action-button success"
                onClick={onAcceptPosAuto}
                data-help="Accept auto-detected show slot"
                aria-label="Accept auto-detected show slot"
              >
                <FaCheckCircle /> Accept Auto
              </button>
            </div>
          )}
        </div>

        {/* Save / Cancel buttons */}
        <div className="button-group">
          <button
            className="action-button success"
            onClick={handleSaveRequest}
            data-help="Update draft"
            aria-label="Update draft"
          >
            <FaSave /> Update draft
          </button>
          <button
            className="action-button secondary"
            onClick={onCancel}
            data-help="Cancel editing"
            aria-label="Cancel editing"
          >
            <FaTimes /> Cancel
          </button>
        </div>

      </div>
    </>
  );
});

/**
 * Main DroneConfigCard component:
 * Decides between Read-Only or Edit mode, handles mismatch logic, etc.
 */
export default function DroneConfigCard({
  drone,
  gitStatus,
  gcsGitStatus,
  configData,
  availableHwIds,
  editingDroneId,
  setEditingDroneId,
  saveChanges,
  removeDrone,
  onReplace,
  navigationLocked,
  networkInfo,
  heartbeatData = null, // might be null or undefined
}) {
  const isEditing = normalizeComparableId(editingDroneId) === normalizeComparableId(drone.hw_id);

  const getCompleteFormData = (droneObj) => {
    return buildMissionConfigFormState(droneObj);
  };

  // Local state for the edit form
  const [droneData, setDroneData] = useState(getCompleteFormData(drone));
  const [errors, setErrors] = useState({});

  // Ensure the dropdown includes current hw_id + available hw_ids
  const hwIdOptionsForEdit = React.useMemo(() => {
    const currentHwId = String(drone.hw_id);
    const options = [...(availableHwIds || [])];

    // Always include the current hw_id in options (so user can keep it)
    if (!options.includes(currentHwId)) {
      options.unshift(currentHwId);
    }

    return options.sort((a, b) => parseInt(a, 10) - parseInt(b, 10));
  }, [drone.hw_id, availableHwIds]);

  // Reset local form when toggling edit mode
  useEffect(() => {
    if (isEditing) {
      setDroneData(getCompleteFormData(drone));
      setErrors({});
    }
  }, [isEditing, drone]);

  // Safely handle heartbeat data
  const safeHb = heartbeatData || {};
  const configuredIp = normalizeRuntimeIp(drone.ip);
  const now = Date.now();
  const slotEvidence = getMissionSlotEvidence(safeHb, now);
  const heartbeatIp = slotEvidence.fresh ? normalizeRuntimeIp(safeHb.ip) : '';
  const fallbackHeartbeatAgeSec = slotEvidence.ageSec === null ? null : Math.floor(slotEvidence.ageSec);
  const heartbeatPresentation = buildHeartbeatPresencePresentation(safeHb, fallbackHeartbeatAgeSec);
  const heartbeatStatus = heartbeatPresentation.label;
  const heartbeatStatusClass = heartbeatPresentation.statusClass;
  const heartbeatAgeSec = heartbeatPresentation.ageSec;

  // Mismatch checks for IP
  const ipMismatch = Boolean(heartbeatIp && configuredIp && heartbeatIp !== configuredIp);

  // Position IDs from config & heartbeat
  const configPosId = normalizeComparableId(drone.pos_id, drone.hw_id); // from config
  const { assignedPosId, autoPosId } = slotEvidence;

  // Additional highlight if mismatch or newly detected
  const hasAnyMismatch = ipMismatch || drone.isNew;

  // Status class for visual distinction
  const getStatusClass = () => {
    if (hasAnyMismatch) return ' mismatch-drone';
    return ` ${heartbeatPresentation.cardClass}`;
  };

  const cardExtraClass = getStatusClass();

  /**
   * Validate local fields, then call `saveChanges` if no errors.
   */
  const handleLocalSave = () => {
    const validationErrors = {};
    const normalizedHwId = normalizeComparableId(droneData.hw_id);
    const normalizedPosId = normalizeComparableId(droneData.pos_id);
    const customFieldValidation = validateMissionCustomFields(droneData.custom_fields);

    if (!normalizedHwId) {
      validationErrors.hw_id = 'Hardware ID is required.';
    } else if (!isPositiveIntegerId(normalizedHwId)) {
      validationErrors.hw_id = 'Hardware ID must be a positive integer.';
    }
    if (!droneData.ip) {
      validationErrors.ip = 'IP Address is required.';
    }
    // Note: x,y positions come from trajectory CSV files - not validated here
    if (!normalizedPosId) {
      validationErrors.pos_id = 'Position ID is required.';
    } else if (!isPositiveIntegerId(normalizedPosId)) {
      validationErrors.pos_id = 'Position ID must be a positive integer.';
    }
    if (droneData.baudrate !== '' && droneData.baudrate !== null && !/^\d+$/.test(String(droneData.baudrate))) {
      validationErrors.baudrate = 'Baudrate must be 0 or a positive integer.';
    }
    if (!customFieldValidation.isValid) {
      validationErrors.custom_fields = customFieldValidation.errorsById;
    }

    if (Object.keys(validationErrors).length > 0) {
      setErrors(validationErrors);
      return;
    }

    const serializedDroneData = serializeMissionConfigFormState({
      ...droneData,
      hw_id: normalizedHwId,
      pos_id: normalizedPosId,
    });

    saveChanges(drone.hw_id, {
      ...serializedDroneData,
      isNew: false,
    });
  };

  return (
    <div className={`drone-config-card${cardExtraClass}`}>
      {isEditing ? (
        <DroneEditForm
          droneData={droneData}
          errors={errors}
          customFieldErrors={errors.custom_fields}
          ipMismatch={ipMismatch}
          heartbeatIP={heartbeatIp}
          assignedPosId={assignedPosId}
          autoPosId={autoPosId}
          onFieldChange={(e) => {
            const { name, value } = e.target;
            setDroneData((current) => ({ ...current, [name]: value }));
            setErrors((current) => ({ ...current, [name]: undefined }));
          }}
          onCustomFieldChange={(fieldId, patch) => {
            setDroneData((current) => ({
              ...current,
              custom_fields: (current.custom_fields || []).map((field) =>
                field.id === fieldId ? { ...field, ...patch } : field
              ),
            }));
            setErrors((current) => {
              if (!current.custom_fields?.[fieldId]) {
                return current;
              }
              const nextCustomFieldErrors = { ...current.custom_fields };
              delete nextCustomFieldErrors[fieldId];
              return { ...current, custom_fields: nextCustomFieldErrors };
            });
          }}
          onCustomFieldKeyCommit={(fieldId) => {
            setDroneData((current) => ({
              ...current,
              custom_fields: (current.custom_fields || []).map((field) =>
                field.id === fieldId
                  ? { ...field, key: normalizeMissionCustomFieldKey(field.key) }
                  : field
              ),
            }));
          }}
          onAddCustomField={(templateKey = null) => {
            const template = getMissionCustomFieldTemplate(templateKey);
            if (template) {
              const alreadyExists = (droneData.custom_fields || []).some(
                (field) => normalizeMissionCustomFieldKey(field.key) === template.key
              );
              if (alreadyExists) {
                toast.info(`${template.label} already exists for this drone.`);
                return;
              }
            }
            setDroneData((current) => ({
              ...current,
              custom_fields: [
                ...(current.custom_fields || []),
                template
                  ? createMissionCustomFieldDraftFromTemplate(template.key)
                  : createMissionCustomFieldDraft(),
              ],
            }));
          }}
          onRemoveCustomField={(fieldId) => {
            setDroneData((current) => ({
              ...current,
              custom_fields: (current.custom_fields || []).filter((field) => field.id !== fieldId),
            }));
            setErrors((current) => {
              if (!current.custom_fields?.[fieldId]) {
                return current;
              }
              const nextCustomFieldErrors = { ...current.custom_fields };
              delete nextCustomFieldErrors[fieldId];
              return { ...current, custom_fields: nextCustomFieldErrors };
            });
          }}
          onAcceptIp={() => {
            if (heartbeatIp) {
              setDroneData((current) => ({ ...current, ip: heartbeatIp }));
            }
          }}
          onAcceptPos={() => {
            if (assignedPosId && assignedPosId !== '0') {
              setDroneData((current) => ({
                ...current,
                pos_id: assignedPosId,
              }));
            }
          }}
          onAcceptPosAuto={() => {
            if (autoPosId && autoPosId !== '0') {
              setDroneData((current) => ({
                ...current,
                pos_id: autoPosId,
              }));
            }
          }}
          onSave={handleLocalSave}
          onCancel={() => {
            setEditingDroneId(null);
            setDroneData(getCompleteFormData(drone));
            setErrors({});
          }}
          hwIdOptions={hwIdOptionsForEdit}
          configData={configData}
        />
      ) : (
        <DroneReadOnlyView
          drone={drone}
          gitStatus={gitStatus}
          gcsGitStatus={gcsGitStatus}
          isNew={drone.isNew}
          ipMismatch={ipMismatch}
          heartbeatData={heartbeatData}
          heartbeatStatus={heartbeatStatus}
          heartbeatStatusClass={heartbeatStatusClass}
          heartbeatAgeSec={heartbeatAgeSec}
          heartbeatIP={heartbeatIp}
          networkInfo={networkInfo}
          configPosId={configPosId}
          assignedPosId={assignedPosId}
          autoPosId={autoPosId}
          navigationLocked={navigationLocked}
          onEdit={() => setEditingDroneId(drone.hw_id)}
          onRemove={() => removeDrone(drone.hw_id)}
          onReplace={onReplace ? () => onReplace(drone.hw_id) : undefined}
          onAcceptConfigFromAuto={(detectedValue) => {
            if (!detectedValue || detectedValue === '0') return;
            // Note: x,y positions come from trajectory CSV - not stored in config
            saveChanges(drone.hw_id, {
              ...drone,
              pos_id: detectedValue
            });
            toast.success(`Accepted auto-detected show slot ${detectedValue}`);
          }}
          onAcceptConfigFromHb={(hbValue) => {
            if (!hbValue || hbValue === '0') return;
            // Note: x,y positions come from trajectory CSV - not stored in config
            saveChanges(drone.hw_id, {
              ...drone,
              pos_id: hbValue
            });
            toast.success(`Accepted heartbeat show slot ${hbValue}`);
          }}
        />
      )}
    </div>
  );
}

DroneConfigCard.propTypes = {
  /** The drone object from your config (or fetched data). */
  drone: PropTypes.object.isRequired,

  /** Git statuses if relevant to show in the UI. */
  gitStatus: PropTypes.object,
  gcsGitStatus: PropTypes.object,

  /** The entire configData array, to look up pos_id collisions. */
  configData: PropTypes.array.isRequired,
  availableHwIds: PropTypes.array.isRequired,

  /** If this card is currently in "editing" mode, it will show the edit form. */
  editingDroneId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
  setEditingDroneId: PropTypes.func.isRequired,

  /** Callback to save the changes in parent state or server. */
  saveChanges: PropTypes.func.isRequired,

  /** Callback to remove the drone entirely. */
  removeDrone: PropTypes.func.isRequired,

  /** Optional: callback to open the Replace Drone wizard for this drone. */
  onReplace: PropTypes.func,
  navigationLocked: PropTypes.bool,

  /** Optional: network info object, if available. */
  networkInfo: PropTypes.object,

  /**
   * Optional: heartbeat data object, e.g. {
   *   ip, pos_id, detected_pos_id, timestamp, ...
   * }
   */
  heartbeatData: PropTypes.any,
};
