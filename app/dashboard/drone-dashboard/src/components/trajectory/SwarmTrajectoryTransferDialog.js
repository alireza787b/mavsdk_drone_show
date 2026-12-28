import { ActionButton } from '../ui/ActionButton';
import React from 'react';
import PropTypes from 'prop-types';
import { Link } from 'react-router-dom';
import { getClusterStateMeta } from '../../utilities/swarmTrajectoryViewModel';
import {
  getTrajectoryHeadingPlanSummary,
  getTrajectoryOperatorPolicyNotes,
  getTrajectoryTimingPlanSummary,
  getTrajectoryWorkflowStages,
} from '../../utilities/trajectoryAuthoringGuidance';
import {
  formatSwarmTrajectoryAltitudeEnvelope,
  formatSwarmTrajectoryPackageTimingSummary,
} from '../../utilities/swarmTrajectoryPackageStats';
import {
  formatTrajectoryDuration,
  getTrajectoryRouteMotionSeconds,
} from '../../utilities/trajectoryTimingPresentation';
import TrajectoryPolicyNotes from './TrajectoryPolicyNotes';
import TrajectoryDialogPortal from './TrajectoryDialogPortal';

import '../../styles/SwarmTrajectoryTransferDialog.css';

const formatDistance = (distance = 0) => {
  if (distance >= 1000) {
    return `${(distance / 1000).toFixed(2)} km`;
  }
  return `${distance.toFixed(0)} m`;
};

const formatAltitudeMix = (stats = {}) => {
  const counts = stats.altitudeReferenceCounts || {};
  return `MSL ${counts.msl || 0} · AGL ${counts.agl || 0}`;
};

const formatTerrainMix = (stats = {}) => {
  const terrain = stats.terrainCoverage || {};
  return `Accurate ${terrain.accurate || 0} · Estimated ${(terrain.estimated || 0) + (terrain.unknown || 0)}`;
};

const getClusterStatusTone = (cluster) => {
  const meta = getClusterStateMeta(cluster);
  return meta.tone === 'warning' ? 'attention' : meta.tone;
};

const SwarmTrajectoryTransferDialog = ({
  isOpen,
  onClose,
  onSubmit,
  clusters,
  loading = false,
  submitting = false,
  selectedLeaderId = '',
  lockedLeaderId = null,
  onSelectLeaderId,
  error = '',
  successMessage = '',
  onOpenSwarmTrajectory,
  onOpenSwarmDesign,
  trajectoryName = '',
  waypointCount = 0,
  totalDistance = 0,
  totalTime = 0,
  stats = {},
  missionReadiness,
}) => {
  if (!isOpen) {
    return null;
  }

  const locked = lockedLeaderId !== null && lockedLeaderId !== undefined && lockedLeaderId !== '';
  const visibleClusters = clusters.filter((cluster) => !locked || Number(cluster.leader_id) === Number(lockedLeaderId));
  const targetMatchesLock = !locked || Number(selectedLeaderId) === Number(lockedLeaderId);
  const selectedCluster = visibleClusters.find((cluster) => Number(cluster.leader_id) === Number(selectedLeaderId));
  const selectedClusterMeta = selectedCluster ? getClusterStateMeta(selectedCluster) : null;
  const selectedClusterExpectedDroneCount = selectedCluster?.expected_drone_count
    || (selectedCluster ? 1 + (selectedCluster.follower_count || 0) : null);
  const workflowStages = getTrajectoryWorkflowStages({
    leaderId: selectedCluster ? Number(selectedCluster.leader_id) : null,
    followerCount: selectedCluster?.follower_count || 0,
    expectedDroneCount: selectedClusterExpectedDroneCount,
  });
  const policyNotes = getTrajectoryOperatorPolicyNotes({ stats, waypointCount });
  const routeMotionTime = getTrajectoryRouteMotionSeconds({
    ...stats,
    totalTime,
  });
  const selectedClusterPackageStats = selectedCluster?.package_stats || null;
  const selectedClusterHasProcessedPackage = Boolean(selectedClusterPackageStats?.available);
  const selectedClusterImpactText = selectedClusterHasProcessedPackage
    ? 'Assigning a new leader CSV makes the current processed package for this cluster stale until the next processing pass completes.'
    : 'This cluster does not have a current processed package yet. Processing is still required after assignment.';

  return (
    <TrajectoryDialogPortal>
    <div className="dialog-overlay" onClick={onClose}>
      <div
        className="dialog-content swarm-transfer-dialog"
        onClick={(event) => event.stopPropagation()}
        role="dialog"
        aria-modal="true"
        aria-labelledby="swarm-transfer-dialog-title"
      >
        <div className="swarm-transfer-dialog__header">
          <h3 id="swarm-transfer-dialog-title">Assign Leader Path</h3>
          <p>
            Assign the planned path to {locked ? `Leader ${lockedLeaderId}` : 'a top leader cluster'}.
            Follower paths are generated from this mission’s Formation during processing.
          </p>
        </div>

        <div className="swarm-transfer-summary">
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Trajectory</span>
            <strong>{trajectoryName || 'Unsaved trajectory'}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Waypoints</span>
            <strong>{waypointCount}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Path Length</span>
            <strong>{formatDistance(totalDistance)}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Mission Clock</span>
            <strong>{formatTrajectoryDuration(totalTime)}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Route Motion</span>
            <strong>{formatTrajectoryDuration(routeMotionTime)}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Altitude Plan</span>
            <strong>{formatAltitudeMix(stats)}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Timing Plan</span>
            <strong>{getTrajectoryTimingPlanSummary(stats)}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Heading Plan</span>
            <strong>{getTrajectoryHeadingPlanSummary(stats)}</strong>
          </div>
          <div className="swarm-transfer-summary__item">
            <span className="swarm-transfer-summary__label">Terrain</span>
            <strong>{formatTerrainMix(stats)}</strong>
          </div>
        </div>

        <TrajectoryPolicyNotes
          notes={policyNotes}
          title="Assignment policy"
          className="swarm-transfer-policy-notes"
        />

        <div className={`swarm-transfer-posture swarm-transfer-posture--${missionReadiness.posture.tone}`}>
          <strong>{missionReadiness.posture.label}</strong>
          <p>{missionReadiness.posture.summary}</p>
        </div>

        {missionReadiness.blockers.length > 0 ? (
          <div className="swarm-transfer-alert swarm-transfer-alert--error" role="alert">
            <strong>Launch blockers</strong>
            <ul className="swarm-transfer-alert__list">
              {missionReadiness.blockers.map((item) => (
                <li key={`${item.code}-${item.text}`}>{item.text}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {missionReadiness.advisories.length > 0 ? (
          <div className="swarm-transfer-alert swarm-transfer-alert--warning" role="status">
            <strong>Operator review items</strong>
            <ul className="swarm-transfer-alert__list">
              {missionReadiness.advisories.map((item) => (
                <li key={`${item.code}-${item.text}`}>{item.text}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {missionReadiness.notes.length > 0 ? (
          <div className="swarm-transfer-alert swarm-transfer-alert--info" role="status">
            <strong>Mission notes</strong>
            <ul className="swarm-transfer-alert__list">
              {missionReadiness.notes.map((item) => (
                <li key={`${item.code}-${item.text}`}>{item.text}</li>
              ))}
            </ul>
          </div>
        ) : null}

        {error ? (
          <div className="swarm-transfer-alert swarm-transfer-alert--error" role="alert">
            {error}
          </div>
        ) : null}

        {successMessage ? (
          <div className="swarm-transfer-alert swarm-transfer-alert--success" role="status">
            {successMessage}
          </div>
        ) : null}

        {loading ? (
          <div className="swarm-transfer-loading">Loading current swarm clusters...</div>
        ) : visibleClusters.length === 0 ? (
          <div className="swarm-transfer-empty">
            <p>{locked ? `Leader ${lockedLeaderId} is not in this mission’s Formation.` : 'No top leaders are available yet.'}</p>
            <p>Review the mission Formation, then reopen this assignment.</p>
            {!locked && <div className="swarm-transfer-inline-actions">
              <button type="button" onClick={onOpenSwarmDesign}>
                Review Formation
              </button>
            </div>}
          </div>
        ) : (
          <>
            <div className="swarm-transfer-clusters">
              {visibleClusters.map((cluster) => {
                const selected = Number(selectedLeaderId) === Number(cluster.leader_id);
                const tone = getClusterStatusTone(cluster);
                const meta = getClusterStateMeta(cluster);
                const followerPreview = cluster.follower_ids.length > 0
                  ? cluster.follower_ids.join(', ')
                  : 'No followers';

                return (
                  <button
                    type="button"
                    key={cluster.leader_id}
                    className={`swarm-transfer-cluster-card ${selected ? 'selected' : ''}`}
                    onClick={() => onSelectLeaderId(cluster.leader_id)}
                    disabled={locked}
                  >
                    <div className="swarm-transfer-cluster-card__header">
                      <div>
                        <strong>Leader {cluster.leader_id}</strong>
                        <p>{cluster.follower_count} follower{cluster.follower_count === 1 ? '' : 's'}</p>
                      </div>
                      <span className={`swarm-transfer-status-badge ${tone}`}>
                        {meta.label}
                      </span>
                    </div>
                    <p className="swarm-transfer-cluster-card__detail">
                      {meta.summary}
                    </p>
                    <p className="swarm-transfer-cluster-card__followers">
                      Followers: {followerPreview}
                    </p>
                    {(cluster.issues?.length || cluster.advisories?.length) ? (
                      <div className="swarm-transfer-cluster-card__flags">
                        {(cluster.issues || []).slice(0, 2).map((issue) => (
                          <span key={issue} className="swarm-transfer-flag swarm-transfer-flag--issue">{issue}</span>
                        ))}
                        {(cluster.advisories || []).slice(0, 2).map((advisory) => (
                          <span key={advisory} className="swarm-transfer-flag swarm-transfer-flag--advisory">{advisory}</span>
                        ))}
                      </div>
                    ) : null}
                  </button>
                );
              })}
            </div>

            {selectedCluster && selectedClusterMeta ? (
              <div className="swarm-transfer-selected-cluster">
                <strong>
                  Selected cluster: Leader {selectedCluster.leader_id} · {selectedClusterMeta.label}
                </strong>
                <p>{selectedClusterMeta.summary}</p>
                {selectedClusterExpectedDroneCount ? (
                  <p>
                    The next processing pass will prepare {selectedClusterExpectedDroneCount} drone output
                    {selectedClusterExpectedDroneCount === 1 ? '' : 's'} for this cluster.
                  </p>
                ) : null}
                {selectedClusterHasProcessedPackage ? (
                  <>
                    <p>
                      Current cluster package timing: {formatSwarmTrajectoryPackageTimingSummary(selectedClusterPackageStats)}.
                    </p>
                    <p>
                      Current cluster altitude envelope: {formatSwarmTrajectoryAltitudeEnvelope(selectedClusterPackageStats)}.
                    </p>
                  </>
                ) : null}
                <p>
                  Uploading this path replaces the current leader CSV for the selected cluster.
                  Run processing on <Link to="/swarm-trajectory">Swarm Trajectory</Link> afterward to refresh follower outputs and review plots.
                </p>
                <p>{selectedClusterImpactText}</p>
              </div>
            ) : null}

            <div className="swarm-transfer-workflow" aria-label="Swarm trajectory handoff stages">
              {workflowStages.map((stage, index) => (
                <div key={stage.key} className="swarm-transfer-workflow__stage">
                  <span className="swarm-transfer-workflow__index">{index + 1}</span>
                  <div className="swarm-transfer-workflow__copy">
                    <strong>{stage.label}</strong>
                    <span>{stage.detail}</span>
                  </div>
                </div>
              ))}
            </div>

            <div className="swarm-transfer-note">
              <strong>Execution note:</strong> this step uploads only the selected leader CSV.
              Run processing on <Link to="/swarm-trajectory">Swarm Trajectory</Link> to regenerate
              follower paths and plots.
            </div>

            {successMessage && !locked ? (
              <div className="swarm-transfer-inline-actions">
                <button type="button" onClick={onOpenSwarmTrajectory}>
                  Open Swarm Trajectory
                </button>
              </div>
            ) : null}
          </>
        )}

        <div className="dialog-buttons">
          <button type="button" onClick={onClose}>
            Close
          </button>
          <ActionButton phase={submitting ? 'pending' : 'idle'} pendingLabel="Uploading…"
            type="button"
            onClick={onSubmit}
            disabled={loading || submitting || !selectedLeaderId || !selectedCluster || !targetMatchesLock}
          >
            {missionReadiness.posture.transferLabel}
          </ActionButton>
        </div>
      </div>
    </div>
    </TrajectoryDialogPortal>
  );
};

SwarmTrajectoryTransferDialog.propTypes = {
  isOpen: PropTypes.bool.isRequired,
  onClose: PropTypes.func.isRequired,
  onSubmit: PropTypes.func.isRequired,
  clusters: PropTypes.arrayOf(
    PropTypes.shape({
      leader_id: PropTypes.oneOfType([PropTypes.number, PropTypes.string]).isRequired,
      follower_ids: PropTypes.arrayOf(PropTypes.oneOfType([PropTypes.number, PropTypes.string])).isRequired,
      follower_count: PropTypes.number.isRequired,
      ready: PropTypes.bool,
      leader_uploaded: PropTypes.bool,
    })
  ).isRequired,
  loading: PropTypes.bool,
  submitting: PropTypes.bool,
  selectedLeaderId: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
  lockedLeaderId: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
  onSelectLeaderId: PropTypes.func.isRequired,
  error: PropTypes.string,
  successMessage: PropTypes.string,
  onOpenSwarmTrajectory: PropTypes.func.isRequired,
  onOpenSwarmDesign: PropTypes.func.isRequired,
  trajectoryName: PropTypes.string,
  waypointCount: PropTypes.number,
  totalDistance: PropTypes.number,
  totalTime: PropTypes.number,
  stats: PropTypes.object,
  missionReadiness: PropTypes.shape({
    blockers: PropTypes.arrayOf(PropTypes.shape({
      code: PropTypes.string,
      text: PropTypes.string,
      tone: PropTypes.string,
    })),
    advisories: PropTypes.arrayOf(PropTypes.shape({
      code: PropTypes.string,
      text: PropTypes.string,
      tone: PropTypes.string,
    })),
    notes: PropTypes.arrayOf(PropTypes.shape({
      code: PropTypes.string,
      text: PropTypes.string,
      tone: PropTypes.string,
    })),
    posture: PropTypes.shape({
      tone: PropTypes.string,
      label: PropTypes.string,
      summary: PropTypes.string,
      transferLabel: PropTypes.string,
    }).isRequired,
  }).isRequired,
};

export default SwarmTrajectoryTransferDialog;
