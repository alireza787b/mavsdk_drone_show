import { ActionButton } from '../ui/ActionButton';
import React, { useEffect, useMemo, useState } from 'react';
import PropTypes from 'prop-types';
import TrajectoryDialogPortal from './TrajectoryDialogPortal';

import { calculateTrajectoryStats } from '../../utilities/SpeedCalculator';
import {
  formatTrajectoryDuration,
  getTrajectoryRouteMotionSeconds,
} from '../../utilities/trajectoryTimingPresentation';
import '../../styles/TrajectoryLibraryDialog.css';

const formatDistance = (distance = 0) => {
  if (distance >= 1000) {
    return `${(distance / 1000).toFixed(2)} km`;
  }

  return `${distance.toFixed(0)} m`;
};

const formatModifiedTime = (timestamp) => {
  if (!timestamp) {
    return 'Unknown save time';
  }

  return new Date(timestamp).toLocaleString([], {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
};

const getTrajectoryStats = (trajectory) => {
  if (trajectory?.metadata?.stats) {
    return trajectory.metadata.stats;
  }

  return calculateTrajectoryStats(trajectory?.waypoints || []);
};

function RouteIdentity({ id }) {
  return (
    <details>
      <summary>Route ID · {id === 'default' ? 'default' : id.slice(0, 8)}</summary>
      <code>{id}</code>
    </details>
  );
}
RouteIdentity.propTypes = { id: PropTypes.string.isRequired };

const TrajectoryLibraryDialog = ({
  mode,
  isOpen,
  onClose,
  onSave = () => {},
  onLoad = () => {},
  initialName = '',
  trajectories = [],
  source = 'browser',
  projectId,
  projectRoutes = [],
  activeName,
  activeId,
  stale = false,
  showSourceChoice = false,
  onSourceChange,
  busy = false,
  blocked = false,
  status,
  error,
  currentWaypointCount = 0,
}) => {
  const [draftName, setDraftName] = useState(initialName);

  useEffect(() => {
    if (isOpen && mode === 'save') {
      setDraftName(initialName);
    }
  }, [initialName, isOpen, mode]);

  const normalizedDraftName = draftName.trim();

  const existingNamedTrajectory = useMemo(() => {
    if (mode !== 'save' || !normalizedDraftName) {
      return null;
    }

    return trajectories.find(
      (trajectory) => !trajectory?.metadata?.isAutoSave && trajectory.name === normalizedDraftName
    ) || null;
  }, [mode, normalizedDraftName, trajectories]);

  const sortedTrajectories = useMemo(() => {
    return [...trajectories].sort((a, b) => {
      const aAuto = a?.metadata?.isAutoSave ? 1 : 0;
      const bAuto = b?.metadata?.isAutoSave ? 1 : 0;

      if (aAuto !== bAuto) {
        return aAuto - bAuto;
      }

      const aModified = a?.metadata?.modifiedAt || a?.metadata?.createdAt || 0;
      const bModified = b?.metadata?.modifiedAt || b?.metadata?.createdAt || 0;
      return bModified - aModified;
    });
  }, [trajectories]);

  const duplicateNames = useMemo(() => {
    const seen = new Set();
    const duplicates = new Set();
    projectRoutes.forEach(({ name }) => {
      if (seen.has(name)) duplicates.add(name);
      seen.add(name);
    });
    return duplicates;
  }, [projectRoutes]);

  if (!isOpen) {
    return null;
  }

  const project = source === 'project';
  const updating = project ? activeName === normalizedDraftName : Boolean(existingNamedTrajectory);
  const nameTaken = project && !updating && projectRoutes.some(row => row.name === normalizedDraftName);
  const unavailableUpdate = project && updating && stale;
  const disabled = busy || blocked || nameTaken || unavailableUpdate || !normalizedDraftName || (project && !currentWaypointCount);
  const closeDialog = () => { if (!busy || mode !== 'save' || status) onClose(); };
  const handleSave = () => {
    if (disabled) {
      return;
    }

    onSave(normalizedDraftName);
  };

  const title = mode === 'save' ? 'Save Trajectory' : 'Load Trajectory';

  return (
    <TrajectoryDialogPortal>
    <div className="dialog-overlay" onClick={closeDialog}>
      <div
        className="dialog-content trajectory-library-dialog"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === 'Escape') closeDialog();
        }}
        role="dialog"
        aria-modal="true"
        aria-labelledby={`trajectory-library-dialog-${mode}`}
      >
        <h3 id={`trajectory-library-dialog-${mode}`}>{title}</h3>

        {showSourceChoice && (
          <label className="trajectory-library-dialog__field">
            <span>Library</span>
            <select value={source} onChange={(event) => onSourceChange(event.target.value)} disabled={busy && mode === 'save'}>
              <option value="project">Current project</option>
              <option value="browser">This browser</option>
            </select>
          </label>
        )}
        {status && <p role="status">{status}</p>}
        {error && <p role="alert">{error}</p>}
        {mode === 'save' ? (
          <>
            <p className="dialog-body-copy">
              {currentWaypointCount} waypoint{currentWaypointCount === 1 ? '' : 's'}{!project && !showSourceChoice && ' · This browser'}
            </p>
            <label className="trajectory-library-dialog__field">
              <span>Name</span>
              <input
                type="text"
                placeholder="Enter trajectory name"
                value={draftName}
                onChange={(event) => setDraftName(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    handleSave();
                  }
                }}
                autoFocus
              />
            </label>
            {updating && activeId && duplicateNames.has(activeName) && <RouteIdentity id={activeId} />}
            {nameTaken ? (
              <p className="trajectory-library-dialog__empty">A project route already uses this name. Open it to edit it, or enter a new name.</p>
            ) : unavailableUpdate ? (
              <p className="trajectory-library-dialog__empty">The project or route changed. Load it again or enter a new name to save a copy.</p>
            ) : project && updating ? (
              <p className="trajectory-library-dialog__empty">Enter a new name to save a separate copy.</p>
            ) : !project && existingNamedTrajectory ? (
              <p className="trajectory-library-dialog__empty">
                Saving as <strong>{normalizedDraftName}</strong> updates the existing saved route from{' '}
                {formatModifiedTime(
                  existingNamedTrajectory?.metadata?.modifiedAt || existingNamedTrajectory?.metadata?.createdAt
                )}.
              </p>
            ) : null}
            <div className="dialog-buttons">
              <button type="button" onClick={closeDialog} disabled={busy && mode === 'save' && !status}>
                Cancel
              </button>
              <ActionButton phase={busy ? 'pending' : 'idle'} pendingLabel="Saving…" type="button" onClick={handleSave} disabled={disabled}>
                {updating ? 'Update Trajectory' : 'Save Trajectory'}
              </ActionButton>
            </div>
          </>
        ) : (
          <>
            <p className="dialog-body-copy">
              {!showSourceChoice && !project ? 'This browser · ' : ''}Loading replaces the current editor draft.
            </p>
            <div className="trajectory-list trajectory-library-dialog__list">
              {project ? (
                projectRoutes.length ? projectRoutes.map(row => (
                  <div key={row.resource_id} className="trajectory-item trajectory-library-dialog__item">
                    <div className="trajectory-info trajectory-library-dialog__info">
                      <strong>{row.name}</strong>
                      {duplicateNames.has(row.name) && <RouteIdentity id={row.resource_id} />}
                      <small>{row.waypoint_count} waypoint{row.waypoint_count === 1 ? '' : 's'} • Revision {row.revision}</small>
                    </div>
                    <ActionButton pendingLabel="Loading…" type="button" disabled={busy || blocked} onClick={() => onLoad(row.resource_id)}>Load</ActionButton>
                  </div>
                )) : projectId && <p className="trajectory-library-dialog__empty">No saved project routes.</p>
              ) : sortedTrajectories.length === 0 ? (
                <p className="trajectory-library-dialog__empty">No saved trajectories found.</p>
              ) : (
                sortedTrajectories.map((trajectory) => {
                  const stats = getTrajectoryStats(trajectory);
                  const modifiedAt = trajectory?.metadata?.modifiedAt || trajectory?.metadata?.createdAt;

                  return (
                    <div key={trajectory.id} className="trajectory-item trajectory-library-dialog__item">
                      <div className="trajectory-info trajectory-library-dialog__info">
                        <div className="trajectory-library-dialog__name-row">
                          <strong>{trajectory.name}</strong>
                          {trajectory?.metadata?.isAutoSave ? (
                            <span className="trajectory-library-dialog__badge">Autosave</span>
                          ) : null}
                        </div>
                        <small>
                          {trajectory.waypoints.length} waypoint{trajectory.waypoints.length === 1 ? '' : 's'} • Mission{' '}
                          {formatTrajectoryDuration(stats.totalTime)} • Motion {formatTrajectoryDuration(getTrajectoryRouteMotionSeconds(stats))} • {formatDistance(stats.totalDistance)}
                        </small>
                        <small>
                          Max {stats.maxSpeed.toFixed(1)} m/s • Updated {formatModifiedTime(modifiedAt)}
                        </small>
                      </div>
                      <ActionButton pendingLabel="Loading…" type="button" disabled={busy} onClick={() => onLoad(trajectory.id)}>
                        Load
                      </ActionButton>
                    </div>
                  );
                })
              )}
            </div>
            <div className="dialog-buttons">
              <button type="button" onClick={closeDialog} disabled={busy && mode === 'save' && !status}>
                Cancel
              </button>
            </div>
          </>
        )}
      </div>
    </div>
    </TrajectoryDialogPortal>
  );
};

TrajectoryLibraryDialog.propTypes = {
  mode: PropTypes.oneOf(['save', 'load']).isRequired,
  isOpen: PropTypes.bool.isRequired,
  onClose: PropTypes.func.isRequired,
  onSave: PropTypes.func,
  onLoad: PropTypes.func,
  initialName: PropTypes.string,
  source: PropTypes.oneOf(['project', 'browser']),
  projectId: PropTypes.string,
  projectRoutes: PropTypes.arrayOf(PropTypes.shape({
    resource_id: PropTypes.string, revision: PropTypes.number, name: PropTypes.string, waypoint_count: PropTypes.number,
  })),
  activeName: PropTypes.string,
  activeId: PropTypes.string,
  stale: PropTypes.bool,
  showSourceChoice: PropTypes.bool,
  onSourceChange: PropTypes.func,
  busy: PropTypes.bool,
  blocked: PropTypes.bool,
  status: PropTypes.string,
  error: PropTypes.string,
  trajectories: PropTypes.arrayOf(
    PropTypes.shape({
      id: PropTypes.string.isRequired,
      name: PropTypes.string.isRequired,
      waypoints: PropTypes.arrayOf(PropTypes.object).isRequired,
      metadata: PropTypes.shape({
        createdAt: PropTypes.number,
        isAutoSave: PropTypes.bool,
        modifiedAt: PropTypes.number,
        stats: PropTypes.object,
      }),
    })
  ),
  currentWaypointCount: PropTypes.number,
};

export default TrajectoryLibraryDialog;
