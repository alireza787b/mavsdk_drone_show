import { useEffect, useMemo, useRef } from 'react';
import { getDroneReferenceNowMs } from '../../utilities/droneRuntimeStatus';

// Attention presentation only. Never feed these settled values into admission,
// telemetry clocks, map trust, availability, recipients or flight controllers.
export const LINK_ATTENTION_TIMING = Object.freeze({ promoteMs: 3000, recoverMs: 2000 });

function measurementTime(item, field, now) {
  const timestamp = field === 'gps' ? item.raw?.gps_raw_timestamp_ms
    : field === 'battery' ? item.raw?.battery_timestamp_ms
      : item.altitude?.report?.sources?.[item.altitude.source]?.timestamp_ms || item.raw?.global_position_timestamp_ms;
  const age = timestamp > 0 ? getDroneReferenceNowMs(item.raw, now) - timestamp
    : (item.runtime?.telemetryAgeSec ?? 0) * 1000;
  return now - Math.max(0, age);
}

export function settleLinkCondition(previous, present, now, immediate = false, timing = LINK_ATTENTION_TIMING) {
  if (present) {
    const since = previous?.present ? previous.since : now;
    const active = Boolean(immediate || previous?.active || now - since >= timing.promoteMs);
    return { present: true, since, recoverySince: null, active, phase: active ? 'active' : 'pending' };
  }
  if (previous?.active) {
    const recoverySince = previous.recoverySince ?? now;
    if (now - recoverySince < timing.recoverMs) return { ...previous, present: false, recoverySince, phase: 'recovering' };
  }
  return { present: false, active: false, phase: 'clear' };
}

export function fleetAttentionSnapshot(previous, model, resources) {
  const now = resources.nowMs;
  const old = previous?.at <= now ? previous : null;
  const telemetry = settleLinkCondition(old?.telemetry, Boolean(resources.telemetry.error), now,
    !resources.telemetry.response);
  const config = settleLinkCondition(old?.config, Boolean(resources.config.error), now,
    !resources.config.response);
  // Configuration refresh is low-rate: one failed refresh with a retained
  // roster is not an outage lasting until its next scheduled attempt.
  if (resources.config.response && resources.config.error && resources.config.consecutiveFailures === 1) {
    config.active = false;
    config.phase = 'pending';
  }
  const links = new Map();
  const aircraft = model.aircraft.map(item => {
    const source = JSON.stringify([item.raw?.ip, item.raw?.node_uuid, item.raw?.node_boot_status?.boot_id]);
    const history = old?.links.get(item.id);
    const previous = history?.source === source ? history : null;
    const issue = item.issues.find(row => row.key === 'telemetry');
    const link = settleLinkCondition(previous, Boolean(issue), now, issue?.tone === 'danger');
    const heartbeat = settleLinkCondition(previous?.heartbeat, Boolean(item.availability?.stale), now);
    const lastDisplay = item.current ? item : previous?.lastDisplay;
    const issues = item.issues.filter(row => row.key !== 'telemetry' || link.active);
    if (link.phase === 'recovering') issues.push({ key: 'telemetry', tone: 'warning', label: 'Link recovering' });
    const retainedFlight = link.phase === 'pending' && lastDisplay;
    if (retainedFlight && lastDisplay.flightCondition?.status === 'fault') {
      issues.push(...lastDisplay.issues.filter(row => row.key === 'native-flight' && !issues.some(issue => issue.key === row.key)));
    }
    const measurements = {};
    const retained = {};
    ['gps', 'altitude', 'battery'].forEach(field => {
      const observed = item[field];
      const cached = previous?.measurements?.[field];
      if (observed?.current) measurements[field] = { sample: observed, at: measurementTime(item, field, now) };
      else if (cached && now - cached.at < LINK_ATTENTION_TIMING.promoteMs) {
        measurements[field] = cached;
        retained[field] = { ...cached.sample, current: false, stale: true };
        if (field === 'altitude') retained[field].trustedForMap = false;
      }
    });
    links.set(item.id, { ...link, source, heartbeat, lastDisplay, measurements });
    const linkAttention = link.phase === 'clear' ? heartbeat.phase : link.phase;
    const presentation = retainedFlight || Object.keys(retained).length ? {
      ...item, ...retained, issues,
      flightState: retainedFlight ? lastDisplay.flightState : item.flightState,
      flightCondition: retainedFlight && lastDisplay.flightCondition
        ? { ...lastDisplay.flightCondition, retained: true } : item.flightCondition,
      current: item.current, armed: item.armed, runtime: item.runtime,
      availability: item.availability, network: item.network, position: item.position,
      preflight: item.preflight, linkAttention,
      flightMode: retainedFlight ? { ...lastDisplay.flightMode, current: false, stale: true } : item.flightMode,
      mission: retainedFlight ? { ...lastDisplay.mission, current: false, stale: true } : item.mission,
    } : null;
    return { ...item, issues, rawIssues: item.issues,
      presentation,
      linkAttention, attention: issues.length > 0 || item.preflight?.can_arm === false };
  });
  return { state: { at: now, telemetry, config, links }, telemetry, config,
    model: { ...model, aircraft, byId: new Map(aircraft.map(item => [item.id, item])),
      summary: { ...model.summary,
        airborne: aircraft.filter(item => (item.presentation || item).flightState === 'Airborne').length,
        grounded: aircraft.filter(item => (item.presentation || item).flightState === 'Grounded').length,
        attention: aircraft.filter(item => item.attention).length } } };
}

export default function useFleetAttention(model, resources) {
  const previous = useRef(null);
  const { nowMs } = resources;
  const { error: telemetryError, response: telemetryResponse } = resources.telemetry;
  const { error: configError, response: configResponse, consecutiveFailures: configFailures } = resources.config;
  const result = useMemo(() => fleetAttentionSnapshot(previous.current, model, {
    nowMs, telemetry: { error: telemetryError, response: telemetryResponse }, config: { error: configError, response: configResponse, consecutiveFailures: configFailures },
  }), [model, nowMs, telemetryError, telemetryResponse, configError, configResponse, configFailures]);
  // Commit history only after a committed render; abandoned React renders must
  // not advance warning/recovery clocks. The existing fleet tick drives time.
  useEffect(() => { previous.current = result.state; }, [result]);
  return result;
}
