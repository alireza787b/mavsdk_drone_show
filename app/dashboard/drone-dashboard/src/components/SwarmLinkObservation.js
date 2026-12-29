import React from 'react';
import useBriefLossGrace from '../hooks/useBriefLossGrace';
import { FaArrowLeft, FaClock, FaQuestionCircle, FaUnlink } from 'react-icons/fa';

const states = {
  fresh: { label: 'Receiving updates', Icon: FaArrowLeft },
  delayed: { label: 'Updates delayed', Icon: FaClock },
  missing: { label: 'Updates missing', Icon: FaUnlink },
  unknown: { label: 'Unknown', Icon: FaQuestionCircle },
};

export function readLeaderLink(member, commandId, nowMs) {
  const observation = member.link_observation;
  if (String(member.follow) === '0') return null;
  if (!observation) return { state: 'unknown' };
  const current = member.available === true
    && String(observation.hw_id) === String(member.hw_id)
    && String(observation.leader_hw_id) === String(member.follow)
    && observation.session_id && (!commandId || observation.session_id === commandId)
    && Number.isFinite(nowMs) && Number.isFinite(observation.valid_until_ms)
    && nowMs < observation.valid_until_ms && Object.prototype.hasOwnProperty.call(states, observation.state);
  return current ? observation : { state: 'unknown' };
}

export function LeaderLinkMark({ id, follow, observation }) {
  const state = observation?.state;
  const { label, Icon } = states[state] || states.fresh;
  const description = `Leader H${follow}${state ? ` · ${label}` : ''}`;
  return <span id={id} className={`swarm-diagram__relationship swarm-diagram__link is-${state || 'idle'}`}
    title={description}>
    <Icon aria-hidden="true" /><span aria-hidden="true">H{follow}</span>
    <span className="swarm-visually-hidden">{description}</span>
  </span>;
}

function milliseconds(value) {
  if (!Number.isFinite(value) || value < 0) return 'Unknown';
  return value < 1000 ? `${Math.round(value)} ms` : `${(value / 1000).toFixed(1)} s`;
}

export function LeaderLinkDetails({ follow, observation: currentObservation, holding: currentHolding = null }) {
  const { value: display, retained } = useBriefLossGrace({ observation: currentObservation, holding: currentHolding, receivedAtMs: Date.now() },
    !currentObservation || currentObservation.state === 'unknown', String(follow));
  if (String(follow) === '0') return null;
  const { observation, holding: previousHolding } = display;
  const holding = currentHolding === null ? previousHolding : currentHolding;
  const retainedElapsed = retained ? Math.max(0, Date.now() - display.receivedAtMs) : 0;
  const state = observation?.state || 'unknown';
  const stamp = new Date(observation?.observed_at_ms);
  const sampledAt = state !== 'unknown' && Number.isFinite(observation?.observed_at_ms)
    && Number.isFinite(stamp.getTime()) ? stamp.toISOString() : null;
  const reportedCounters = [
    ['Accepted updates', observation?.accepted], ['Rejected updates', observation?.rejected],
    ['Duplicate updates', observation?.duplicate], ['Fallback attempts', observation?.fallback_attempts],
  ].filter(([, value]) => Number.isFinite(value));
  return <section className="swarm-diagram__link-detail" aria-label="Leader link">
    <h4>Link to H{follow} <small>{(states[state] || states.unknown).label}</small></h4>
    {holding && state === 'fresh' && <p role="status">Leader data restored · aircraft still holding. Following has not resumed.</p>}
    {sampledAt && <time dateTime={sampledAt} title={sampledAt}>Sampled {sampledAt.slice(11, 19)} UTC</time>}
    {state !== 'unknown' && <dl>
      <dt>Position age</dt><dd>{milliseconds(Number.isFinite(observation.position_age_ms) ? observation.position_age_ms + retainedElapsed : null)}</dd>
      <dt>Heading age</dt><dd>{milliseconds(Number.isFinite(observation.heading_age_ms) ? observation.heading_age_ms + retainedElapsed : null)}</dd>
      <dt>Longest update gap</dt><dd>{milliseconds(observation.max_gap_ms)}</dd>
      <dt>Source</dt><dd>{{ ws: 'Live stream', 'http-fallback': 'HTTP fallback', 'http-relay': 'HTTP relay' }[observation.transport] || 'Unknown'}</dd>
      <dt>Leader path</dt><dd>{{ preferred: 'Preferred address', backup: 'Backup address', gcs: 'Station relay', peer: 'Peer relay' }[observation.connection_path] || 'Unknown'}
        {observation.connection_path === 'peer' && observation.relay_hw_id != null && ` · H${observation.relay_hw_id}`}</dd>
      {Number.isFinite(observation.path_changed_at_ms) && Number.isFinite(observation.observed_at_ms) &&
        observation.path_changed_at_ms <= observation.observed_at_ms && <>
          <dt>Path age at sample</dt><dd>{milliseconds(observation.observed_at_ms - observation.path_changed_at_ms)}</dd>
        </>}

    </dl>}
    {state !== 'unknown' && reportedCounters.length > 0 && <details>
      <summary>Session counts</summary><dl>{reportedCounters.map(([name, value]) =>
        <React.Fragment key={name}><dt>{name}</dt><dd>{value}</dd></React.Fragment>)}</dl>
    </details>}
  </section>;
}
