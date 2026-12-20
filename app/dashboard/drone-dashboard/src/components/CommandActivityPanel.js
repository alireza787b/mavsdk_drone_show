import React, { useId, useState } from 'react';
import PropTypes from 'prop-types';
import { Link } from 'react-router-dom';
import { FiActivity } from 'react-icons/fi';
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

function targetCountLabel(monitor) {
  const count = targetIds(monitor).length;
  return count ? `${count} aircraft` : 'Targets not reported';
}

function stageLabel(monitor) {
  if (monitor.trackingIssue) return monitor.trackingIssue === 'timeout' ? 'Outcome unconfirmed' : 'Tracking unavailable';
  return OUTCOME_LABELS[monitor.outcome] || OUTCOME_LABELS[monitor.progress?.stage]
    || monitor.progress?.label || 'Awaiting command status';
}

function monitorTone(monitor) {
  if (monitor.outcome === 'failed' || monitor.progress?.stage === 'failed') return 'danger';
  if (monitor.trackingIssue || ['partial', 'timeout'].includes(monitor.outcome)
    || ['partial', 'timeout'].includes(monitor.progress?.stage)) return 'warning';
  if (monitor.outcome === 'superseded') return 'neutral';
  return Number(monitor.targetIssueCount || 0) > 0 || monitor.targetIssues?.length ? 'warning' : 'neutral';
}

// Read-only projection: flight actions and receipt recovery belong to the
// owning workspace. No second transaction manager, journal or fleet polling.
export default function CommandActivityPanel({ className = '', open, onToggle }) {
  const { commandMonitors = [], commandHistory = [], newResults = [], clearResults, activeObservation } = useCommandActivity();
  const now = useObservationClock();
  // Allow the existing 2 s refresh and 10 s request deadline. A stale read
  // changes only this caption, never the tracked command or its outcome.
  const stale = activeObservation && now - activeObservation.receivedAtMs > 12000;
  const displayStage = row => stale && !row.isTerminal && !row.trackingIssue ? 'Status unavailable' : stageLabel(row);
  const panelId = useId();
  const [localOpen, setLocalOpen] = useState(false);
  const expanded = open ?? localOpen;
  const [history, setHistory] = useState(false);
  const [limit, setLimit] = useState(MAX_COMMANDS);
  const seen = new Set();
  const current = [...commandMonitors.filter(row => !row.isTerminal), ...newResults].filter(monitor => {
    if (!monitor?.commandId || seen.has(monitor.commandId)) return false;
    seen.add(monitor.commandId);
    return true;
  });
  const archived = commandHistory.filter(row => !seen.has(row.commandId));
  const matching = history ? archived : current;
  const monitors = matching.slice(0, limit);
  const active = current.filter(row => !row.isTerminal);
  const attentionCount = current.filter(row => monitorTone(row) !== 'neutral').length;
  const leading = active[0] || newResults.find(row => monitorTone(row) !== 'neutral') || newResults[0];
  const completed = leading?.progress?.completed;
  const total = targetIds(leading).length;
  const measured = !stale && !leading?.isTerminal && completed > 0 && total >= completed;
  const status = leading && `${leading.commandLabel} · ${displayStage(leading)}${measured ? ` · ${completed}/${total}` : ''}`;

  return (
    <section className={`command-activity ${attentionCount ? 'command-activity--attention' : ''} ${className}`}
      aria-label="Command activity">
      <button type="button" className="command-activity__toggle" aria-expanded={expanded}
        aria-controls={panelId} aria-label={`Activity${status ? ' · ' + status : ''}${attentionCount ? ' · ' + attentionCount + ' need review' : ''}`} title={status || 'Command activity and history'}
        onClick={() => { setLimit(MAX_COMMANDS); setHistory(false); if (onToggle) onToggle(); else setLocalOpen(!expanded); }}>
        <FiActivity aria-hidden="true" /><strong className="strip-label">Activity</strong>
        {active.length > 1 && <span>{active.length} active</span>}
        {attentionCount > 0 && <span className="command-activity__counts">{attentionCount} need review</span>}
        {!!newResults.length && !attentionCount && <span className="command-activity__counts">{newResults.length} new</span>}
        <span className="command-activity__latest" aria-live="polite">{status}</span>
      </button>
      <div id={panelId} className="command-activity__panel" hidden={!expanded}>
        <div className="command-activity__row">
          <button type="button" className="command-activity__action" aria-pressed={!history} onClick={() => setHistory(false)}>Current · {current.length}</button>
          <button type="button" className="command-activity__action" aria-pressed={history} onClick={() => setHistory(true)}>History · {archived.length}</button>
          {!history && newResults.length > 1 && <button type="button" className="command-activity__action" onClick={() => clearResults(newResults)}>Clear all results</button>}
        </div>
        {!monitors.length && <p className="command-activity__empty">{history ? 'No earlier commands.' : 'No current commands.'}</p>}
        {monitors.length > 0 && <ol className="command-activity__list" aria-label="Recent command activity">
          {monitors.map((monitor) => {
            const ids = targetIds(monitor);
            const issues = (monitor.targetIssues || []).slice(0, MAX_TARGET_ISSUES);
            const issueCount = Math.max(issues.length, Number(monitor.targetIssueCount || 0));
            const missionRoute = MISSION_ROUTES[monitor.missionType];
            return <li key={monitor.commandId} className={`command-activity__item command-activity__item--${monitorTone(monitor)}`}>
              <div className="command-activity__row">
                <h3>{monitor.commandLabel}</h3><span>{targetCountLabel(monitor)}</span>
                <strong className="command-activity__stage">{displayStage(monitor)}</strong>
                {monitor.isTerminal && !history && <button type="button" className="command-activity__action"
                  aria-label={`Clear ${monitor.commandLabel}`} onClick={() => clearResults([monitor])}>Clear</button>}
                <Link className="command-activity__action" to={missionRoute || '/'}
                  aria-label={`${missionRoute ? 'Open mission workspace' : 'Open fleet controls'} for ${monitor.commandLabel}`}>
                  {missionRoute ? 'Open mission workspace' : 'Open fleet controls'}
                </Link>
              </div>
              {monitor.errorSummary && <p className="command-activity__reason">{monitor.errorSummary}</p>}
              <details className="command-activity__details">
                <summary>Aircraft & details{issueCount > 0 ? ` · ${issueCount} affected` : ''}</summary>
                <p>Targets: {ids.length ? ids.join(', ') : 'Not reported'}</p>
                <p>Command: <code>{monitor.commandId}</code></p>
                {ids.filter(id => typeof monitor.supersededBy?.[id] === 'string').map(id => <p key={id}>
                  H{id} · Newer request <code>{monitor.supersededBy[id]}</code> · delivery unconfirmed by this record
                </p>)}
                {monitor.progress?.message && <p>{monitor.progress.message}</p>}
                {monitor.lateEvidence?.message && monitor.lateEvidence.message !== monitor.progress?.message
                  && <p>{monitor.lateEvidence.message}</p>}
                {issues.length > 0 && <ul>{issues.map((issue, index) => <li key={`${issue.droneId}-${index}`}>
                  {formatCommandTargetIssue(issue, { includeStage: true })}
                </li>)}</ul>}
                {issueCount > issues.length && <p>{issueCount - issues.length} additional affected aircraft.</p>}
              </details>
            </li>;
          })}
        </ol>}
        {matching.length > limit && <button type="button" className="command-activity__action"
          onClick={() => setLimit(limit + MAX_COMMANDS)}>Show more commands</button>}
      </div>
    </section>
  );
}

CommandActivityPanel.propTypes = { className: PropTypes.string, open: PropTypes.bool, onToggle: PropTypes.func };
