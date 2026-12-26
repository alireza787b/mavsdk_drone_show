import React, { useEffect, useState } from 'react';
import { ConfirmDialog, EmptyState } from '../ui/OperatorPrimitives';
import { listEnrollmentHistory } from '../../services/fleetEnrollmentApiService';

const ACTION_LABELS = {
  first_seen: 'Detected', accepted: 'Enrolled', recovered: 'Companion recovered',
  replaced: 'Slot replaced', rejected: 'Rejected', ignored: 'Ignored', superseded: 'Superseded',
};

function recordedTime(value) {
  const date = value && new Date(value);
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleString() : 'Not recorded';
}

export default function EnrollmentHistory({ runtimeMode = 'current', onClose }) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState({ loading: true });
  useEffect(() => {
    const controller = new AbortController();
    setState({ loading: true });
    listEnrollmentHistory({ runtimeMode, signal: controller.signal }).then(({ data }) => {
      if (!controller.signal.aborted) setState({ data });
    }).catch(() => {
      if (!controller.signal.aborted) setState({ error: true });
    });
    return () => controller.abort();
  }, [attempt, runtimeMode]);

  const events = state.data?.events || [];
  return <ConfirmDialog open appearance="console" title="Enrollment history" cancelLabel="Close" onCancel={onClose}
    message={<div className="enrollment-history" aria-busy={state.loading || undefined}>
      {state.loading ? <p role="status">Loading history…</p> : state.error ? <div>
        <p role="alert">Enrollment history unavailable.</p>
        <button type="button" className="operator-button" onClick={() => setAttempt(value => value + 1)}>Retry</button>
      </div> : events.length ? <>
        <ol className="enrollment-history__events">
          {events.map((event, index) => <li key={`${event.candidate_id}-${event.timestamp}-${index}`}>
            <strong>{ACTION_LABELS[event.action] || 'Enrollment updated'}{event.hw_id ? ` · Drone ${event.hw_id}` : ''}</strong>
            <span><time dateTime={event.timestamp && !Number.isNaN(new Date(event.timestamp).getTime()) ? new Date(event.timestamp).toISOString() : undefined}>{recordedTime(event.timestamp)}</time>
              {' · '}{typeof event.actor === 'string' && event.actor.trim() ? event.actor : 'Not recorded'}</span>
          </li>)}
        </ol>
        {state.data?.limited && <p>Showing recent events.</p>}
      </> : <EmptyState title="No enrollment history" />}
    </div>} />;
}
