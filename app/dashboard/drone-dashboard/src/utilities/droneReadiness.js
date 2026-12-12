import { FIELD_NAMES } from '../constants/fieldMappings';
import { getDroneReferenceNowMs } from './droneRuntimeStatus';

const STATUS_LABELS = {
  ready: 'Telemetry clear',
  warning: 'MDS observation',
  unknown: 'Unverified',
};
const OBSERVATION_MAX_AGE_MS = 10_000;

export function readinessSourceLabel(source) {
  if (source === 'px4') return 'PX4';
  if (source === 'coordination') return 'Coordination';
  return 'MDS observation';
}

const UNKNOWN_FC_STATUS = 'Flight controller status unknown';

export function describeMdsObservation(message) {
  const legacyUnknownState = /^(?:MAVLink system state|PX4 system state:|Flight controller state:|Vehicle system state (?:is|reports)) UNINIT\b/;
  return typeof message === 'string' && legacyUnknownState.test(message) ? UNKNOWN_FC_STATUS : message;
}

export function isUnknownFlightControllerObservation(message) {
  return describeMdsObservation(message) === UNKNOWN_FC_STATUS;
}

function normalizeMessages(messages) {
  if (!Array.isArray(messages)) return [];
  return messages.filter((message) => message && typeof message === 'object')
    .map(({ source, severity, message, timestamp }) => ({
      source: source === 'px4' ? 'px4' : 'mds_observation',
      severity: severity || 'warning',
      message: (source === 'px4' ? message : describeMdsObservation(message)) || 'Status detail unavailable',
      timestamp: Number(timestamp) || 0,
    }));
}

function dedupeMessages(messages) {
  const distinct = new Map();
  messages.forEach((message) => {
    const key = `${message.source}:${message.message.trim().toLowerCase()}`;
    if (!distinct.has(key) || message.timestamp > distinct.get(key).timestamp) distinct.set(key, message);
  });
  return [...distinct.values()].sort((left, right) => right.timestamp - left.timestamp);
}

export function getDroneReadinessModel(drone, runtimeStatus = null, nowMs = Date.now()) {
  const updatedAt = Number(drone?.[FIELD_NAMES.PREFLIGHT_LAST_UPDATE]) || null;
  const age = updatedAt === null ? Infinity : getDroneReferenceNowMs(drone, nowMs) - updatedAt;
  const current = (!runtimeStatus || runtimeStatus.level === 'online')
    && drone?.telemetry_available !== false && age >= 0 && age <= OBSERVATION_MAX_AGE_MS;
  const messages = [
    ...normalizeMessages(drone?.[FIELD_NAMES.STATUS_MESSAGES]),
    ...normalizeMessages(drone?.[FIELD_NAMES.PREFLIGHT_BLOCKERS]),
    ...normalizeMessages(drone?.[FIELD_NAMES.PREFLIGHT_WARNINGS]),
  ];
  const warnings = current ? dedupeMessages(messages.filter(({ source }) => source !== 'px4')) : [];
  const historyCutoff = getDroneReferenceNowMs(drone, nowMs) - 120_000;
  const recentMessages = dedupeMessages(messages.filter(({ source, timestamp }) => source === 'px4' && timestamp >= historyCutoff));
  const checks = current && Array.isArray(drone?.[FIELD_NAMES.READINESS_CHECKS])
    ? drone[FIELD_NAMES.READINESS_CHECKS].filter((check) => check?.id && check.id !== 'px4')
      .map((check) => check.id === 'system' ? { ...check, detail: describeMdsObservation(check.detail) } : check)
    : [];
  const reported = drone?.[FIELD_NAMES.READINESS_STATUS];
  const status = !current || !reported || reported === 'unknown' ? 'unknown'
    : warnings.length || reported === 'warning' ? 'warning' : 'ready';

  return {
    status,
    summary: status === 'unknown' ? 'MDS telemetry observations unavailable'
      : warnings[0]?.message || 'No MDS telemetry flags',
    statusLabel: STATUS_LABELS[status],
    warnings,
    recentMessages,
    checks,
    issueCount: warnings.length,
    isReady: status === 'ready',
    updatedAt,
  };
}
