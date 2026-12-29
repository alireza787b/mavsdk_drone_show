const STATES = {
  current: { label: 'Synced', tone: 'good' },
  pending: { label: 'Pending', tone: 'warning' },
  review: { label: 'Review', tone: 'warning' },
  last_seen: { label: 'Last seen', tone: 'muted' },
  unknown: { label: 'Unknown', tone: 'muted' },
};

/** Only the station can confirm that a receiver matches its current assignment. */
export function classifyDataSettings(heartbeat, online, feedCurrent = true) {
  const evidence = heartbeat?.data_settings;
  if (!feedCurrent) return { state: 'unknown', ...STATES.unknown, detail: 'The current station assignment could not be checked.' };
  if (!online || heartbeat?.presence?.heartbeat_recent === false) {
    const observed = evidence && evidence.state !== 'unknown';
    return { ...evidence, state: observed ? 'last_seen' : 'unknown', ...STATES[observed ? 'last_seen' : 'unknown'],
      detail: observed ? 'Aircraft is offline. Waiting for fresh confirmation.' : 'No confirmed data and settings observation.' };
  }
  const state = Object.hasOwn(STATES, evidence?.state) ? evidence.state : 'unknown';
  return { ...evidence, state, ...STATES[state], detail: evidence?.detail || 'No current station assignment evidence.' };
}
