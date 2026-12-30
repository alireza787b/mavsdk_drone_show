import React, { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import PropTypes from 'prop-types';
import { Link, useLocation } from 'react-router-dom';
import { FiActivity, FiChevronDown, FiX } from 'react-icons/fi';
import useDialogScrollLock from '../hooks/useDialogScrollLock';
import useObservationClock from '../hooks/useObservationClock';

import { useCommandActivity } from '../contexts/CommandActivityContext';
import { DRONE_MISSION_TYPES } from '../constants/droneConstants';
import { formatCommandTargetIssue } from '../utilities/commandLifecycleFeedback';
import '../styles/CommandActivityPanel.css';

const MAX_COMMANDS = 8;
const MAX_TARGET_ISSUES = 8;
const MISSION_ROUTES = {
  [DRONE_MISSION_TYPES.DRONE_SHOW_FROM_CSV]: '/drone-show',
  [DRONE_MISSION_TYPES.SMART_SWARM]: '/swarm-design',
  [DRONE_MISSION_TYPES.CUSTOM_CSV_DRONE_SHOW]: '/custom-show',
  [DRONE_MISSION_TYPES.SWARM_TRAJECTORY]: '/swarm-trajectory',
  [DRONE_MISSION_TYPES.QUICKSCOUT]: '/quickscout',
};
const OUTCOME_LABELS = {
  completed: 'Complete', partial: 'Partial result', failed: 'Failed',
  timeout: 'Outcome unconfirmed', cancelled: 'Cancelled', superseded: 'Replaced',
};

function targetIds(monitor) {
  return [...new Set((monitor?.targetDrones || []).map(String).filter((id) => id.trim()))];
}

function completedSuccessor(monitor, ids, byId) {
  if (!monitor?.isTerminal || !['failed', 'superseded'].includes(monitor.outcome)
      || !ids.length || monitor.trackingIssue || monitor.lateEvidence) return null;
  const next = byId.get(monitor.supersededBy?.[ids[0]]);
  if (!next?.isTerminal || next.outcome !== 'completed' || next.trackingIssue || next.releaseIssue
      || next.targetIssueCount || next.targetIssues?.length) return null;
  const targets = new Set(targetIds(next));
  return ids.every(id => monitor.supersededBy[id] === next.commandId && targets.has(id)) ? next : null;
}

function targetCountLabel(monitor) {
  const count = targetIds(monitor).length;
  return count ? `${count} aircraft` : 'Targets not reported';
}

function stageLabel(monitor) {
  if (monitor.trackingIssue) return monitor.trackingIssue === 'timeout' ? 'Outcome unconfirmed' : 'Tracking unavailable';
  if (monitor.lateEvidence?.label) return monitor.lateEvidence.label;
  return monitor.releaseIssue || OUTCOME_LABELS[monitor.outcome] || OUTCOME_LABELS[monitor.progress?.stage]
    || monitor.progress?.label || 'Awaiting command status';
}

function monitorTone(monitor) {
  if (monitor.completedSwarmReturnId || monitor.activeSwarmReturnId) return 'neutral';
  if (monitor.outcome === 'failed' || monitor.progress?.stage === 'failed') return 'danger';
  if (monitor.trackingIssue || ['partial', 'timeout'].includes(monitor.outcome)
    || ['partial', 'timeout'].includes(monitor.progress?.stage)) return 'warning';
  if (monitor.outcome === 'superseded') return 'neutral';
  return Number(monitor.targetIssueCount || 0) > 0 || monitor.targetIssues?.length ? 'warning' : 'neutral';
}

function commandReport(text, fallback = 'Technical details') {
  if (!/Legacy std(out|err) \(diagnostic only\)/i.test(text)) return text;
  return <details><summary>{fallback}</summary>{text}</details>;
}

function updatedLabel(timestamp, now) {
  if (!Number.isFinite(timestamp) || timestamp <= 0) return null;
  const time = new Date(timestamp);
  if (!Number.isFinite(time.getTime())) return null;
  const today = time.toDateString() === new Date(now).toDateString();
  return time.toLocaleString(undefined, {
    ...(today ? {} : { day: 'numeric', month: 'short' }),
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  });
}

// Read-only projection: flight actions and receipt recovery belong to the
// owning workspace. No second transaction manager, journal or fleet polling.
export default function CommandActivityPanel({ className = '', open, onToggle }) {
  const { commandMonitors = [], commandHistory = [], newResults = [], clearResults, activeObservation } = useCommandActivity();
  const now = useObservationClock();
  const { pathname } = useLocation();
  // Allow the existing 2 s refresh and 10 s request deadline. A stale read
  // changes only this caption, never the tracked command or its outcome.
  const stale = activeObservation && now - activeObservation.receivedAtMs > 12000;
  const displayStage = row => stale && !row.isTerminal && !row.trackingIssue ? 'Status unavailable' : stageLabel(row);
  const panelId = useId();
  const [localOpen, setLocalOpen] = useState(false);
  const expanded = open ?? localOpen;
  useDialogScrollLock(expanded);
  const [history, setHistory] = useState(false);
  const [limit, setLimit] = useState(MAX_COMMANDS);
  const [selectedId, setSelectedId] = useState(null);
  const trigger = useRef(null);
  const panel = useRef(null);
  const currentButton = useRef(null);
  useEffect(() => {
    if (!expanded) return undefined;
    const dialog = panel.current;
    const opener = trigger.current;
    if (dialog.showModal) dialog.showModal();
    else dialog.setAttribute('open', '');
    dialog.querySelector('button').focus({ preventScroll: true });
    return () => {
      dialog.close?.();
      if (opener?.isConnected) opener.focus({ preventScroll: true });
    };
  }, [expanded]);
  const switchList = next => {
    setHistory(next);
    setLimit(MAX_COMMANDS);
    setSelectedId(null);
  };
  const toggle = () => {
    if (!expanded) switchList(false);
    if (onToggle) onToggle();
    else setLocalOpen(!expanded);
  };
  const clear = rows => {
    clearResults(rows);
    setSelectedId(null);
    currentButton.current?.focus({ preventScroll: true });
  };
  const seen = new Set();
  const current = [...commandMonitors.filter(row => !row.isTerminal), ...newResults].filter(monitor => {
    if (!monitor?.commandId || seen.has(monitor.commandId)) return false;
    seen.add(monitor.commandId);
    return true;
  });
  const archived = commandHistory.filter(row => !seen.has(row.commandId));
  const byId = new Map([...archived, ...current].map(row => [row.commandId, row]));
  const matching = history ? archived : current;
  const monitors = matching.slice(0, limit);
  const active = current.filter(row => !row.isTerminal);
  const attentionCount = current.filter(row => monitorTone(row) !== 'neutral').length;
  const review = attentionCount === 1 ? '1 needs review' : `${attentionCount} need review`;
  const leading = active[0] || newResults.find(row => monitorTone(row) !== 'neutral') || newResults[0];
  const inline = pathname === '/swarm-design' && leading && !stale && !leading.isTerminal && !leading.trackingIssue
    && (leading.originPath === pathname || MISSION_ROUTES[leading.missionType] === pathname);
  const completed = leading?.progress?.completed;
  const total = targetIds(leading).length;
  const measured = !stale && !leading?.isTerminal && completed > 0 && total >= completed;
  const successor = completedSuccessor(leading, targetIds(leading), byId);
  const status = successor && leading.outcome === 'failed'
    ? leading.releaseIssue
      ? `${successor.commandLabel} complete · Earlier ${leading.releaseIssue.replace(/^Release/, 'release')}`
      : `Earlier ${leading.commandLabel} failed · ${successor.commandLabel} complete`
    : !inline && leading
    ? `${leading.commandLabel} · ${displayStage(leading)}${measured ? ` · ${completed}/${total}` : ''}` : '';

  return (
    <section className={`command-activity ${attentionCount ? 'command-activity--attention' : ''} ${className}`}
      aria-label="Command activity">
      <button ref={trigger} type="button" className="command-activity__toggle" aria-haspopup="dialog" aria-expanded={expanded}
        aria-controls={expanded ? panelId : undefined} aria-label={`Activity${status ? ' · ' + status : ''}${attentionCount ? ' · ' + review : ''}`} title={status || 'Command activity and history'}
        onClick={toggle}>
        <FiActivity aria-hidden="true" /><strong className="strip-label">Activity</strong>
        {(active.length > 1 || (inline && active.length > 0)) && <span>{active.length} {active.length === 1 ? 'command' : 'commands'} active</span>}
        {attentionCount > 0 && <span className="command-activity__counts">{review}</span>}
        {!!newResults.length && !attentionCount && <span className="command-activity__counts">{newResults.length} new</span>}
        <span className="command-activity__latest" aria-live="polite">{status}</span>
      </button>
      {expanded && createPortal(<dialog id={panelId} ref={panel} className="command-activity__panel"
        aria-labelledby={`${panelId}-title`}
        onCancel={event => { event.preventDefault(); toggle(); }}
        onClick={event => { if (event.target === event.currentTarget) toggle(); }}>
        <header className="command-activity__header">
          <h2 id={`${panelId}-title`}>Command activity</h2>
          <button type="button" className="command-activity__action" onClick={toggle}>Close <FiX aria-hidden="true" /></button>
        </header>
        <div className="command-activity__tabs">
          <button ref={currentButton} type="button" className="command-activity__action" aria-pressed={!history}
            onClick={() => switchList(false)}>{active.length || !current.length ? 'Current' : 'Review'} · {current.length}</button>
          <button type="button" className="command-activity__action" aria-pressed={history}
            onClick={() => switchList(true)}>History · {archived.length}</button>
          {!history && newResults.length > 1 && <button type="button" className="command-activity__action"
            aria-label="Clear all results" onClick={() => clear(newResults)}>Clear all</button>}
        </div>
        <div key={history ? 'history' : 'current'} className="command-activity__scroll">
        {!monitors.length && <p className="command-activity__empty">{history ? 'No earlier commands.' : 'No current commands.'}</p>}
        {monitors.length > 0 && <ol className="command-activity__list" aria-label="Recent command activity">
          {monitors.map((monitor) => {
            const ids = targetIds(monitor);
            const next = completedSuccessor(monitor, ids, byId);
            const handoff = monitor.completedSwarmReturnId ? 'Swarm Return complete'
              : monitor.activeSwarmReturnId ? 'Handed over to Swarm Return' : null;
            const requests = new Map();
            for (const id of ids) {
              const request = monitor.supersededBy?.[id];
              if (typeof request === 'string') requests.set(request, [...(requests.get(request) || []), `H${id}`]);
            }
            const earlierFailure = next && monitor.outcome === 'failed';
            const failedIds = ids.filter(id => monitor.executionDetails?.[id]?.outcome === 'failed');
            const issues = (monitor.targetIssues || []).slice(0, MAX_TARGET_ISSUES);
            const issueCount = Math.max(issues.length, Number(monitor.targetIssueCount || 0));
            const missionRoute = MISSION_ROUTES[monitor.missionType];
            const selected = selectedId === monitor.commandId;
            const updated = updatedLabel(monitor.updatedAtMs, now);
            return <li key={monitor.commandId} className={`command-activity__item command-activity__item--${monitorTone(monitor)}`}>
              <h3><button type="button" className="command-activity__summary" aria-expanded={selected}
                onClick={() => setSelectedId(selected ? null : monitor.commandId)}>
                <span className="command-activity__name">{monitor.commandLabel}</span>
                <span className="command-activity__stage">{handoff || (earlierFailure ? monitor.releaseIssue || 'Earlier failure'
                  : next ? `Followed by ${next.commandLabel}` : displayStage(monitor))}</span>
                <FiChevronDown aria-hidden="true" />
                <span className="command-activity__meta">{updated && <>{updated} · </>}{targetCountLabel(monitor)}
                  {!next && !handoff && issueCount > 0 && ` · ${issueCount} affected`}</span>
              </button></h3>
              {(!handoff && !next && !issues.length && monitor.errorSummary) && <div className="command-activity__reason">{commandReport(monitor.errorSummary)}</div>}
              {selected && <div className="command-activity__details">
                <p>Targets: {ids.length ? ids.map(id => `H${id}`).join(', ') : 'Not reported'}</p>
                {handoff ? <p>All {ids.length} aircraft released control for Swarm Return.</p> : next ? <>
                  {earlierFailure && !monitor.releaseIssue && failedIds.length > 0 && <p>Earlier failure · {failedIds.map(id => `H${id}`).join(', ')}</p>}
                  <p>{next.commandLabel} completed for {ids.length === 1 ? 'this aircraft' : `all ${ids.length} aircraft`}.</p>
                  {earlierFailure && <details>
                    <summary>Original report</summary>
                    <p>{monitor.errorSummary || monitor.progress?.message}</p>
                    {issues.map((issue, index) => <p key={index}>{formatCommandTargetIssue(issue, { includeStage: true })}</p>)}
                    {issueCount > issues.length && <p>{issueCount - issues.length} additional affected aircraft.</p>}
                  </details>}
                </> : <>
                  {[...requests].map(([request, targets]) => <p key={request}>
                    {targets.join(', ')} · Newer request · delivery unconfirmed by this record
                  </p>)}
                  {issues.length > 0 && monitor.errorSummary && <div>{commandReport(monitor.errorSummary)}</div>}
                  {monitor.progress?.message && monitor.progress.message !== monitor.errorSummary && <div>{commandReport(monitor.progress.message)}</div>}
                  {monitor.lateEvidence?.message && monitor.lateEvidence.message !== monitor.progress?.message
                    && <p>{monitor.lateEvidence.message}</p>}
                  {issues.length > 0 && <ul>{issues.map((issue, index) => <li key={`${issue.droneId}-${index}`}>
                    {commandReport(formatCommandTargetIssue(issue, { includeStage: true }),
                      `H${issue.droneId} · ${issue.stageLabel || 'Command'} failed`)}
                  </li>)}</ul>}
                  {issueCount > issues.length && <p>{issueCount - issues.length} additional affected aircraft.</p>}
                </>}
                <details>
                  <summary>Command details</summary>
                  <p>Command <code>{monitor.commandId}</code></p>
                  {[...requests].map(([request, targets]) => <p key={request}>
                    {targets.join(', ')} · Next command <code>{request}</code>
                  </p>)}
                  {handoff && <p>{monitor.errorSummary || monitor.progress?.message}</p>}
                </details>
                <div className="command-activity__actions">
                  <Link className="command-activity__action" to={missionRoute || '/'} onClick={toggle}
                    aria-label={`${missionRoute ? 'Open mission workspace' : 'Open fleet controls'} for ${monitor.commandLabel}`}>
                    {missionRoute ? 'Open mission workspace' : 'Open fleet controls'}
                  </Link>
                  {monitor.isTerminal && !history && <button type="button" className="command-activity__action"
                    aria-label={`Clear ${monitor.commandLabel}`} onClick={() => clear([monitor])}>Clear</button>}
                </div>
              </div>}
            </li>;
          })}
        </ol>}
        {matching.length > limit && <button type="button" className="command-activity__action"
          onClick={() => setLimit(limit + MAX_COMMANDS)}>Show more commands</button>}
        </div>
      </dialog>, document.body)}
    </section>
  );
}

CommandActivityPanel.propTypes = { className: PropTypes.string, open: PropTypes.bool, onToggle: PropTypes.func };
