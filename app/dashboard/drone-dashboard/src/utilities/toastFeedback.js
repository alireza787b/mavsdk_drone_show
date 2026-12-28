import { toast } from 'react-toastify';

const throttledToastState = new Map();
const MAX_RECENT_NOTICES = 128;

export function toastThrottled(level, key, message, options = {}) {
  const normalizedLevel = typeof toast[level] === 'function' ? level : 'info';
  const normalizedKey = String(key || 'default');
  const normalizedMessage = String(message || 'Unexpected error');
  const cooldownMs = Number(options.cooldownMs || 12000);
  const now = Date.now();
  const stateKey = `${normalizedLevel}:${normalizedKey}`;
  const previous = throttledToastState.get(stateKey);

  if (previous && previous.message === normalizedMessage && now - previous.timestamp < cooldownMs) {
    return false;
  }

  throttledToastState.delete(stateKey);
  throttledToastState.set(stateKey, {
    message: normalizedMessage,
    timestamp: now,
  });

  if (throttledToastState.size > MAX_RECENT_NOTICES) {
    throttledToastState.delete(throttledToastState.keys().next().value);
  }
  toast[normalizedLevel](normalizedMessage, {
    toastId: options.toastId || stateKey,
    ...options,
  });
  return true;
}

export function toastErrorThrottled(key, message, options = {}) {
  return toastThrottled('error', key, message, options);
}

export function toastWarningThrottled(key, message, options = {}) {
  return toastThrottled('warning', key, message, options);
}

export function toastInfoThrottled(key, message, options = {}) {
  return toastThrottled('info', key, message, options);
}

export function clearThrottledToast(key) {
  const normalizedKey = String(key || 'default');
  ['error', 'warning', 'info', 'success'].forEach((level) => {
    throttledToastState.delete(`${level}:${normalizedKey}`);
  });
}

export function notifyCommandResult(row) {
  const outcome = row.outcome;
  const result = row.lateEvidence?.label || row.releaseIssue || ({
    completed: 'Complete',
    partial: 'Partial result',
    cancelled: 'Cancelled',
    timeout: 'Outcome unconfirmed',
    failed: 'Failed',
  })[outcome];
  if (!result) return;
  const level = outcome === 'failed' ? 'error'
    : ['timeout', 'partial'].includes(outcome) ? 'warning' : 'info';
  toastThrottled(level, `command-${row.commandId}`, `${row.commandLabel} · ${result}`, {
    toastId: `command-${row.commandId}`,
  });
}
