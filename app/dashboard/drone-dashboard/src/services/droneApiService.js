// app/dashboard/drone-dashboard/src/services/droneApiService.js

import {
  buildStaticPlotUrl,
  buildSwarmTrajectoryUrl,
  cancelSwarmTrajectoryProcessJobResponse,
  clearProcessedSwarmTrajectoriesResponse,
  COMMAND_SUBMIT_TIMEOUT_MS,
  createSwarmTrajectoryProcessJobResponse,
  deleteGcsResource,
  fetchBlobGcsResource,
  fetchGcsResource,
  getActiveCommandsResponse,
  getCommandStatusResponse,
  getRecentCommandsResponse,
  getSwarmLeadersResponse,
  getSwarmTrajectoryElevationBatchResponse,
  getSwarmTrajectoryPolicyResponse,
  getSwarmTrajectoryPreviewResponse,
  getSwarmTrajectoryProcessJobResponse,
  getSwarmTrajectoryStatusResponse,
  getSwarmTrajectoryValidationResponse,
  postGcsResource,
  processSwarmTrajectoriesResponse,
  submitCommandResponse,
  startSmartSwarmRuntime,
} from './gcsApiService';
import { extractApiErrorMessage } from './apiError';
import { normalizeClusterState } from '../utilities/swarmTrajectoryViewModel';

/**
 * Builds a standardized command object for an action mission.
 * @param {number} actionType - The numeric code (e.g. 101 for LAND).
 * @param {string[]|undefined} droneIds - Array of drone IDs (if applicable).
 * @param {number} triggerTime - Optional trigger time for scheduling (default immediate).
 */
export const buildActionCommand = (actionType, droneIds = [], triggerTime = 0) => {
  const normalizedTargets = droneIds.map((value) => String(value));
  return {
    mission_type: Number(actionType),
    trigger_time: Number(triggerTime),
    ...(normalizedTargets.length > 0
      ? { target_drone_ids: normalizedTargets }
      : { target_scope: 'all' }),
  };
};

export const createCommandIdempotencyKey = () => {
  const browserCrypto = typeof window === 'undefined' ? null : window.crypto;
  if (typeof browserCrypto?.randomUUID === 'function') {
    return `dashboard-${browserCrypto.randomUUID()}`;
  }
  const randomPart = Math.random().toString(36).slice(2, 12);
  return `dashboard-${Date.now().toString(36)}-${randomPart}`;
};

const LEGACY_COMMAND_ENVELOPE_KEYS = Object.freeze([
  'missionType',
  'triggerTime',
  'target_drones',
  'targetDrones',
  'operatorLabel',
  'idempotencyKey',
]);

export const serializeCommandSubmission = (commandData = {}) => {
  if (!commandData || typeof commandData !== 'object' || Array.isArray(commandData)) {
    throw new TypeError('Command submission must be an object');
  }

  const legacyKey = LEGACY_COMMAND_ENVELOPE_KEYS.find((key) => (
    Object.prototype.hasOwnProperty.call(commandData, key)
  ));
  if (legacyKey) {
    throw new TypeError(`Dashboard command uses obsolete envelope key: ${legacyKey}`);
  }

  const { uiMeta, ...payload } = commandData;
  const missionType = Number(payload.mission_type);
  const triggerTime = Number(payload.trigger_time ?? 0);
  if (!Number.isInteger(missionType)) {
    throw new TypeError('mission_type must be an integer');
  }
  if (!Number.isInteger(triggerTime) || triggerTime < 0) {
    throw new TypeError('trigger_time must be a non-negative integer');
  }

  const hasTargetIds = Object.prototype.hasOwnProperty.call(payload, 'target_drone_ids');
  const hasAllScope = Object.prototype.hasOwnProperty.call(payload, 'target_scope');
  if (hasTargetIds && hasAllScope) {
    throw new TypeError('Use target_drone_ids or target_scope, not both');
  }
  if (hasTargetIds && (!Array.isArray(payload.target_drone_ids) || payload.target_drone_ids.length === 0)) {
    throw new TypeError('target_drone_ids must be a non-empty array');
  }
  if (hasAllScope && payload.target_scope !== 'all') {
    throw new TypeError("target_scope must be 'all'");
  }
  if (!hasTargetIds && !hasAllScope) {
    throw new TypeError("Command target is required; use target_scope: 'all' for the whole fleet");
  }

  const serialized = {
    ...payload,
    mission_type: missionType,
    trigger_time: triggerTime,
    idempotency_key: payload.idempotency_key || createCommandIdempotencyKey(),
  };
  if (hasTargetIds) {
    serialized.target_drone_ids = payload.target_drone_ids.map((value) => String(value));
  }
  if (!serialized.operator_label && uiMeta?.operatorLabel) {
    serialized.operator_label = String(uiMeta.operatorLabel);
  }
  return serialized;
};

export const isAmbiguousSubmissionTransportFailure = (error) => {
  if (!error) return false;
  if (error.response?.data?.detail?.dispatched === false) return false;
  if (error.response) return error.response.status >= 500 || error.response.status === 408;
  if (error.code === 'COMMAND_RECEIPT_UNCONFIRMED') return true;
  if (error.code === 'ERR_CANCELED') {
    return false;
  }
  return Boolean(
    error.request
    || ['ECONNABORTED', 'ETIMEDOUT', 'ERR_NETWORK'].includes(error.code)
    || /timeout|network error/i.test(String(error.message || ''))
  );
};

const hasCommandReceipt = data => data?.accepted_for_tracking === true && Boolean(data?.command_id);

export const sendDroneCommand = async (commandData, config = {}) => {
  const swarmStart = commandData?.smart_swarm_start;
  const payload = swarmStart || serializeCommandSubmission(commandData);
  const {
    recoverAmbiguousSubmission = true,
    onReceiptChecking,
    ...requestConfig
  } = config;

  try {
    const response = await (swarmStart ? startSmartSwarmRuntime : submitCommandResponse)(payload, {
      timeout: COMMAND_SUBMIT_TIMEOUT_MS,
      ...requestConfig,
    });
    if (!hasCommandReceipt(response?.data)) {
      throw Object.assign(new Error('Command receipt unconfirmed'), { code: 'COMMAND_RECEIPT_UNCONFIRMED' });
    }
    return response.data;
  } catch (error) {
    if (recoverAmbiguousSubmission && payload.idempotency_key && isAmbiguousSubmissionTransportFailure(error)) {
      // Never repeat a write whose delivery is uncertain. Check only its saved receipt.
      try { onReceiptChecking?.(); } catch (_) { /* Presentation cannot change the delivery evidence. */ }
      for (let attempt = 0; attempt < 3 && !requestConfig.signal?.aborted; attempt += 1) {
        if (attempt > 0) await new Promise(resolve => setTimeout(resolve, 500));
        if (requestConfig.signal?.aborted) break;
        try {
          const { data } = await fetchGcsResource('/api/v1/commands/lookup', {
            params: { idempotency_key: payload.idempotency_key },
            timeout: 1500,
            ...(requestConfig.signal ? { signal: requestConfig.signal } : {}),
          });
          if (hasCommandReceipt(data)) return data;
        } catch (lookupError) {
          if (![404, 429].includes(lookupError.response?.status)
            && !isAmbiguousSubmissionTransportFailure(lookupError)) break;
        }
      }
    }
    throw error;
  }
};

export const getCommandStatus = async (commandId) => {
  try {
    const response = await getCommandStatusResponse(commandId);
    return response.data;
  } catch (error) {
    throw error;
  }
};

export const getRecentCommands = async ({ limit = 8, status = null, missionType = null } = {}, config = {}) => {
  try {
    const response = await getRecentCommandsResponse({ limit, status, missionType }, config);
    return response.data;
  } catch (error) {
    throw error;
  }
};

export const getActiveCommands = async (config = {}) => {
  try {
    const response = await getActiveCommandsResponse(config);
    return response.data;
  } catch (error) {
    throw error;
  }
};

export const getSwarmTrajectoryStatus = async () => {
  try {
    const response = await getSwarmTrajectoryStatusResponse();
    return response.data;
  } catch (error) {
    throw error;
  }
};

export const getSwarmTrajectoryValidation = async () => {
  try {
    const response = await getSwarmTrajectoryValidationResponse();
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Validation failed'));
  }
};

export const getSwarmTrajectoryPreview = async (options = {}) => {
  try {
    const response = await getSwarmTrajectoryPreviewResponse(options);
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Preview failed'));
  }
};

export const getSwarmTrajectoryElevationBatch = async (points = []) => {
  try {
    const response = await getSwarmTrajectoryElevationBatchResponse({ points });
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Terrain lookup failed'));
  }
};

export const getSwarmTrajectoryPolicy = async () => {
  try {
    const response = await getSwarmTrajectoryPolicyResponse();
    return response.data;
  } catch (error) {
    throw error;
  }
};

export const getSwarmLeaders = async () => {
  try {
    const response = await getSwarmLeadersResponse();
    return response.data;
  } catch (error) {
    throw error;
  }
};

export const uploadSwarmTrajectory = async (leaderId, file, filename = null) => {
  const formData = new FormData();

  if (file instanceof Blob) {
    formData.append('file', file, filename || `Drone ${leaderId}.csv`);
  } else {
    formData.append('file', file);
  }

  try {
    const response = await postGcsResource(
      buildSwarmTrajectoryUrl(`/upload/${encodeURIComponent(leaderId)}`),
      formData
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Upload failed'));
  }
};

export const getSwarmClusterStatus = async () => {
  try {
    // Get swarm leaders and status information
    const [leadersResponse, statusResponse] = await Promise.all([
      getSwarmLeadersResponse(),
      getSwarmTrajectoryStatus()
    ]);

    const leadersData = leadersResponse?.data ?? leadersResponse;
    const statusData = statusResponse?.data ?? statusResponse;

    if (!leadersData.success || !statusData.success) {
      throw new Error('Failed to fetch cluster information');
    }

    const backendClusters = statusData.status.clusters || [];

    const clusters = backendClusters.length > 0
      ? backendClusters.map(cluster => ({
          leader_id: cluster.leader_id,
          follower_ids: cluster.follower_ids || leadersData.follower_details?.[cluster.leader_id] || [],
          follower_count: cluster.follower_count ?? (cluster.follower_ids || []).length,
          expected_drone_count: cluster.expected_drone_count ?? 1 + (cluster.follower_count ?? 0),
          processed_drone_count: cluster.processed_drone_count ?? 0,
          has_trajectory: Boolean(cluster.ready),
          ready: Boolean(cluster.ready),
          state: normalizeClusterState(
            cluster.state || (cluster.ready ? 'ready' : cluster.leader_uploaded ? 'needs_processing' : 'missing_upload'),
          ),
          leader_uploaded: Boolean(cluster.leader_uploaded),
          leader_processed: Boolean(cluster.leader_processed),
          missing_follower_ids: cluster.missing_follower_ids || [],
          processed_follower_ids: cluster.processed_follower_ids || [],
          leader_plot_available: Boolean(cluster.leader_plot_available),
          cluster_plot_available: Boolean(cluster.cluster_plot_available),
          package_stats: cluster.package_stats || null,
          issues: cluster.issues || [],
          advisories: cluster.advisories || [],
        }))
      : leadersData.leaders.map(leaderId => ({
          leader_id: leaderId,
          follower_ids: leadersData.follower_details?.[leaderId] || [],
          follower_count: leadersData.hierarchies[leaderId] || 0,
          expected_drone_count: 1 + (leadersData.hierarchies[leaderId] || 0),
          processed_drone_count: 0,
          has_trajectory: leadersData.uploaded_leaders.includes(leaderId) && statusData.status.processed_trajectories > 0,
          ready: leadersData.uploaded_leaders.includes(leaderId) && statusData.status.processed_trajectories > 0,
          state: leadersData.uploaded_leaders.includes(leaderId) ? 'needs_processing' : 'missing_upload',
          leader_uploaded: leadersData.uploaded_leaders.includes(leaderId),
          leader_processed: statusData.status.processed_leaders?.includes?.(leaderId) || false,
          missing_follower_ids: [],
          processed_follower_ids: [],
          leader_plot_available: false,
          cluster_plot_available: false,
          issues: [],
          advisories: [],
        }));

    return {
      clusters,
      total_leaders: leadersData.leaders.length,
      total_followers: clusters.reduce((sum, cluster) => sum + cluster.follower_count, 0),
      follow_map: statusData.status.follow_map || {},
      processed_trajectories: statusData.status.processed_trajectories || 0,
      processed_drones: statusData.status.processed_drones || [],
      processed_leaders: statusData.status.processed_leaders || [],
      package_stats: statusData.status.package_stats || null,
      package_drone_stats: statusData.status.package_drone_stats || {},
      session: statusData.status.session || { exists: false },
      session_changes: statusData.status.session_changes || {},
      processing_recommendation: statusData.status.processing_recommendation || null,
      has_results: Boolean(statusData.status.has_results),
      expected_top_leaders: statusData.status.expected_top_leaders || leadersData.leaders || [],
      uploaded_leaders: statusData.status.uploaded_leaders || leadersData.uploaded_leaders || [],
      missing_uploaded_leaders: statusData.status.missing_uploaded_leaders || [],
      orphan_uploaded_leaders: statusData.status.orphan_uploaded_leaders || [],
      overall_state: statusData.status.cluster_summary?.overall_state || 'unknown',
      cluster_summary: statusData.status.cluster_summary || null,
    };
  } catch (error) {
    throw error;
  }
};

export const processTrajectories = async (options = {}) => {
  try {
    const response = await processSwarmTrajectoriesResponse({
      force_clear: options.force_clear || false,
      auto_reload: options.auto_reload !== false // default true
    });
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Processing failed'));
  }
};

export const createSwarmTrajectoryProcessJob = async (options = {}) => {
  try {
    const response = await createSwarmTrajectoryProcessJobResponse({
      force_clear: options.force_clear || false,
      auto_reload: options.auto_reload !== false
    });
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Processing failed'));
  }
};

export const getSwarmTrajectoryProcessJob = async (jobId) => {
  try {
    const response = await getSwarmTrajectoryProcessJobResponse(jobId);
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Processing status failed'));
  }
};

export const cancelSwarmTrajectoryProcessJob = async (jobId) => {
  try {
    const response = await cancelSwarmTrajectoryProcessJobResponse(jobId);
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Processing cancel failed'));
  }
};

export const clearProcessedData = async () => {
  try {
    const response = await clearProcessedSwarmTrajectoriesResponse();
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Clear failed'));
  }
};

export const removeSwarmTrajectoryUpload = async (leaderId) => {
  try {
    const response = await deleteGcsResource(
      buildSwarmTrajectoryUrl(`/remove/${encodeURIComponent(leaderId)}`)
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Remove failed'));
  }
};

export const clearAllSwarmTrajectories = async () => {
  try {
    const response = await postGcsResource(buildSwarmTrajectoryUrl('/clear'), {});
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Clear failed'));
  }
};

export const clearSwarmTrajectoryLeader = async (leaderId) => {
  try {
    const response = await postGcsResource(
      buildSwarmTrajectoryUrl(`/clear-leader/${encodeURIComponent(leaderId)}`),
      {}
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Clear failed'));
  }
};

export const clearSwarmTrajectoryDrone = async (droneId) => {
  try {
    const response = await postGcsResource(
      buildSwarmTrajectoryUrl(`/clear-drone/${encodeURIComponent(droneId)}`),
      {}
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Delete failed'));
  }
};

export const commitSwarmTrajectoryOutputs = async (message) => {
  try {
    const response = await postGcsResource(buildSwarmTrajectoryUrl('/commit'), { message });
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Commit failed'));
  }
};

export const downloadSwarmTrajectoryCsv = async (droneId) => {
  try {
    const response = await fetchBlobGcsResource(
      buildSwarmTrajectoryUrl(`/download/${encodeURIComponent(droneId)}`)
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Download failed'));
  }
};

export const downloadSwarmTrajectoryKml = async (droneId) => {
  try {
    const response = await fetchBlobGcsResource(
      buildSwarmTrajectoryUrl(`/download-kml/${encodeURIComponent(droneId)}`)
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'KML download failed'));
  }
};

export const downloadSwarmClusterKml = async (leaderId) => {
  try {
    const response = await fetchBlobGcsResource(
      buildSwarmTrajectoryUrl(`/download-cluster-kml/${encodeURIComponent(leaderId)}`)
    );
    return response.data;
  } catch (error) {
    throw new Error(await extractApiErrorMessage(error, 'Cluster KML download failed'));
  }
};

export const buildSwarmTrajectoryPlotUrl = (filename) => buildStaticPlotUrl(filename);
