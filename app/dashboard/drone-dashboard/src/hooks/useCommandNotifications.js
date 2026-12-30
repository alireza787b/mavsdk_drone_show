import { useCallback, useEffect, useMemo, useState } from 'react';
import { notifyCommandResult } from '../utilities/toastFeedback';

const MAX_RECEIPTS = 64;
const resultKey = row => JSON.stringify([row.outcome, row.lateEvidence?.result,
  row.lateEvidence?.succeeded, row.lateEvidence?.failed]);

function loadReceipts(key) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || '[]');
    return new Map(saved.filter(item => Array.isArray(item) && typeof item[0] === 'string'
      && item[1] && typeof item[1] === 'object').slice(-MAX_RECEIPTS));
  } catch {
    return new Map();
  }
}

// Persist identity and read state only. The command journal owns outcomes.
export default function useCommandNotifications(scope, history) {
  const key = scope && `mds.activity.v1:${scope}`;
  const [receipts, setReceipts] = useState(() => key ? loadReceipts(key) : new Map());

  useEffect(() => {
    if (!key) return;
    try {
      sessionStorage.setItem(key, JSON.stringify([...receipts]));
    } catch { /* Continue with in-memory feedback when storage is disabled. */ }
  }, [key, receipts]);

  const track = useCallback(({ commandId, originPath }) => {
    setReceipts(previous => {
      const known = previous.get(commandId);
      if (known && (!originPath || known.origin)) return previous;
      const next = new Map(previous);
      next.set(commandId, { ...known, origin: originPath });
      if (next.size > MAX_RECEIPTS) next.delete(next.keys().next().value);
      return next;
    });
  }, []);

  const recordResults = useCallback((rows, field) => {
    setReceipts(previous => {
      const next = new Map(previous);
      for (const row of rows) {
        const receipt = next.get(row.commandId);
        if (receipt) next.set(row.commandId, { ...receipt, [field]: resultKey(row) });
      }
      return next;
    });
  }, []);

  useEffect(() => {
    const changed = history.filter(row => {
      const receipt = receipts.get(row.commandId);
      return receipt && !row.activeSwarmReturnId && receipt.result !== resultKey(row);
    });
    if (!changed.length) return;
    for (const row of changed) {
      const origin = receipts.get(row.commandId).origin;
      if (!row.completedSwarmReturnId && origin && origin !== window.location.pathname) notifyCommandResult(row);
    }
    recordResults(changed, 'result');
  }, [history, receipts, recordResults]);

  const clearResults = useCallback(rows => recordResults(rows, 'cleared'), [recordResults]);
  const newResults = useMemo(() => history.filter(row => {
    const receipt = receipts.get(row.commandId);
    return receipt && !row.activeSwarmReturnId && !row.completedSwarmReturnId && receipt.cleared !== resultKey(row)
      && !['completed', 'superseded'].includes(row.outcome);
  }), [history, receipts]);
  return { track, newResults, clearResults };
}
