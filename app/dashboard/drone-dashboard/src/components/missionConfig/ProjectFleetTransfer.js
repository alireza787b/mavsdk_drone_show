import { ActionButton } from '../ui/ActionButton';
import React, { useRef, useState } from 'react';
import { FaDownload, FaFileImport } from 'react-icons/fa';
import { ConfirmDialog } from '../ui';
import { browserSafeValues, validAircraftIdentities } from './projectAircraftFields';

const MAX_FLEET_BYTES = 2 * 1024 * 1024;

export default function ProjectFleetTransfer({ fleet, busy, blocked, message, onClose, onApply }) {
  const [incoming, setIncoming] = useState(null);
  const [error, setError] = useState('');
  const [reading, setReading] = useState(false);
  const picker = useRef(null);

  function exportFleet() {
    const blob = new Blob([JSON.stringify({ version: 1, drones: fleet }, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'mds-fleet.json';
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function reviewFile(event) {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file) return;
    setError('');
    setReading(true);
    try {
      if (file.size > MAX_FLEET_BYTES) throw new Error('File exceeds 2 MiB.');
      const data = JSON.parse(await file.text());
      const rows = Array.isArray(data) ? data : data?.drones;
      if (!Array.isArray(rows) || !rows.length || !browserSafeValues(rows) || !validAircraftIdentities(rows)) {
        throw new Error('Invalid aircraft records.');
      }
      setIncoming(rows);
    } catch (problem) {
      setIncoming(null);
      setError(problem instanceof SyntaxError ? 'Choose a valid fleet JSON file.' : problem.message);
    } finally {
      setReading(false);
    }
  }

  function applyFleet() {
    const byId = new Map(fleet.map(row => [String(row.hw_id), row]));
    incoming.forEach(row => byId.set(String(row.hw_id), row));
    return onApply([...byId.values()]);
  }

  return (
    <ConfirmDialog open title="Transfer fleet" cancelLabel="Close"
      confirmLabel={incoming ? 'Import fleet' : 'Done'} busy={busy || reading}
      confirmDisabled={Boolean(incoming && blocked)}
      onCancel={onClose} onConfirm={incoming ? applyFleet : onClose}
      message={(
        <div className="project-backup-dialog">
          <div className="project-backup-actions">
            <button type="button" className="project-backup-action" onClick={exportFleet} disabled={busy || !fleet.length}>
              <FaDownload aria-hidden="true" /> Export fleet
            </button>
            <ActionButton phase={reading ? 'checking' : 'idle'} type="button" className="project-backup-action" onClick={() => picker.current?.click()} disabled={busy || reading}>
              <FaFileImport aria-hidden="true" /> Choose fleet JSON
            </ActionButton>
            <input ref={picker} type="file" accept=".json,application/json" aria-label="Fleet JSON" hidden onChange={reviewFile} />
          </div>
          {incoming && (
            <p>Import {incoming.length} aircraft by hardware ID. Matching records are replaced.</p>
          )}
          {(error || message) && <p role="status">{error || message}</p>}
        </div>
      )}
    />
  );
}
