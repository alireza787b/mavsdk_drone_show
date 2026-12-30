import React from 'react';
import { aircraftName } from '../utilities/aircraftName';
import { COMMAND_METADATA_BY_KEY } from '../constants/missionCatalog';
import '../styles/TakeoffProgress.css';

export const GROUND_OBSERVATION_MAX_AGE_MS = 5000;

function targetState(id, snapshot, member, elapsed, coordination) {
  const ack = snapshot?.ackDetails?.[id];
  const execution = snapshot?.executionDetails?.[id];
  const final = execution?.action_result?.final_vehicle_state;
  const target = coordination?.targets?.[id];
  const reason = execution?.action_result?.operator_message || target?.reason;
  if (ack?.delivery_state === 'rejected') {
    const update = 'mission: ' + COMMAND_METADATA_BY_KEY.UPDATE_CODE.value + ' (';
    return { label: 'Rejected', reason: ack.error_code === 'E203' && ack.error_detail?.includes(update)
      ? 'Software update still running' : ack.message };
  }
  if (final?.armed === false) return { label: 'Disarmed', reason };
  if (final?.outcome === 'held') return { label: 'Hold confirmed', reason };
  if (coordination?.phase === 'aborted') {
    if (coordination.release_at_unix_ms && target?.state === 'airborne') return { label: 'Airborne reported' };
    return { label: snapshot?.isTerminal ? 'Recovery unconfirmed' : 'Checking aircraft', reason };
  }
  if (execution?.success === false) return { label: 'Failed', reason };
  if (execution?.success === true) return { label: 'Airborne' };
  if (snapshot?.isTerminal && snapshot.outcome !== 'completed') return { label: 'Unconfirmed', reason };
  const age = member?.landed_state_age_ms;
  if (member?.available && member.armed && Number.isFinite(age) && age >= 0
      && age + elapsed < GROUND_OBSERVATION_MAX_AGE_MS) {
    if (member.landed_state === 2) return { label: 'Airborne' };
    if (member.landed_state === 3) return { label: 'Climbing' };
    if (member.landed_state === 1) return { label: 'Armed' };
  }
  if (snapshot?.trackingIssue) return { label: 'Unconfirmed' };
  if (target?.state) {
    const state = target.state.replaceAll('_', ' ');
    return { label: state[0].toUpperCase() + state.slice(1), reason };
  }
  return { label: 'Checking' };
}

// The coordinator's release decision is distinct from individual completion.
export function takeoffProgress(job, members, elapsed) {
  const { snapshot, payload, pending, uncertain, failure, cancelled } = job;
  const ids = payload.target_drone_ids;
  const coordination = cancelled || snapshot?.coordinatedTakeoff;
  const phase = coordination?.phase;
  const terminal = snapshot?.isTerminal;
  const targets = ids.map(id => {
    const member = members.find(m => String(m.hw_id ?? m.hw_ID) === id);
    const state = uncertain ? { label: pending ? 'Checking' : 'Unconfirmed' }
      : targetState(id, snapshot, member, elapsed, coordination);
    return { id, name: aircraftName(member || { hw_id: id }, members), ...state };
  });
  const airborne = targets.filter(t => t.label === 'Airborne').length;
  const all = label => targets.every(t => t.label === label);
  const successful = terminal && snapshot.outcome === 'completed' && phase !== 'aborted'
    && !targets.some(t => ['Failed', 'Rejected', 'Disarmed', 'Hold confirmed'].includes(t.label));
  const aborted = phase === 'aborted';
  const released = Boolean(coordination?.release_at_unix_ms);
  const canCancel = job.commandId && !job.releaseConflict && !terminal && !released && ['coordinated', 'best_effort'].includes(payload.takeoff_mode)
    && (!phase || ['checking', 'arming'].includes(phase)) && !airborne && !targets.some(t => t.label === 'Climbing');
  let title = 'Checking';
  if (failure) title = 'Takeoff not sent';
  else if (pending) title = pending;
  else if (uncertain) title = 'Receipt unconfirmed';
  else if (terminal && all('Rejected') && !released) title = 'Takeoff not started';
  else if (aborted && released) title = 'Partial launch';
  else if (aborted && !terminal) title = snapshot?.trackingIssue ? 'Cancellation unconfirmed' : 'Cancelling';
  else if (aborted && all('Disarmed')) title = 'Launch cancelled';
  else if (successful) title = 'Airborne';
  else if (terminal) title = airborne || snapshot.outcome === 'partial' ? 'Partial launch' : 'Check aircraft';
  else if (snapshot?.trackingIssue) title = 'Takeoff unconfirmed';
  else if (phase === 'arming') title = Number.isFinite(coordination.armed_count)
    ? 'Arming ' + coordination.armed_count + '/' + ids.length : 'Arming';
  else if (released || phase === 'released' || phase === 'airborne' || airborne || targets.some(t => t.label === 'Climbing')) {
    title = airborne === ids.length ? 'Confirming flight' : 'Climbing';
  } else if (targets.some(t => t.label === 'Armed')) title = 'Arming';
  else if (snapshot?.progress?.stage === 'executing') title = 'Taking off';
  const climbing = title === 'Climbing';
  const heights = members.filter(m => ids.includes(String(m.hw_id)) && m.available
    && Number.isFinite(m.relative_altitude_m) && Number.isFinite(m.global_position_age_ms)
    && m.global_position_age_ms >= 0 && m.global_position_age_ms + elapsed < GROUND_OBSERVATION_MAX_AGE_MS).map(m => m.relative_altitude_m);
  const measure = climbing && heights.length === ids.length
    ? Math.max(0, Math.min(...heights)).toFixed(1) + ' / ' + payload.takeoff_altitude + ' m' : null;
  return { title, canCancel, targets, successful, terminal, measure, reason: job.error || failure };
}

export default function TakeoffProgress({ info, job, onCancel, onCheck, onClose, compact = false }) {
  const { title, measure, targets, reason } = info;
  return <section className="takeoff-progress" aria-label="Takeoff progress">
    <strong className="takeoff-review__progress" role="status">{title}</strong>
    {job.snapshot?.coordinatedTakeoff?.timing_degraded && <small role="status">Liftoff times may vary</small>}
    {measure && <span title="Lowest reported relative altitude / takeoff height">{measure}</span>}
    {!compact && <ul>{targets.map(({ id, name, label, reason: detail }) =>
      <li key={id}>{name} · <span>{label}</span>{detail && <small>{detail}</small>}</li>)}</ul>}
    {compact && targets.filter(t => t.reason && ['Failed', 'Rejected', 'Unconfirmed', 'Recovery unconfirmed'].includes(t.label))
      .map(t => <small key={t.id}>{t.name} · {t.reason}</small>)}
    {reason && <span role="alert">{reason}</span>}
    {info.canCancel && <button className="operator-button operator-button--ghost" type="button"
      disabled={Boolean(job.pending)} onClick={onCancel}>Cancel launch</button>}
    {(job.uncertain || job.snapshot?.trackingIssue) && <button type="button"
      className="operator-button operator-button--ghost" disabled={Boolean(job.pending)} onClick={onCheck}>Check command</button>}
    {onClose && <button type="button" className="operator-button operator-button--ghost" onClick={onClose}>Close</button>}
  </section>;
}
