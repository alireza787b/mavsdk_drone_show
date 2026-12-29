import React, { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import { FaRegBell, FaCheckDouble } from 'react-icons/fa';
import useObservationClock from '../../hooks/useObservationClock';
import AircraftConditionList from './AircraftConditionList';
import FleetHeightReviews from './FleetHeightReviews';
import { useFleetAlerts } from './FleetAlertsContext';
import { ALERT_LEVELS, distinctAlertConditions } from './fleetAlertPresentation';
import './FleetAlertsPanel.css';

const RECENT_OBSERVATION_MS = 5000;
function ageLabel(timestamp, now) {
  const seconds = Math.max(0, Math.floor((now - timestamp) / 1000));
  return seconds < 60 ? `${seconds}s ago` : `${Math.floor(seconds / 60)}m ago`;
}

function groupConditions(entries) {
  const groups = new Map();
  for (const item of distinctAlertConditions(entries)) {
    const key = JSON.stringify([item.source, item.reason, item.tone]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  return [...groups.values()];
}

function GroupedConditions({ groups, label, renderEntry, current = false }) {
  return <ul aria-label={label}>{groups.map(group => group.length === 1
    ? renderEntry(group[0]) : <li key={JSON.stringify([group[0].source, group[0].reason, group[0].tone])}>
      <details><summary>{group[0].reason} · {group.length} aircraft{current && group.some(row => !row.seen) && ' · New'}</summary>
        <AircraftConditionList label={group[0].reason} entries={group} renderEntry={row => renderEntry(row)} />
      </details></li>)}</ul>;
}

function AlertsDialog({ state, bench, markSeen, onClose, now, recentObservation, groups, heights, clear }) {
  const ref = useRef(null);
  const titleId = useId();
  useEffect(() => {
    const previous = document.activeElement;
    const element = ref.current;
    if (element.showModal) element.showModal();
    else element.setAttribute('open', '');
    element.querySelector('button')?.focus();
    return () => { element.close?.(); if (previous?.isConnected) previous.focus(); };
  }, []);
  const lastObserved = state.active.filter(episode => !recentObservation || !episode.observed);
  const entry = (episode, current = false) => <li key={episode.id} className={`fleet-alerts__entry tone-${episode.tone}`}>
    <div><strong>{episode.aircraftLabel}{episode.aircraftId && ` · H${episode.aircraftId}`}</strong>
      <span>{episode.reason}</span>{episode.source && <small>Source: {episode.source}</small>}
      {current && !episode.seen && <small>New</small>}
      <small>{episode.clearedAtMs ? 'Clear observed' : 'Last observed'} {ageLabel(episode.clearedAtMs ?? episode.lastObservedAtMs, now)}</small></div>
    <div className="fleet-alerts__entry-actions">
      {episode.aircraftId && <Link to={`/?aircraft=${encodeURIComponent(episode.aircraftId)}`} onClick={onClose} aria-label={`Open aircraft H${episode.aircraftId}`}>Open aircraft</Link>}
      {current && (episode.seen ? <span>Seen</span> : <button type="button" aria-label={`Clear ${episode.aircraftLabel} ${episode.reason}`} onClick={() => markSeen(episode.ids)}>Clear</button>)}
    </div>
  </li>;
  return <dialog ref={ref} className="fleet-alerts__dialog" aria-labelledby={titleId}
    onCancel={(event) => { event.preventDefault(); onClose(); }} onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <header><h2 id={titleId}>Fleet alerts</h2><button type="button" onClick={onClose} aria-label="Close fleet alerts">×</button></header>
    <div className="fleet-alerts__scope">Clear marks notices seen. Conditions stay visible.
      {clear && <button type="button" onClick={clear}>Clear all alerts</button>}</div>
    {bench?.conditions.length > 0 && <section><h3>Reconnect rehearsal{bench.stale ? ' · last observed' : ''}</h3>
      <ul>{bench.conditions.map(item => <li key={item.node} className="fleet-alerts__entry tone-warning">
        <div><strong>{item.node}</strong><span>{item.issue}</span></div>
        <Link to={'/fleet-ops?bench=' + encodeURIComponent(item.node)} onClick={onClose}>Inspect {item.node}</Link>
      </li>)}</ul></section>}
    {!recentObservation && state.observedAtMs !== null && <p>Last observed {ageLabel(state.observedAtMs, now)} · not live.</p>}
    {!recentObservation && state.sourceError && <p>Last observed: telemetry source unavailable.</p>}
    {!!(state.omittedAircraft || state.omittedConditions) && <p>{state.omittedAircraft} additional aircraft and {state.omittedConditions} conditions omitted from this bounded view.</p>}
    {ALERT_LEVELS.map(([tone, label]) => {
      const matching = groups.filter(group => group[0].tone === tone);
      return matching.length > 0 && <section key={tone}><h3 className={`tone-${tone}`}>{label} · {matching.length}</h3>
        <GroupedConditions current groups={matching} label={label} renderEntry={episode => entry(episode, true)} /></section>;
    })}
    {heights.map(review => <div key={review.episodeId}>
      <FleetHeightReviews reviews={[review]} />
      {review.seen ? 'Seen' : <button type="button" onClick={() => markSeen(review.episodeId)}>Clear height notice</button>}
    </div>)}
    {lastObserved.length > 0 && <details><summary>Last observed · not current · {lastObserved.length}</summary>
      <GroupedConditions groups={groupConditions(lastObserved)} label="Last-observed conditions" renderEntry={entry} /></details>}
    {recentObservation && <FleetHeightReviews reviews={state.heightReviews.filter(review => !review.active)} />}
    {!bench?.conditions.length && !state.active.length && !state.heightReviews.length && <p>{recentObservation && !state.sourceError ? 'No conditions reported.' : 'No conditions recorded in this session.'}</p>}
    {state.recent.length > 0 && <details><summary>Recently cleared · {state.recent.length}</summary><ul aria-label="Recently cleared conditions">{state.recent.map(episode => entry(episode))}</ul></details>}
  </dialog>;
}

export default function FleetAlertsPanel({ className = '', onOpen, clearOtherNotices }) {
  const { state, bench, markSeen } = useFleetAlerts();
  const [open, setOpen] = useState(false);
  const now = useObservationClock();
  const descriptionId = useId();
  const recentObservation = state.monitoring && state.observedAtMs !== null && now - state.observedAtMs <= RECENT_OBSERVATION_MS;
  const current = recentObservation ? state.active.filter(episode => episode.observed) : [];
  const heights = recentObservation ? state.heightReviews.filter(review => review.active) : [];
  const groups = groupConditions(current);
  const newIds = [...current.filter(row => !row.seen).map(row => row.ackId), ...heights.filter(row => !row.seen).map(row => row.episodeId)];
  const clear = newIds.length ? () => markSeen(newIds) : null;
  const cautions = heights.length + (bench?.conditions.length || 0);
  const count = groups.length + cautions;
  const levels = ALERT_LEVELS.map(([tone, label, Icon]) => ({
    tone, label, Icon, total: groups.filter(group => group[0].tone === tone).length + (tone === 'warning' ? cautions : 0),
  })).filter(level => level.total > 0);
  const title = groups.slice(0, 3).map(group => `${group[0].reason} · ${group.length > 1 ? group.length + ' aircraft' : group[0].aircraftLabel}`).join('\n');
  return <div className={`fleet-alerts ${className}`}>
    <button type="button" className="fleet-alerts__trigger" title={title || 'Fleet alerts'}
      aria-label={bench ? `Fleet alerts (${count})` : count ? `Alerts ${count}` : 'Alerts'} aria-haspopup="dialog" aria-expanded={open} aria-describedby={descriptionId}
      onClick={() => { onOpen?.(); setOpen(true); }}>
      {!count && <><FaRegBell aria-hidden="true" /><span className="strip-label">Alerts</span></>}
      {levels.map(({ tone, label, Icon, total }) => <span key={tone} className={`fleet-alerts__level tone-${tone}`}>
        <Icon aria-hidden="true" /><span className="strip-label">{label}</span> {total}</span>)}
      {!!newIds.length && <small className="fleet-alerts__new">New</small>}
      {!recentObservation && state.observedAtMs !== null && <small>Last observed</small>}
    </button>
    <span id={descriptionId} hidden>{levels.map(({ label, total }) => `${label} ${total}. `)}
      {newIds.length > 0 && 'New. '}{!recentObservation && state.observedAtMs !== null && 'Last observed.'}</span>
    {(clear || clearOtherNotices) && <button type="button" className="fleet-alerts__clear" title="Mark all notices seen. Operations continue."
      aria-label="Clear all notices" onClick={() => { clear?.(); clearOtherNotices?.(); }}><FaCheckDouble aria-hidden="true" /><span className="strip-label">Clear all</span></button>}
    {open && createPortal(<AlertsDialog {...{ state, bench, markSeen, now, recentObservation, groups, heights, clear }} onClose={() => setOpen(false)} />, document.body)}
  </div>;
}
