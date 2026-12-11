// Presentation and query semantics for the operator log workspace.
export function logError(error) {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object') return [detail.message || detail.error, detail.ulog_capability?.detail].filter(Boolean).join(' ') || 'Request unavailable.';
  return error?.message || 'Request unavailable.';
}

export function utcInput(value) {
  if (!value?.trim()) return null;
  const match = value.trim().match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?Z?$/);
  if (!match) throw new Error('Use UTC: YYYY-MM-DDTHH:mm:ssZ.');
  const [, year, month, day, hour, minute, second = '0', millis = '0'] = match;
  const date = new Date(Date.UTC(+year, +month - 1, +day, +hour, +minute, +second, Number(millis.padEnd(3, '0'))));
  if (date.getUTCFullYear() !== +year || date.getUTCMonth() !== +month - 1 || date.getUTCDate() !== +day
    || date.getUTCHours() !== +hour || date.getUTCMinutes() !== +minute || date.getUTCSeconds() !== +second) throw new Error('Enter a valid UTC date and time.');
  return date.toISOString();
}

export function historyQuery({ level, component, search, start, end }) {
  const since = utcInput(start), until = utcInput(end);
  if (since && until && since >= until) throw new Error('From UTC must be before To UTC.');
  return { level: level || undefined, component: component || undefined, search: search || undefined,
    since: since || undefined, until: until || undefined };
}

export function recordTime(value) {
  if (!value) return 'Unknown time';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toISOString().replace('T', ' ').replace('Z', ' UTC');
}

export function matchesLog(entry, search) {
  if (!search) return true;
  return [entry.msg, entry.component, entry.level, entry.source, entry.drone_id, JSON.stringify(entry.extra || {})]
    .filter(value => value != null).join(' ').toLowerCase().includes(search.toLowerCase());
}

// Command links stay source-bounded. Hardware IDs in the URL only scope log
// inspection and never become command targets.
const LOG_ID = /^[a-zA-Z0-9_-]{1,128}$/;

export function commandLogsHref(commandId, aircraft = [], commandAt = 0) {
  const params = new URLSearchParams({ command: commandId });
  for (const id of aircraft) params.append('aircraft', id);
  if (Number.isSafeInteger(commandAt) && commandAt > 0) params.set('at', String(commandAt));
  return `/logs?${params}`;
}

export function commandLogScope(search) {
  const params = new URLSearchParams(search);
  const command = params.get('command');
  if (!command || !LOG_ID.test(command)) return null;
  const at = Number(params.get('at'));
  return { command, at: Number.isSafeInteger(at) && at > 0 ? at : 0,
    aircraft: [...new Set(params.getAll('aircraft').filter(id => LOG_ID.test(id)))].slice(0, 100) };
}

export function commandSessionCandidates(sessions, commandAt) {
  return sessions.filter(({ session_id }) => {
    const match = /^s_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:_[0-9]+)?$/.exec(session_id);
    if (!match || !commandAt) return true;
    const [, year, month, day, hour, minute, second] = match.map(Number);
    return Date.UTC(year, month - 1, day, hour, minute, second) <= commandAt + 1000;
  }).slice(0, 5);
}
