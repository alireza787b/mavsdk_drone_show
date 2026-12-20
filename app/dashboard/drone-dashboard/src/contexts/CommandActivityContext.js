import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import PropTypes from 'prop-types';

import { getActiveCommands, getRecentCommands } from '../services/droneApiService';
import { buildLifecycleSnapshotFromStatus } from '../utilities/commandLifecycleFeedback';

const CommandActivityContext = createContext(null);
const resultKey = snapshot => JSON.stringify([snapshot.commandId, snapshot.outcome, snapshot.trackingIssue]);
const MAX_COMMAND_MONITORS = 8;
const MAX_COMMAND_HISTORY = 50;
const MAX_DISMISSED_COMMAND_IDS = 64;
const ACTIVE_COMMAND_REFRESH_MS = 2000;
const RECENT_COMMAND_REFRESH_MS = 15000;

function sortCommandMonitors(monitors = []) {
  return [...monitors].sort((left, right) => {
    const leftPriority = left?.isTerminal || left?.trackingIssue ? 1 : 0;
    const rightPriority = right?.isTerminal || right?.trackingIssue ? 1 : 0;

    if (leftPriority !== rightPriority) {
      return leftPriority - rightPriority;
    }

    return Number(right?.updatedAtMs || 0) - Number(left?.updatedAtMs || 0);
  });
}

function mergeSnapshots(previousMonitors, incomingSnapshots, limit = MAX_COMMAND_MONITORS) {
  const normalizedSnapshots = (Array.isArray(incomingSnapshots) ? incomingSnapshots : [incomingSnapshots])
    .filter((snapshot) => snapshot?.commandId);

  if (normalizedSnapshots.length === 0) {
    return previousMonitors;
  }

  let next = [...previousMonitors];

  normalizedSnapshots.forEach((snapshot) => {
    const existing = next.find((item) => item.commandId === snapshot.commandId);
    if (existing && ((existing.isTerminal && !snapshot.isTerminal)
      || Number(existing.updatedAtMs || 0) > Number(snapshot.updatedAtMs || 0))) {
      return;
    }

    const merged = existing ? { ...existing, ...snapshot } : snapshot;
    next = [
      merged,
      ...next.filter((item) => item.commandId !== snapshot.commandId),
    ];
  });

  return sortCommandMonitors(next).slice(0, limit);
}

export const useCommandActivity = () => {
  const context = useContext(CommandActivityContext);
  if (!context) {
    throw new Error('useCommandActivity must be used within a CommandActivityProvider');
  }
  return context;
};

export const CommandActivityProvider = ({ children }) => {
  const [commandMonitors, setCommandMonitors] = useState([]);
  const [commandHistory, setCommandHistory] = useState([]);
  const [activeObservation, setActiveObservation] = useState(null);
  const [seenResults, setSeenResults] = useState(new Set());
  const sessionIds = useRef(new Set());
  const commandMonitorsRef = useRef(commandMonitors);
  const dismissedCommandIdsRef = useRef(new Set());

  const mergeCommandMonitors = useCallback((snapshots, source) => {
    const reported = Array.isArray(snapshots) ? snapshots : [snapshots];
    // A terminal record fetched from the journal is new only after local tracking
    // or an active observation. Browser and GCS clocks need not agree.
    for (const snapshot of reported) {
      if (!snapshot?.commandId || (source === 'poll' && snapshot.isTerminal)) continue;
      const ids = sessionIds.current;
      ids.delete(snapshot.commandId);
      ids.add(snapshot.commandId);
      if (ids.size > MAX_COMMAND_HISTORY + MAX_COMMAND_MONITORS) ids.delete(ids.values().next().value);
    }
    const terminal = reported.filter((snapshot) => snapshot?.commandId && snapshot.isTerminal);
    if (terminal.length) setCommandHistory((previous) => mergeSnapshots(previous, terminal, MAX_COMMAND_HISTORY));
    const incoming = reported
      .filter((snapshot) => (
        snapshot?.commandId
        && !dismissedCommandIdsRef.current.has(snapshot.commandId)
      ));
    if (incoming.length === 0) {
      return;
    }
    setCommandMonitors((previous) => mergeSnapshots(previous, incoming));
  }, []);

  useEffect(() => {
    commandMonitorsRef.current = commandMonitors;
  }, [commandMonitors]);

  const dismissCommandMonitor = useCallback((commandId) => {
    if (!commandId) {
      return;
    }

    const dismissed = dismissedCommandIdsRef.current;
    dismissed.delete(commandId);
    dismissed.add(commandId);
    while (dismissed.size > MAX_DISMISSED_COMMAND_IDS) {
      dismissed.delete(dismissed.values().next().value);
    }
    setCommandMonitors((previous) => previous.filter((item) => item.commandId !== commandId));
  }, []);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    let activePending = null, recentPending = null;

    const statusListToSnapshots = (commands = []) => {
      const seen = new Set();
      return commands
        .filter((status) => {
          const commandId = status?.command_id;
          if (!commandId || seen.has(commandId)) {
            return false;
          }
          seen.add(commandId);
          return true;
        })
        .map((status) => buildLifecycleSnapshotFromStatus(status))
        .filter(Boolean);
    };

    const fetchActiveSnapshots = () => {
      if (!activePending) activePending = getActiveCommands({ signal: controller.signal, timeout: 10000 })
        .then(response => {
          if (!Array.isArray(response?.commands)) throw new Error('Invalid active command response');
          const snapshots = statusListToSnapshots(response.commands);
          if (!cancelled) setActiveObservation({ snapshots, receivedAtMs: Date.now() });
          return snapshots;
        })
        .finally(() => { activePending = null; });
      return activePending;
    };

    const fetchRecentSnapshots = () => {
      if (!recentPending) recentPending = getRecentCommands({ limit: MAX_COMMAND_HISTORY }, { signal: controller.signal, timeout: 10000 })
        .then(response => statusListToSnapshots(response?.commands || []))
        .finally(() => { recentPending = null; });
      return recentPending;
    };

    const mergeIfLive = (snapshots) => {
      if (cancelled || !Array.isArray(snapshots) || snapshots.length === 0) {
        return;
      }

      mergeCommandMonitors(snapshots, 'poll');
    };

    const hydrateCommandMonitors = async () => {
      try {
        const [activeSnapshots, recentSnapshots] = await Promise.all([
          fetchActiveSnapshots(),
          fetchRecentSnapshots(),
        ]);
        mergeIfLive([...activeSnapshots, ...recentSnapshots]);
      } catch (error) {
        console.error('Failed to hydrate command monitors', error);
      }
    };

    const refreshActiveCommandMonitors = async () => {
      try {
        const activeSnapshots = await fetchActiveSnapshots();
        mergeIfLive(activeSnapshots);

        if (cancelled) {
          return;
        }

        const activeIds = new Set(activeSnapshots.map((snapshot) => snapshot.commandId));
        const unresolvedMonitorIds = commandMonitorsRef.current
          .filter((snapshot) => snapshot?.commandId && !snapshot.isTerminal && !snapshot.trackingIssue)
          .map((snapshot) => snapshot.commandId);
        const missingIds = unresolvedMonitorIds.filter((commandId) => !activeIds.has(commandId));

        if (missingIds.length > 0) {
          const recentSnapshots = await fetchRecentSnapshots();
          mergeIfLive(recentSnapshots);
        }
      } catch (error) {
        console.error('Failed to refresh active command monitors', error);
      }
    };

    const refreshRecentCommandMonitors = async () => {
      try {
        const recentSnapshots = await fetchRecentSnapshots();
        mergeIfLive(recentSnapshots);
      } catch (error) {
        console.error('Failed to refresh recent command monitors', error);
      }
    };

    hydrateCommandMonitors();
    const activeInterval = setInterval(() => {
      if (!activePending && !document.hidden) void refreshActiveCommandMonitors();
    }, ACTIVE_COMMAND_REFRESH_MS);
    const recentInterval = setInterval(() => {
      if (!recentPending && !document.hidden) void refreshRecentCommandMonitors();
    }, RECENT_COMMAND_REFRESH_MS);

    return () => {
      cancelled = true;
      controller.abort();
      clearInterval(activeInterval);
      clearInterval(recentInterval);
    };
  }, [mergeCommandMonitors]);

  const sortedCommandMonitors = useMemo(
    () => sortCommandMonitors(commandMonitors),
    [commandMonitors],
  );
  const primaryMonitor = sortedCommandMonitors.find((monitor) => !monitor?.isTerminal) || null;
  const recentCommandMonitors = sortedCommandMonitors
    .filter((monitor) => monitor?.commandId !== primaryMonitor?.commandId)
    .slice(0, 4);

  const commandLifecycleCallbacks = useMemo(() => ({
    onSubmissionTracked: mergeCommandMonitors,
    onStatusUpdate: mergeCommandMonitors,
    onTrackingComplete: mergeCommandMonitors,
    onTrackingUnavailable: mergeCommandMonitors,
  }), [mergeCommandMonitors]);

  const newResults = useMemo(() => commandHistory.filter(row =>
    sessionIds.current.has(row.commandId) && !seenResults.has(resultKey(row))), [commandHistory, seenResults]);
  const clearResults = useCallback(rows => setSeenResults(previous =>
    new Set([...previous, ...rows.map(resultKey)].slice(-MAX_DISMISSED_COMMAND_IDS))), []);

  const value = useMemo(() => ({
    newResults, clearResults,
    commandMonitors: sortedCommandMonitors,
    commandHistory,
    activeObservation,
    primaryMonitor,
    recentCommandMonitors,
    mergeCommandMonitors,
    dismissCommandMonitor,
    commandLifecycleCallbacks,
  }), [
    commandHistory,
    newResults, clearResults,
    activeObservation,
    commandLifecycleCallbacks,
    dismissCommandMonitor,
    mergeCommandMonitors,
    primaryMonitor,
    recentCommandMonitors,
    sortedCommandMonitors,
  ]);

  return (
    <CommandActivityContext.Provider value={value}>
      {children}
    </CommandActivityContext.Provider>
  );
};

CommandActivityProvider.propTypes = {
  children: PropTypes.node.isRequired,
};

export default CommandActivityContext;
