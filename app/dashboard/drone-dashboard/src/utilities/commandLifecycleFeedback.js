import { getCommandName } from '../constants/droneConstants';
import { COMMAND_METADATA_BY_KEY, getCommandMetadata } from '../constants/missionCatalog';
import { getCommandStatus, sendDroneCommand } from '../services/droneApiService';
import { getFriendlyMissionName } from './missionUtils';

const PERSISTENT_MISSION_TYPES = new Set([
  COMMAND_METADATA_BY_KEY.SMART_SWARM.value,
]);
const TERMINAL_PHASE = 'terminal';
const POLL_INTERVAL_MS = 1500;
const MAX_POLL_ERRORS = 3;
const DEFAULT_TRACK_TIMEOUT_MS = 120000;
const DEFAULT_LATE_RECONCILIATION_WINDOW_MS = 30000;
const DEFAULT_LATE_RECONCILIATION_POLL_INTERVAL_MS = 3000;
const MAX_TARGET_ISSUES = 4;
const MAX_ISSUE_REASON_LENGTH = 180;
const MAX_ERROR_SUMMARY_LENGTH = 240;
const MAX_TARGET_ID_LENGTH = 48;
const DEFAULT_PROGRESS_LABELS = {
  preparing: 'Checking launch readiness',
  awaiting_ack: 'Collecting acknowledgments',
  scheduled: 'Scheduled, waiting for trigger time',
  pending_execution: 'Accepted, waiting for execution start',
  executing: 'Execution in progress',
  finishing: 'Finishing on remaining drones',
  completed: 'Completed',
  partial: 'Completed with partial coverage',
  failed: 'Failed',
  cancelled: 'Cancelled',
  timeout: 'Tracking timed out',
  superseded: 'Superseded',
};

function resolveFirstStatusWaitMs(overrideTimeoutMs) {
  const override = Number(overrideTimeoutMs);
  if (Number.isFinite(override) && override > 0) {
    return override;
  }
  return DEFAULT_TRACK_TIMEOUT_MS;
}

function resolveLocalTrackerDeadline(status, currentDeadlineMs) {
  const timeoutAt = Number(status?.timeout_at);
  const observedAt = Number(status?.observed_at);
  if (
    Number.isFinite(timeoutAt)
    && Number.isFinite(observedAt)
    && timeoutAt > observedAt
  ) {
    return Date.now() + (timeoutAt - observedAt);
  }
  return currentDeadlineMs;
}

function resolvePositiveDuration(value, fallback) {
  const numeric = Number(value);
  return Number.isFinite(numeric) && numeric > 0 ? numeric : fallback;
}

function normalizeMissionType(missionType) {
  const numeric = Number(missionType);
  return Number.isFinite(numeric) ? numeric : missionType;
}

function titleCaseSegment(segment) {
  if (!segment) {
    return '';
  }

  if (segment.toUpperCase() === segment && segment.length <= 4) {
    return segment;
  }

  return segment.charAt(0).toUpperCase() + segment.slice(1).toLowerCase();
}

function humanizeCommandToken(value) {
  if (value === undefined || value === null || value === '') {
    return '';
  }

  const friendly = getFriendlyMissionName(value);
  if (friendly && friendly !== value) {
    return friendly;
  }

  return String(value)
    .trim()
    .replace(/[_-]+/g, ' ')
    .split(/\s+/)
    .map((segment) => titleCaseSegment(segment))
    .join(' ');
}

function formatCommandLabel(commandData, response) {
  return commandData?.uiMeta?.operatorLabel
    || humanizeCommandToken(response?.mission_name)
    || humanizeCommandToken(getCommandName(normalizeMissionType(commandData?.mission_type)));
}

function isPersistentMission(commandData = {}, response = null, status = null) {
  const missionType = normalizeMissionType(
    status?.mission_type ?? response?.mission_type ?? commandData?.mission_type
  );
  return PERSISTENT_MISSION_TYPES.has(Number(missionType));
}

function buildUnclassifiedAckSummary(response) {
  const expected = Array.isArray(response?.target_drones) ? response.target_drones.length : 0;
  return {
    expected,
    received: 0,
    accepted: 0,
    offline: 0,
    rejected: 0,
    errors: 0,
  };
}

function normalizeTargetDrones(commandData, response, status) {
  const candidates = status?.target_drones || response?.target_drones || commandData?.target_drone_ids || [];
  return Array.isArray(candidates) ? candidates.map((value) => String(value)) : [];
}

function normalizeBoundedText(value, maxLength) {
  if (typeof value !== 'string') {
    return '';
  }

  const withoutControlCharacters = Array.from(value, (character) => {
    const codePoint = character.codePointAt(0);
    return codePoint < 32 || (codePoint >= 127 && codePoint <= 159) ? ' ' : character;
  }).join('');
  const normalized = withoutControlCharacters
    .replace(/\s+/g, ' ')
    .trim();
  if (normalized.length <= maxLength) {
    return normalized;
  }

  return `${normalized.slice(0, Math.max(0, maxLength - 1)).trimEnd()}\u2026`;
}

function normalizeIssueReason(...candidates) {
  const reason = candidates.find((candidate) => (
    typeof candidate === 'string' && candidate.trim().length > 0
  ));
  return normalizeBoundedText(reason, MAX_ISSUE_REASON_LENGTH);
}

function normalizeTargetId(value) {
  return normalizeBoundedText(String(value ?? ''), MAX_TARGET_ID_LENGTH) || 'unknown';
}

function normalizeErrorCode(value) {
  const code = normalizeBoundedText(value, 8).toUpperCase();
  return /^E\d{3}$/.test(code) ? code : null;
}

function defaultPreparationReason(state) {
  return state === 'unavailable'
    ? 'Launch readiness could not be checked.'
    : 'Launch readiness was blocked.';
}

function defaultAckReason(category, deliveryState) {
  if (deliveryState === 'delivery_unknown') {
    return 'Command delivery could not be confirmed.';
  }
  if (category === 'offline') {
    return 'The target was offline during command delivery.';
  }
  if (category === 'rejected') {
    return 'The target rejected command delivery.';
  }
  return 'Command delivery failed.';
}

function swarmReleaseIssue(missionType, status) {
  if (missionType !== COMMAND_METADATA_BY_KEY.SMART_SWARM.value || status?.outcome !== 'failed') return null;
  const failed = Object.entries(status.executions?.details || {}).filter(([, result]) => result?.outcome === 'failed');
  if (!failed.length || !failed.every(([, result]) => {
    const release = result.control_release;
    return release?.kind === 'control_release' && release.producers_stopped === true
      && release.hold_accepted === false && release.external_control_preserved === false;
  })) return null;
  return `Release unconfirmed · ${failed.map(([id]) => `H${id}`).join(', ')}`;
}

function defaultExecutionReason(outcome) {
  return outcome === 'superseded'
    ? 'Execution was superseded by a newer command.'
    : 'Command execution failed.';
}

function orderedDetailDroneIds(targetDrones, ...detailMaps) {
  const ordered = [];
  const seen = new Set();
  const append = (value) => {
    const droneId = String(value ?? '').trim();
    if (!droneId || seen.has(droneId)) {
      return;
    }
    seen.add(droneId);
    ordered.push(droneId);
  };

  targetDrones.forEach(append);
  detailMaps
    .flatMap((details) => Object.keys(details || {}))
    .sort((left, right) => left.localeCompare(right, undefined, { numeric: true }))
    .forEach(append);
  return ordered;
}

function targetIssuePriority(issue) {
  if (issue.stage === 'execution') {
    return 0;
  }
  if (issue.stage === 'preparation' && issue.state === 'blocked') {
    return 1;
  }
  if (issue.stage === 'acknowledgment' && ['rejected', 'error'].includes(issue.state)) {
    return 2;
  }
  if (issue.stage === 'preparation') {
    return 3;
  }
  return 4;
}

function selectTargetIssue(droneId, preparation, ack, execution) {
  // A terminal execution success is stronger evidence than an earlier
  // preparation or transport uncertainty. Do not keep showing a resolved
  // target as failed when the tracker has authoritative completion evidence.
  if (execution?.success === true) {
    return null;
  }

  const candidates = [];
  const normalizedDroneId = normalizeTargetId(droneId);
  const preparationState = String(preparation?.state || '').toLowerCase();
  if (preparation && preparationState && preparationState !== 'ready') {
    candidates.push({
      droneId: normalizedDroneId,
      stage: 'preparation',
      stageLabel: 'Readiness',
      reason: normalizeIssueReason(
        preparation.error_detail,
        preparation.message,
        defaultPreparationReason(preparationState),
      ),
      errorCode: normalizeErrorCode(preparation.error_code),
      state: preparationState,
    });
  }

  const ackCategory = String(ack?.category || ack?.status || '').toLowerCase();
  const deliveryState = String(ack?.delivery_state || '').toLowerCase();
  const ackFailed = ack && (
    (ackCategory && ackCategory !== 'accepted')
    || (deliveryState && !['accepted', 'accepted_via_execution'].includes(deliveryState))
  );
  if (ackFailed) {
    candidates.push({
      droneId: normalizedDroneId,
      stage: 'acknowledgment',
      stageLabel: 'Delivery',
      reason: normalizeIssueReason(
        ack.error_detail,
        ack.message,
        defaultAckReason(ackCategory, deliveryState),
      ),
      errorCode: normalizeErrorCode(ack.error_code),
      state: deliveryState || ackCategory || 'failed',
    });
  }

  const executionOutcome = String(execution?.outcome || '').toLowerCase();
  if (execution?.success === false) {
    candidates.push({
      droneId: normalizedDroneId,
      stage: 'execution',
      stageLabel: 'Execution',
      reason: normalizeIssueReason(
        execution.error,
        defaultExecutionReason(executionOutcome),
      ),
      errorCode: null,
      state: executionOutcome || 'failed',
    });
  }

  candidates.sort((left, right) => targetIssuePriority(left) - targetIssuePriority(right));
  return candidates[0] || null;
}

function buildTargetIssueSummary(targetDrones, preparations, acks, executions) {
  const preparationDetails = preparations?.details || {};
  const ackDetails = acks?.details || {};
  const executionDetails = executions?.details || {};
  const issues = [];

  orderedDetailDroneIds(
    targetDrones,
    preparationDetails,
    ackDetails,
    executionDetails,
  ).forEach((droneId, targetOrder) => {
    const issue = selectTargetIssue(
      droneId,
      preparationDetails[droneId],
      ackDetails[droneId],
      executionDetails[droneId],
    );
    if (issue) {
      issues.push({ ...issue, targetOrder });
    }
  });

  issues.sort((left, right) => (
    targetIssuePriority(left) - targetIssuePriority(right)
    || left.targetOrder - right.targetOrder
  ));
  const total = issues.length;
  const items = issues.slice(0, MAX_TARGET_ISSUES).map(({ targetOrder, ...issue }) => issue);
  return {
    items,
    total,
    omitted: Math.max(0, total - items.length),
  };
}

function countDetails(details) {
  return details && typeof details === 'object' ? Object.keys(details).length : 0;
}

function formatCount(count, singular, plural = `${singular}s`) {
  return `${count} ${count === 1 ? singular : plural}`;
}

function buildLateEvidence(status, originalOutcome) {
  const reports = status?.late_reports || {};
  const ackReports = reports?.acks || {};
  const startReports = reports?.execution_starts || {};
  const executionReports = reports?.executions || {};
  const acknowledgments = Number(ackReports.received ?? countDetails(ackReports.details));
  const executionStarts = Number(startReports.received ?? countDetails(startReports.details));
  const executions = Number(executionReports.received ?? countDetails(executionReports.details));
  const succeeded = Number(executionReports.succeeded || 0);
  const failed = Number(executionReports.failed || 0);

  if (acknowledgments <= 0 && executionStarts <= 0 && executions <= 0) {
    return null;
  }

  let result = 'acknowledgment';
  let label = 'Late delivery evidence';
  let message = `${formatCount(acknowledgments, 'late acknowledgment report')} arrived after tracking closed. `
    + `Delivery and execution outcome remain unconfirmed; the original tracker outcome remains ${originalOutcome || 'unchanged'}.`;

  if (executions > 0) {
    if (failed > 0 && succeeded > 0) {
      result = 'mixed';
      label = 'Late evidence: mixed results';
      message = `${formatCount(executions, 'late execution report')} arrived: ${succeeded} succeeded and ${failed} failed. `
        + `The original tracker outcome remains ${originalOutcome || 'unchanged'}.`;
    } else if (failed > 0) {
      result = 'failed';
      label = 'Late evidence: execution failed';
      message = `${formatCount(failed, 'drone')} reported execution failure after tracking closed. `
        + `The original tracker outcome remains ${originalOutcome || 'unchanged'}.`;
    } else if (succeeded > 0) {
      result = 'succeeded';
      label = 'Late evidence: execution succeeded';
      message = `${formatCount(succeeded, 'drone')} reported successful execution after tracking closed. `
        + `The original tracker outcome remains ${originalOutcome || 'unchanged'}.`;
    } else {
      result = 'execution_report';
      label = 'Late execution evidence';
      message = `${formatCount(executions, 'late execution report')} arrived after tracking closed. `
        + `The original tracker outcome remains ${originalOutcome || 'unchanged'}.`;
    }
  } else if (executionStarts > 0) {
    result = 'started';
    label = 'Late evidence: execution started';
    message = `${formatCount(executionStarts, 'drone')} reported execution start after tracking closed, but no terminal execution result is available. `
      + `The original tracker outcome remains ${originalOutcome || 'unchanged'}.`;
  }

  return {
    hasEvidence: true,
    result,
    label,
    message,
    originalOutcome: originalOutcome || null,
    acknowledgments,
    executionStarts,
    executions,
    succeeded,
    failed,
  };
}

function lateEvidenceFingerprint(lateEvidence) {
  if (!lateEvidence) {
    return '';
  }

  return [
    lateEvidence.acknowledgments,
    lateEvidence.executionStarts,
    lateEvidence.executions,
    lateEvidence.succeeded,
    lateEvidence.failed,
  ].join(':');
}

function hasDeliveryUnknown(status) {
  return Object.values(status?.acks?.details || {}).some(
    (ack) => ack?.delivery_state === 'delivery_unknown'
  );
}

function shouldReconcileTerminalStatus(status) {
  if (status?.phase !== TERMINAL_PHASE) {
    return false;
  }

  const outcome = status?.outcome || status?.status;
  if (outcome === 'timeout') {
    return true;
  }

  // A normal completed/partial result has already resolved transport
  // uncertainty. Only retain the bounded window for an unresolved terminal
  // failure that still carries an explicit delivery-unknown classification.
  return outcome === 'failed' && hasDeliveryUnknown(status);
}

function buildInitialProgress(response) {
  return {
    stage: 'preparing',
    label: 'Preparing',
    message: response?.message || 'Checking command status.',
  };
}

function buildLifecycleSnapshot({
  commandData,
  commandLabel,
  response = null,
  status = null,
  trackingIssue = null,
}) {
  const missionType = normalizeMissionType(commandData?.mission_type);
  const targetDrones = normalizeTargetDrones(commandData, response, status);
  const targetIssueSummary = buildTargetIssueSummary(
    targetDrones,
    status?.preparations,
    status?.acks,
    status?.executions,
  );
  const preparations = status?.preparations
    ? {
      expected: Number(status.preparations.expected || 0),
      received: Number(status.preparations.received || 0),
      ready: Number(status.preparations.ready || 0),
      blocked: Number(status.preparations.blocked || 0),
      unavailable: Number(status.preparations.unavailable || 0),
      policy: status.preparations.policy || null,
    }
    : {
      expected: 0,
      received: 0,
      ready: 0,
      blocked: 0,
      unavailable: 0,
      policy: null,
    };
  const acks = status?.acks
    ? {
      expected: Number(status.acks.expected || 0),
      received: Number(status.acks.received || 0),
      accepted: Number(status.acks.accepted || 0),
      offline: Number(status.acks.offline || 0),
      rejected: Number(status.acks.rejected || 0),
      errors: Number(status.acks.errors || 0),
    }
    : buildUnclassifiedAckSummary(response);
  const executions = status?.executions
    ? {
      expected: Number(status.executions.expected || 0),
      succeeded: Number(status.executions.succeeded || 0),
      failed: Number(status.executions.failed || 0),
      active: Number(status.executions.active || 0),
      remaining: Number(status.executions.remaining || 0),
    }
    : {
      expected: acks.accepted,
      succeeded: 0,
      failed: 0,
      active: 0,
      remaining: acks.accepted,
    };
  const phase = status?.phase || null;
  const outcome = status?.outcome || null;
  const lateEvidence = buildLateEvidence(status, outcome || status?.status || null);
  const deliveryUnconfirmed = phase !== TERMINAL_PHASE
    && acks.accepted === 0
    && hasDeliveryUnknown(status);
  const baseProgress = status?.progress || buildInitialProgress(response);
  const progress = {
    stage: baseProgress?.stage || null,
    label: lateEvidence?.label
      || (deliveryUnconfirmed ? 'Delivery unconfirmed' : null)
      || baseProgress?.label
      || DEFAULT_PROGRESS_LABELS[baseProgress?.stage]
      || 'Command update',
    message: lateEvidence?.message
      || (deliveryUnconfirmed
        ? 'Command delivery is unconfirmed. Monitoring the existing command ID for execution evidence; do not submit a replacement command.'
        : null)
      || baseProgress?.message
      || null,
    scheduledTriggerTime: baseProgress?.scheduled_trigger_time ?? null,
    ackPending: Number(baseProgress?.ack_pending ?? Math.max(0, acks.expected - acks.received)),
    executionPending: Number(baseProgress?.execution_pending ?? Math.max(0, acks.accepted - executions.succeeded - executions.active)),
    active: Number(baseProgress?.active ?? executions.active ?? 0),
    completed: Number(baseProgress?.completed ?? executions.succeeded ?? 0),
    remaining: Number(baseProgress?.remaining ?? executions.remaining ?? Math.max(0, acks.accepted - executions.succeeded)),
  };
  const isTerminal = phase === TERMINAL_PHASE;
  const mixedSwarm = missionType === COMMAND_METADATA_BY_KEY.SMART_SWARM.value
    && isTerminal && outcome === 'partial' && !trackingIssue && !lateEvidence;
  const updatedAtMs = Number(
    status?.updated_at
      || status?.completed_at
      || status?.execution_started_at
      || status?.submitted_at
      || response?.timestamp
      || Date.now()
  );

  return {
    commandId: response?.command_id || status?.command_id || null,
    commandLabel,
    missionType,
    missionName: response?.mission_name || status?.mission_name || commandLabel,
    targetDrones,
    swarmRuntime: status?.swarm_runtime || null,
    releaseIssue: swarmReleaseIssue(missionType, status),
    coordinatedTakeoff: status?.coordinated_takeoff || status?.params?.coordinated_takeoff || null,
    ackDetails: status?.acks?.details || {},
    supersededBy: status?.superseded_by || {},
    completedSwarmReturnId: mixedSwarm ? status?.completed_swarm_return_id || null : null,
    activeSwarmReturnId: mixedSwarm ? status?.active_swarm_return_id || null : null,
    targetLabel: commandData?.uiMeta?.targetLabel || (targetDrones.length > 0
      ? `${targetDrones.length} selected drone${targetDrones.length === 1 ? '' : 's'}`
      : 'All configured drones'),
    targetDescriptor: commandData?.uiMeta?.targetDescriptor || (targetDrones.length > 0
      ? `Selected drones: ${targetDrones.join(', ')}`
      : 'Target scope: all configured drones'),
    phase,
    outcome,
    isTerminal,
    isPersistentMode: isPersistentMission(commandData, response, status),
    trackingIssue,
    lateEvidence,
    progress,
    preparations,
    acks,
    executions,
    targetIssues: targetIssueSummary.items,
    executionDetails: status?.executions?.details || {},
    targetIssueCount: targetIssueSummary.total,
    targetIssuesOmitted: targetIssueSummary.omitted,
    errorSummary: normalizeBoundedText(status?.error_summary, MAX_ERROR_SUMMARY_LENGTH) || null,
    triggerTime: Number(commandData?.trigger_time || 0),
    canCancelMission: missionType !== COMMAND_METADATA_BY_KEY.NONE.value
      && getCommandMetadata(missionType)?.kind === 'mission',
    updatedAtMs,
  };
}

function extractTriggerTime(commandData = {}, status = null) {
  const directValue = commandData?.trigger_time;
  if (directValue !== undefined && directValue !== null && directValue !== '') {
    return directValue;
  }

  const params = status?.params || {};
  return params.trigger_time ?? 0;
}

export function buildLifecycleSnapshotFromStatus(status) {
  if (!status) {
    return null;
  }

  const missionType = normalizeMissionType(status?.mission_type);
  const targetDrones = Array.isArray(status?.target_drones)
    ? status.target_drones.map((value) => String(value))
    : [];
  const commandLabel = humanizeCommandToken(status?.mission_name)
    || humanizeCommandToken(getCommandName(missionType));

  return buildLifecycleSnapshot({
    commandData: {
      mission_type: missionType,
      trigger_time: extractTriggerTime({}, status),
      target_drone_ids: targetDrones,
      uiMeta: {
        operatorLabel: commandLabel,
      },
    },
    commandLabel,
    status,
  });
}

export function formatCommandTargetIssue(issue, { includeStage = false } = {}) {
  if (!issue) {
    return '';
  }

  const droneId = normalizeTargetId(issue.droneId);
  const reason = normalizeIssueReason(issue.reason) || 'The command could not proceed on this target.';
  const errorCode = normalizeErrorCode(issue.errorCode);
  const reasonContainsCode = errorCode && reason.toUpperCase().includes(errorCode);
  const reasonForDisplay = errorCode && !reasonContainsCode
    ? reason.replace(/[.!?]+$/, '')
    : reason;
  const codeSuffix = errorCode && !reasonContainsCode ? ` (${errorCode})` : '';
  const stageLabel = includeStage
    ? normalizeBoundedText(issue.stageLabel, 24) || 'Target'
    : '';
  return `Drone ${droneId}${stageLabel ? ` \u00b7 ${stageLabel}` : ''}: ${reasonForDisplay}${codeSuffix}`;
}

async function reconcileUncertainLifecycle({
  commandId,
  commandLabel,
  callbacks,
  context,
  initialStatus = null,
  initialSnapshot = null,
  terminalReported = false,
  windowMs,
  pollIntervalMs,
}) {
  const deadline = Date.now() + windowMs;
  let lastLateFingerprint = '';
  let pollErrors = 0;
  let lifecycleReopened = false;

  if (initialSnapshot?.lateEvidence) {
    lastLateFingerprint = lateEvidenceFingerprint(initialSnapshot.lateEvidence);
    callbacks.onLateEvidence?.(initialSnapshot, initialStatus);
  }

  while (Date.now() < deadline) {
    const remainingMs = deadline - Date.now();
    await new Promise((resolve) => setTimeout(resolve, Math.min(pollIntervalMs, remainingMs)));

    try {
      const status = await getCommandStatus(commandId);
      pollErrors = 0;
      const snapshot = buildLifecycleSnapshot({
        commandData: context.commandData,
        commandLabel,
        response: context.response,
        status,
      });

      callbacks.onStatusUpdate?.(snapshot, status);

      if (status?.phase !== TERMINAL_PHASE) {
        // This is possible for a delivery-unknown command when stronger
        // execution evidence legitimately reopens an uncertain failed state.
        lifecycleReopened = terminalReported;
      } else if (!terminalReported || lifecycleReopened) {
        callbacks.onTrackingComplete?.(snapshot, status);
        terminalReported = true;
        lifecycleReopened = false;
      }

      const fingerprint = lateEvidenceFingerprint(snapshot.lateEvidence);
      if (fingerprint && fingerprint !== lastLateFingerprint) {
        lastLateFingerprint = fingerprint;
        callbacks.onLateEvidence?.(snapshot, status);
      }

      if (status?.phase === TERMINAL_PHASE && !shouldReconcileTerminalStatus(status)) {
        return status;
      }
    } catch (error) {
      pollErrors += 1;
      if (pollErrors >= MAX_POLL_ERRORS) {
        return null;
      }
    }
  }

  return null;
}

async function trackCommandLifecycle(
  commandId,
  commandLabel,
  timeoutMs,
  callbacks = {},
  context = {},
  reconciliationOptions = {},
) {
  let pollErrors = 0;
  let deadline = Date.now() + timeoutMs;
  let lastSnapshot = null;
  const reconciliationWindowMs = resolvePositiveDuration(
    reconciliationOptions.windowMs,
    DEFAULT_LATE_RECONCILIATION_WINDOW_MS,
  );
  const reconciliationPollIntervalMs = resolvePositiveDuration(
    reconciliationOptions.pollIntervalMs,
    DEFAULT_LATE_RECONCILIATION_POLL_INTERVAL_MS,
  );

  while (Date.now() < deadline) {
    try {
      const status = await getCommandStatus(commandId);
      deadline = resolveLocalTrackerDeadline(status, deadline);
      pollErrors = 0;
      const snapshot = buildLifecycleSnapshot({
        commandData: context.commandData,
        commandLabel,
        response: context.response,
        status,
      });
      lastSnapshot = snapshot;

      callbacks.onStatusUpdate?.(snapshot, status);

      if (status?.phase === TERMINAL_PHASE) {
        callbacks.onTrackingComplete?.(snapshot, status);

        if (shouldReconcileTerminalStatus(status)) {
          await reconcileUncertainLifecycle({
            commandId,
            commandLabel,
            callbacks,
            context,
            initialStatus: status,
            initialSnapshot: snapshot,
            terminalReported: true,
            windowMs: reconciliationWindowMs,
            pollIntervalMs: reconciliationPollIntervalMs,
          });
        }
        return status;
      }

      await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
    } catch (error) {
      pollErrors += 1;
      if (pollErrors >= MAX_POLL_ERRORS) {
        callbacks.onTrackingUnavailable?.(
          lastSnapshot
            ? {
              ...lastSnapshot,
              trackingIssue: 'unavailable',
            }
            : buildLifecycleSnapshot({
              commandData: context.commandData,
              commandLabel,
              response: context.response,
              status: null,
              trackingIssue: 'unavailable',
            }),
          error,
        );
        return null;
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS));
    }
  }

  callbacks.onTrackingUnavailable?.(
    lastSnapshot
      ? {
        ...lastSnapshot,
        trackingIssue: 'timeout',
      }
      : buildLifecycleSnapshot({
        commandData: context.commandData,
        commandLabel,
        response: context.response,
        status: null,
        trackingIssue: 'timeout',
      }),
    null,
  );

  // The frontend and backend deadlines can race, especially when a POST was
  // delivered but its response was lost. Keep a small, bounded reconciliation
  // window on the existing command ID so a backend timeout and any later
  // execution evidence can still reach the operator.
  await reconcileUncertainLifecycle({
    commandId,
    commandLabel,
    callbacks,
    context,
    initialSnapshot: lastSnapshot,
    terminalReported: false,
    windowMs: reconciliationWindowMs,
    pollIntervalMs: reconciliationPollIntervalMs,
  });
  return null;
}

export async function submitCommandWithLifecycleFeedback(commandData, options = {}) {
  const originPath = window.location.pathname;
  const response = await sendDroneCommand(commandData, { onReceiptChecking: options.onReceiptChecking });
  return trackCommandReceipt(commandData, response, { ...options, originPath });
}

export function trackCommandReceipt(commandData, response, options = {}) {
  if (response?.accepted_for_tracking !== true || !response?.command_id) {
    throw Object.assign(new Error('Command receipt unconfirmed'), { code: 'COMMAND_RECEIPT_UNCONFIRMED' });
  }
  const commandLabel = formatCommandLabel(commandData, response);
  const initialSnapshot = buildLifecycleSnapshot({
    commandData,
    commandLabel,
    response,
  });
  initialSnapshot.originPath = options.originPath || window.location.pathname;
  options.onSubmissionTracked?.(initialSnapshot, response);

  // Persistent modes are refreshed through the shared active-command monitor.
  // Finite commands also get immediate lifecycle polling for operator feedback.
  if (!initialSnapshot.isPersistentMode) {
    void trackCommandLifecycle(
      response.command_id,
      commandLabel,
      resolveFirstStatusWaitMs(options.trackTimeoutMs),
      {
        onStatusUpdate: options.onStatusUpdate,
        onTrackingComplete: options.onTrackingComplete,
        onTrackingUnavailable: options.onTrackingUnavailable,
        onLateEvidence: options.onLateEvidence,
      },
      {
        commandData,
        response,
      },
      {
        windowMs: options.lateReconciliationWindowMs,
        pollIntervalMs: options.lateReconciliationPollIntervalMs,
      },
    );
  }

  return response;
}
