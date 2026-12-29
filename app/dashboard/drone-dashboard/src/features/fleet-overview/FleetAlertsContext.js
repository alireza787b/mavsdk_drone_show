import React, { createContext, useCallback, useContext, useMemo, useReducer } from 'react';

import { rehearsalEnabled, ReconnectRehearsalProvider, useReconnectRehearsal } from '../fleet-ops/ReconnectRehearsalContext';

export const FLEET_ALERT_LIMITS = Object.freeze({ aircraft: 100, perAircraft: 5, recent: 50 });
const MAX_ACTIVE = FLEET_ALERT_LIMITS.aircraft * FLEET_ALERT_LIMITS.perAircraft + 1;
const GCS_CONDITION = 'gcs:outage';
const CONFIG_CONDITION = 'gcs:configuration';
const PX4_ARMING = 'px4-arming:';
const LINK_CONDITIONS = new Set(['telemetry', 'boot']);
const FleetAlertsContext = createContext(null);

export function createFleetAlertsState() {
  return { active: [], heightReviews: [], recent: [], monitoring: false, sourceError: false, sourceRecovering: false,
    observedAtMs: null, nextEpisode: 1, omittedAircraft: 0, omittedConditions: 0 };
}

/** Local condition evidence only: not a server journal, readiness model or admission gate. */
export function fleetAlertsReducer(state, action) {
  if (action.type === 'source-unavailable') return { ...state, monitoring: false };
  if (action.type === 'seen') {
    const ids = new Set(action.ids || [action.id]);
    const acknowledge = episode => ids.has(episode.ackId) ? { ...episode, seen: true } : episode;
    return { ...state, active: state.active.map(acknowledge),
      heightReviews: state.heightReviews.map(review => ids.has(review.episodeId) ? { ...review, seen: true } : review) };
  }
  if (action.type !== 'snapshot' || !Number.isFinite(action.snapshot?.observedAtMs)) return state;
  const { aircraft = [], sourceError, sourceRecovering, configPhase, observedAtMs } = action.snapshot;
  if (state.observedAtMs !== null && observedAtMs < state.observedAtMs) return state;
  let nextEpisode = state.nextEpisode;
  const previous = new Map(state.active.map((episode) => [episode.condition, episode]));
  const changedCritical = [];
  const observe = (condition, fields) => {
    const existing = previous.get(condition);
    const escalated = fields.tone === 'danger' && (existing?.tone !== 'danger'
      || (fields.issueKey === 'battery' && fields.reason !== existing?.reason));
    if (fields.issueKey === 'battery' && existing?.tone === 'danger' && fields.tone !== 'danger') {
      changedCritical.push({ ...existing, id: `fleet-alert-${nextEpisode++}`, observed: false, clearedAtMs: observedAtMs });
    }
    const id = existing?.id || `fleet-alert-${nextEpisode++}`;
    return { ...existing, ...fields, condition, id,
      // Keep the episode stable through recovery. A delayed Clear all can only
      // acknowledge the revision that was displayed before an escalation.
      ackId: existing && escalated ? `fleet-ack-${nextEpisode++}` : existing?.ackId || id,
      firstObservedAtMs: existing?.firstObservedAtMs ?? observedAtMs,
      lastObservedAtMs: observedAtMs, clearedAtMs: null,
      seen: Boolean(existing?.seen && !escalated), observed: true };
  };
  if (sourceError && !sourceRecovering) {
    const outage = observe(GCS_CONDITION, { aircraftId: null, aircraftLabel: 'GCS',
      issueKey: 'outage', tone: 'danger', reason: 'Telemetry source unavailable' });
    return { ...state, heightReviews: [], monitoring: true, sourceError: true, sourceRecovering: false, observedAtMs, nextEpisode,
      active: [outage, ...state.active.filter((entry) => entry.condition !== GCS_CONDITION)
        .map((entry) => ({ ...entry, observed: false }))].slice(0, MAX_ACTIVE) };
  }

  const uniqueAircraft = new Map();
  (Array.isArray(aircraft) ? aircraft : []).forEach((item) => {
    if (typeof item?.id === 'string' && item.id && !uniqueAircraft.has(item.id)) uniqueAircraft.set(item.id, item);
  });
  const roster = uniqueAircraft;
  const incoming = new Map();
  if (configPhase === 'active' || configPhase === 'recovering') incoming.set(CONFIG_CONDITION, observe(CONFIG_CONDITION, {
    aircraftId: null, aircraftLabel: 'GCS', issueKey: 'configuration', tone: 'warning',
    reason: configPhase === 'recovering' ? 'Configuration link recovering'
      : 'Aircraft configuration could not refresh. Review targets before sending.',
  }));
  if (sourceError && sourceRecovering) incoming.set(GCS_CONDITION, observe(GCS_CONDITION, {
    aircraftId: null, aircraftLabel: 'GCS', issueKey: 'outage', tone: 'warning', reason: 'Telemetry source recovering',
  }));
  const truncated = new Set();
  let omittedConditions = 0;
  roster.forEach((item, id) => {
    const issues = new Map();
    if (item.preflight?.can_arm === false) {
      const { custom_mode: mode, label, mode: modeName } = item.preflight;
      const key = `${PX4_ARMING}${mode}`;
      issues.set(key, { key, label: `${label} · ${modeName}`, tone: 'danger', source: 'PX4' });
    }
    (Array.isArray(item.issues) ? item.issues : []).forEach((issue) => {
      if (typeof issue?.key !== 'string' || !issue.key || typeof issue.label !== 'string' || !issue.label.trim()) return;
      if (!item.current && !LINK_CONDITIONS.has(issue.key)) return;
      if (!issues.has(issue.key)) issues.set(issue.key, issue);
    });
    if (issues.size > FLEET_ALERT_LIMITS.perAircraft) truncated.add(id);
    omittedConditions += Math.max(0, issues.size - FLEET_ALERT_LIMITS.perAircraft);
    Array.from(issues.values()).slice(0, FLEET_ALERT_LIMITS.perAircraft).forEach((issue) => {
      const condition = JSON.stringify([id, issue.key]);
      incoming.set(condition, observe(condition, { aircraftId: id,
        aircraftLabel: typeof item.label === 'string' ? item.label : `Aircraft ${id}`,
        issueKey: issue.key, reason: issue.label.slice(0, 400), source: issue.source,
        tone: issue.tone === 'danger' ? 'danger' : 'warning' }));
    });
  });

  const cleared = [], retained = [];
  state.active.forEach((episode) => {
    if (incoming.has(episode.condition)) return;
    const item = roster.get(episode.aircraftId);
    // Only a matching native permit resolves a native denial.
    const hasClearingEvidence = episode.issueKey.startsWith(PX4_ARMING)
      ? item?.preflight?.can_arm === true && episode.issueKey === `${PX4_ARMING}${item.preflight.custom_mode}`
      : episode.issueKey === 'battery'
        ? item?.battery?.current && [1, 7].includes(item.battery.chargeState) && item.battery.faultBitmask === 0
      : episode.condition === GCS_CONDITION || episode.condition === CONFIG_CONDITION
        || (item && !truncated.has(item.id) && (item.current || LINK_CONDITIONS.has(episode.issueKey)));
    if (hasClearingEvidence) cleared.push({ ...episode, observed: false, clearedAtMs: observedAtMs });
    else retained.push({ ...episode, observed: false });
  });
  const active = [...incoming.values()];
  // Count all live aircraft. Only the retained, unconfirmed history is capped.
  const byAircraft = new Map();
  for (const entry of active) byAircraft.set(entry.aircraftId, (byAircraft.get(entry.aircraftId) || 0) + 1);
  const omittedIds = new Set();
  for (const episode of retained) {
    const count = byAircraft.get(episode.aircraftId) || 0;
    if ((!count && byAircraft.size >= FLEET_ALERT_LIMITS.aircraft) || count >= FLEET_ALERT_LIMITS.perAircraft) {
      omittedConditions += 1;
      if (!count) omittedIds.add(episode.aircraftId);
      continue;
    }
    byAircraft.set(episode.aircraftId, count + 1);
    active.push(episode);
  }
  const previousHeights = new Map(state.heightReviews.map(review => [review.id, review]));
  const heightReviews = (action.snapshot.heightReviews || []).filter(review => review.active
    || (!review.complete && previousHeights.has(review.id))).map(review => {
      // This advisory compares the whole formation. Sample jitter, ordering and
      // temporarily missing measurements do not change its membership.
      const prior = previousHeights.get(review.id);
      const members = new Set(review.ids);
      const sameGroup = prior && prior.ids.length === members.size && prior.ids.every(id => members.has(id));
      return { ...review, episodeId: sameGroup ? prior.episodeId : `fleet-height-${nextEpisode++}`,
        seen: Boolean(sameGroup && prior.seen) };
    });
  return { active, heightReviews,
    recent: [...cleared.reverse(), ...changedCritical.reverse(), ...state.recent].slice(0, FLEET_ALERT_LIMITS.recent),
    monitoring: true, sourceError: Boolean(sourceError), sourceRecovering: Boolean(sourceError && sourceRecovering), observedAtMs, nextEpisode,
    omittedAircraft: omittedIds.size,
    omittedConditions };
}

/** Remount with a runtime/operator key at the shell boundary to isolate sessions. */
export function FleetAlertsProvider({ children }) {
  const [state, dispatch] = useReducer(fleetAlertsReducer, undefined, createFleetAlertsState);
  const publishSnapshot = useCallback((snapshot) => dispatch({ type: 'snapshot', snapshot }), []);
  const sourceUnavailable = useCallback(() => dispatch({ type: 'source-unavailable' }), []);
  const markSeen = useCallback((ids) => dispatch({ type: 'seen', ids: [].concat(ids) }), []);
  const value = useMemo(() => ({ state, publishSnapshot, sourceUnavailable, markSeen }), [state, publishSnapshot, sourceUnavailable, markSeen]);
  if (rehearsalEnabled) return <ReconnectRehearsalProvider><BenchAlerts value={value}>{children}</BenchAlerts></ReconnectRehearsalProvider>;
  return <FleetAlertsContext.Provider value={value}>{children}</FleetAlertsContext.Provider>;
}

function BenchAlerts({ value, children }) {
  const { snapshot, sourceError } = useReconnectRehearsal();
  const bench = useMemo(() => {
    const conditions = [];
    for (const node of snapshot?.nodes || []) {
      const issue = {
        address: 'Review the reported address',
        identity: 'Inspect unknown identity',
        failed: node.error || 'Retry failed verification',
      }[node.state];
      if (issue) conditions.push({ node: node.id, issue });
    }
    return { conditions, stale: Boolean(sourceError) };
  }, [snapshot, sourceError]);
  const combined = useMemo(() => ({ ...value, bench }), [value, bench]);
  return <FleetAlertsContext.Provider value={combined}>{children}</FleetAlertsContext.Provider>;
}

export function useFleetAlerts() {
  const context = useContext(FleetAlertsContext);
  if (!context) throw new Error('useFleetAlerts requires FleetAlertsProvider');
  return context;
}
