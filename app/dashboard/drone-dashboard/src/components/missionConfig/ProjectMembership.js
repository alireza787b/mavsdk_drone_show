import React, { useState } from 'react';
import { ConfirmDialog } from '../ui';
import { validateAircraftEdits } from './projectAircraftFields';

function nextId(fleet, key) {
  const used = new Set(fleet.map(row => Number(row[key])));
  let id = 1;
  while (used.has(id)) id += 1;
  return id;
}

export default function ProjectMembership({
  config,
  removing,
  busy,
  onCancel,
  onSave,
  message,
  requiresReview,
  onReview,
}) {
  const [hardware, setHardware] = useState(() => String(nextId(config.fleet, 'hw_id')));
  const [slot, setSlot] = useState(() => String(nextId(config.fleet, 'pos_id')));
  const [ip, setIp] = useState('');
  const [port, setPort] = useState('');
  const [callsign, setCallsign] = useState('');
  if (removing) {
    const identity = String(removing.hw_id);
    const dependents = config.swarm.filter(
      row => String(row.follow) === identity && String(row.hw_id) !== identity
    );
    const originReference =
      String(config.origin?.reference_hw_id) === identity ||
      String(config.origin?.reference_pos_id) === String(removing.pos_id);
    const absent = !config.fleet.some(row => String(row.hw_id) === identity);
    let reason = '';
    if (absent) reason = 'This aircraft was already removed.';
    else if (dependents.length) reason = 'Reassign the aircraft following H' + identity + ' before removal.';
    else if (originReference) reason = 'This aircraft is the saved origin reference.';
    function remove() {
      return onSave({
        ...config,
        fleet: config.fleet.filter(row => String(row.hw_id) !== identity),
        swarm: config.swarm.filter(row => String(row.hw_id) !== identity),
      });
    }
    const confirm = requiresReview ? onReview : remove;
    return (
      <ConfirmDialog
        open
        appearance="console"
        title={'Remove H' + identity + '?'}
        busy={busy}
        confirmLabel={requiresReview ? 'Review changes' : 'Remove aircraft'}
        cancelLabel={reason ? 'Close' : 'Cancel'}
        onCancel={onCancel}
        onConfirm={reason && !requiresReview ? undefined : confirm}
        message={
          <>
            <p>{reason || 'Remove this aircraft definition from Mission Config?'}</p>
            {message && <p role="alert">{message}</p>}
          </>
        }
      />
    );
  }
  const positive = value => /^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value));
  const row = { hw_id: Number(hardware), pos_id: Number(slot), ip: ip.trim(), mavlink_port: Number(port) };
  if (callsign.trim()) row.callsign = callsign.trim();
  const duplicateId = config.fleet.some(item => String(item.hw_id) === hardware);
  const duplicateSlot = config.fleet.some(item => String(item.pos_id) === slot);
  const connection = validateAircraftEdits(
    [row],
    new Map([
      [
        String(row.hw_id),
        new Map([
          ['ip', ip],
          ['mavlink_port', port],
        ]),
      ],
    ])
  );
  const invalid =
    !positive(hardware) || !positive(slot) || duplicateId || duplicateSlot || connection.errors.size > 0;
  return (
    <ConfirmDialog
      open
      appearance="console"
      title="Add aircraft"
      busy={busy}
      onCancel={onCancel}
      confirmLabel={requiresReview ? 'Review changes' : 'Save aircraft'}
      confirmDisabled={!requiresReview && invalid}
      onConfirm={requiresReview ? onReview : () => onSave({ ...config, fleet: [...config.fleet, row] }, hardware)}
      message={
        <div className="project-membership">
          <fieldset className="project-field-group">
            <legend>Identity</legend>
            <div className="project-fields-grid">
              <label>
                Hardware ID
                <input value={hardware} inputMode="numeric" onChange={e => setHardware(e.target.value)} />
              </label>
              <label>
                Show slot
                <input value={slot} inputMode="numeric" onChange={e => setSlot(e.target.value)} />
              </label>
              <label>
                Callsign
                <input maxLength={64} value={callsign} onChange={e => setCallsign(e.target.value)} />
              </label>
            </div>
          </fieldset>
          <fieldset className="project-field-group">
            <legend>Connection</legend>
            <div className="project-fields-grid">
              <label>
                Aircraft address
                <input maxLength={254} value={ip} onChange={e => setIp(e.target.value)} />
              </label>
              <label>
                MAVLink port
                <input value={port} inputMode="numeric" onChange={e => setPort(e.target.value)} />
              </label>
            </div>
          </fieldset>
          {(duplicateId || duplicateSlot) && (
            <p role="alert">{duplicateId ? 'Hardware ID' : 'Show slot'} is already in use.</p>
          )}
          {message && <p role="alert">{message}</p>}
        </div>
      }
    />
  );
}
