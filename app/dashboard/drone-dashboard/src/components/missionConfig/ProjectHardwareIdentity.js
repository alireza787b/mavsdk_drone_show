import React, { useId, useState } from 'react';
import isEqual from 'lodash/isEqual';
import { ConfirmDialog } from '../ui';
import { validNewAircraftId } from './projectAircraftFields';

export default function ProjectHardwareIdentity({ config, renaming: aircraft, busy, message, requiresReview, onCancel, onReview, onSave }) {
  const [target, setTarget] = useState('');
  const fieldId = useId();
  const source = String(aircraft.hw_id);
  const matches = value => String(value) === source;
  const current = config.fleet.find(row => matches(row.hw_id));
  const inFormation = config.swarm.some(row => matches(row.hw_id) || matches(row.follow));
  let error = '';
  if (!current) error = 'This definition is no longer in the saved roster.';
  else if (!isEqual(current, aircraft)) error = 'This aircraft changed. Close and review its definition.';
  else if (target && !validNewAircraftId(target)) {
    error = 'Enter a positive whole number without leading zeros.';
  } else if (target === source) error = 'Enter a different hardware ID.';
  else if (config.fleet.some(row => String(row.hw_id) === target)) error = 'H' + target + ' is already in the roster.';

  function confirm() {
    if (!target || error) return;
    // Change only typed membership references. A saved origin identifies the
    // aircraft that supplied that measurement, even after a roster correction.
    const replace = value => matches(value) ? (typeof value === 'string' ? target : Number(target)) : value;
    return onSave({
      ...config,
      fleet: config.fleet.map(row => matches(row.hw_id) ? { ...row, hw_id: replace(row.hw_id) } : row),
      swarm: config.swarm.map(row => ({ ...row, hw_id: replace(row.hw_id), follow: replace(row.follow) })),
    }, target);
  }

  return (
    <ConfirmDialog
      open
      appearance="console"
      title={'Change hardware ID · H' + source}
      busy={busy}
      onCancel={onCancel}
      confirmLabel={requiresReview ? 'Review changes' : target && !error ? 'Change H' + source + ' to H' + target : 'Change ID'}
      confirmDisabled={!requiresReview && (!target || !!error)}
      onConfirm={requiresReview ? onReview : confirm}
      message={
        <div className="project-membership">
          <p>Use the ID reported by the intended aircraft. Physical pairing is managed in Enrollment.</p>
          <label htmlFor={fieldId}>New hardware ID</label>
          <input id={fieldId} inputMode="numeric" value={target} disabled={busy || requiresReview}
            aria-invalid={Boolean(error)} aria-describedby={error ? fieldId + '-error' : undefined}
            onChange={event => setTarget(event.target.value)} />
          {error && <p id={fieldId + '-error'} role="alert">{error}</p>}
          <p>Show slot P{aircraft.pos_id} stays assigned.{inFormation && ' Formation links move to the new ID.'}</p>
          {matches(config.origin?.reference_hw_id) && <p>The origin measurement stays attributed to H{source}.</p>}
          {message && <p role="alert">{message}</p>}
        </div>
      }
    />
  );
}
