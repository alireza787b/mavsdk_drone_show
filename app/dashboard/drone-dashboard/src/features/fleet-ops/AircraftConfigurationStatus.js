import React from 'react';
import { FaRedoAlt } from 'react-icons/fa';

const STAGES = [['desired', 'Desired'], ['selected', 'Selected'], ['running', 'Running']];
const REVIEW_STATES = { review_required: 'Review required', access_denied: 'Access denied', recovery_required: 'Recovery required' };

export const configurationNeedsRecovery = report =>
  Boolean(REVIEW_STATES[report?.delivery_state] || REVIEW_STATES[report?.state]);

function version(value) {
  return Number.isSafeInteger(value?.revision) && value.revision >= 1 && /^[a-f0-9]{64}$/.test(value?.digest);
}

export function configurationEvidenceFromHeartbeat(heartbeat, enrollment) {
  const evidence = heartbeat?.native_lifecycle;
  if (!evidence || !evidence.node_uuid || String(evidence.hw_id) !== String(heartbeat.hw_id)
    || evidence.runtime_mode !== heartbeat.runtime_mode) return null;
  if (enrollment && (evidence.node_uuid !== enrollment.node_uuid
    || evidence.runtime_mode !== enrollment.runtime_mode || String(evidence.hw_id) !== String(enrollment.hw_id)
    || (enrollment.machine_token_id && evidence.machine_token_id !== enrollment.machine_token_id))) return null;
  return evidence;
}

export default function AircraftConfigurationStatus({ evidence, current, onRecover }) {
  const running = evidence?.running;
  const desired = evidence?.desired;
  const runningValid = version(running) && typeof running.boot_id === 'string' && running.boot_id.length > 0;
  const sameScope = ['deployment_id', 'project_id', 'incarnation']
    .every(key => running?.scope?.[key] && running.scope[key] === desired?.scope?.[key]);
  const sameContent = sameScope && version(desired) && runningValid && running.digest === desired.digest;
  const equivalent = sameContent && running.revision < desired.revision;
  const review = REVIEW_STATES[evidence?.delivery_state] || REVIEW_STATES[evidence?.state];
  const status = !evidence ? 'Unknown' : !current ? 'Last observed' : review ? review
    : evidence.state === 'active' && sameContent && running.revision === desired.revision ? 'Running'
      : evidence.state === 'active' && equivalent ? 'Equivalent'
        : evidence.state === 'starting' ? 'Starting' : evidence.state === 'draining' ? 'Stopping'
          : evidence.state === 'stopped' ? 'Stopped' : 'Pending';
  return <details className="fleet-configuration-status">
    <summary>Configuration <span>{status}</span></summary>
    <dl>{STAGES.map(([key, label]) => {
      const row = evidence?.[key];
      const verified = key === 'running' ? runningValid : version(row);
      return <div key={key}><dt>{label}</dt><dd>{verified ? `Revision ${row.revision}` : 'Unknown'}</dd></div>;
    })}</dl>
    {current && equivalent && <p>Reported running content matches this aircraft’s reported desired configuration.</p>}
    {current && evidence?.reason && <p>{evidence.reason}</p>}
    {onRecover && <button type="button" className="operator-button operator-button--ghost" onClick={onRecover}>
      <FaRedoAlt aria-hidden="true" /> Recover configuration
    </button>}
  </details>;
}
