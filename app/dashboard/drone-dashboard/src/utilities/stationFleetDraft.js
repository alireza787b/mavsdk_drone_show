import isEqual from 'lodash/isEqual';

// Preserve locally edited fields and take fresh values for the rest. A field
// changed independently to two different values requires operator review.
export function mergeAircraftDraft(previous, draft, incoming) {
  const row = { ...incoming };
  let conflict = false;
  for (const key of new Set([...Object.keys(previous), ...Object.keys(draft)])) {
    if (!isEqual(previous[key], draft[key])) {
      if (!isEqual(incoming[key], previous[key]) && !isEqual(incoming[key], draft[key])) conflict = true;
      if (Object.hasOwn(draft, key)) row[key] = draft[key];
      else delete row[key];
    }
  }
  return { row, conflict };
}

export function mergeFleetDraft(previous, draft, incoming) {
  if (isEqual(previous, incoming)) return { draft, conflict: false };
  if (isEqual(previous, draft)) return { draft: incoming, conflict: false };

  const byId = rows => new Map(rows.map(row => [row.hw_id, row]));
  const before = byId(previous);
  const local = byId(draft);
  const remote = byId(incoming);
  if (before.size !== previous.length || local.size !== draft.length || remote.size !== incoming.length) {
    return { draft, conflict: true };
  }

  const merged = [];
  let conflict = false;
  for (const row of incoming) {
    const was = before.get(row.hw_id);
    const edit = local.get(row.hw_id);
    if (!was) {
      if (edit && !isEqual(edit, row)) conflict = true;
      merged.push(edit ?? row);
    } else if (edit) {
      const result = mergeAircraftDraft(was, edit, row);
      merged.push(result.row);
      if (result.conflict) conflict = true;
    } else if (!isEqual(was, row)) {
      conflict = true; // Local removal of an aircraft edited on the station.
    }
  }
  for (const row of draft) {
    if (!remote.has(row.hw_id) && !isEqual(before.get(row.hw_id), row)) {
      if (before.has(row.hw_id)) conflict = true; // Locally edited, remotely removed.
      merged.push(row);
    }
  }
  return { draft: merged, conflict };
}
