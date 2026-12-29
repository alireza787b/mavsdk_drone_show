import { ActionButton } from '../ui/ActionButton';
import React, { useEffect, useRef, useState } from 'react';
import PropTypes from 'prop-types';
import TrajectoryDialogPortal from './TrajectoryDialogPortal';
import { extractApiErrorMessage } from '../../services/apiError';

const EXPORT_FORMATS = [
  {
    id: 'csv',
    label: 'CSV',
    description: 'Leader authoring CSV for round-trip editing, cluster assignment, or external review. This is not the processed multi-drone mission package.',
  },
  {
    id: 'json',
    label: 'JSON',
    description: 'Full planner snapshot with metadata for local backup, versioning, and later editing.',
  },
  {
    id: 'kml',
    label: 'KML',
    description: 'Google Earth preview of the authored leader route for quick 3D inspection.',
  },
];

function OriginalDownload({ filename, onDownload }) {
  const request = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => () => request.current?.abort(), []);

  async function download() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setError('');
    try {
      await onDownload(controller.signal);
    } catch (failure) {
      const message = await extractApiErrorMessage(failure, 'Original file could not be downloaded.');
      if (!controller.signal.aborted) setError(message);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      request.current = null;
    }
  }

  return (
    <div className="trajectory-original-download">
      <span>{filename}</span>
      <ActionButton pendingLabel="Preparing…" type="button" onClick={download} disabled={busy}>Download original</ActionButton>
      {error && <p role="alert">{error}</p>}
    </div>
  );
}
OriginalDownload.propTypes = { filename: PropTypes.string.isRequired, onDownload: PropTypes.func.isRequired };

const TrajectoryExportDialog = ({ isOpen, onClose, onExport, trajectoryName = '', originalName, onDownloadOriginal }) => {
  const [selectedFormat, setSelectedFormat] = useState('csv');

  if (!isOpen) {
    return null;
  }

  const handleExport = () => {
    onExport(selectedFormat);
  };

  return (
    <TrajectoryDialogPortal>
    <div className="dialog-overlay" onClick={onClose}>
      <div className="dialog-content trajectory-export-dialog" role="dialog" aria-modal="true" aria-labelledby="trajectory-export-dialog-title" onClick={(event) => event.stopPropagation()}>
        <h3 id="trajectory-export-dialog-title">Export Leader Route</h3>
        <p className="dialog-body-copy">
          Choose the output format for <strong>{trajectoryName || 'the current leader route'}</strong>.
        </p>

        <div className="trajectory-export-options">
          {EXPORT_FORMATS.map((format) => (
            <label
              key={format.id}
              className={`trajectory-export-option ${selectedFormat === format.id ? 'selected' : ''}`}
            >
              <input
                type="radio"
                name="trajectory-export-format"
                value={format.id}
                checked={selectedFormat === format.id}
                onChange={(event) => setSelectedFormat(event.target.value)}
              />
              <div>
                <strong>{format.label}</strong>
                <p>{format.description}</p>
              </div>
            </label>
          ))}
        </div>

        {originalName && <OriginalDownload filename={originalName} onDownload={onDownloadOriginal} />}
        <div className="dialog-buttons">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <ActionButton pendingLabel="Exporting…" type="button" onClick={handleExport}>
            Export {selectedFormat.toUpperCase()}
          </ActionButton>
        </div>
      </div>
    </div>
    </TrajectoryDialogPortal>
  );
};

TrajectoryExportDialog.propTypes = {
  isOpen: PropTypes.bool.isRequired,
  onClose: PropTypes.func.isRequired,
  onExport: PropTypes.func.isRequired,
  trajectoryName: PropTypes.string,
  originalName: PropTypes.string,
  onDownloadOriginal: PropTypes.func,
};

export default TrajectoryExportDialog;
