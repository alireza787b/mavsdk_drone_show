import { normalizeSettingValue, settingValue } from './environmentSettings';
import { readEnvProfileEntries } from './environmentProfile';

// Snapshots contain displayable nonsecret fields only. An unknown field never carries its value.
export function settingsSnapshot(entries, values, { explicitOnly = false } = {}) {
  const schema = new Map(entries.map(field => [field.name, field]));
  const result = new Map();
  for (const [name, raw] of Object.entries(values)) {
    const field = schema.get(name);
    if (field?.secret || raw?.secret) { result.set(name, { hidden: true }); continue; }
    if (!field) { result.set(name, { status: 'Unknown' }); continue; }
    if (field.deprecated) { result.set(name, { status: 'Unsupported' }); continue; }
    const nodeEntry = raw && typeof raw === 'object';
    const meta = nodeEntry ? { ...field, ...raw } : field;
    const source = nodeEntry ? (raw.value_present ? 'Saved' : 'Inherited') : 'Saved';
    const value = nodeEntry ? (raw.value_present ? raw.value : raw.default) : raw;
    const normalized = normalizeSettingValue(meta, value);
    result.set(name, { title: field.title, type: meta.value_type, unit: meta.unit || meta.units ||
      (meta.value_type === 'duration_hours' ? 'h' : ''), source, value: normalized,
      text: normalized === null ? 'Unknown' : settingValue(normalized, meta),
      status: normalized === null ? 'Unknown' : null });
  }
  for (const field of entries) {
    if (field.secret) { result.set(field.name, { hidden: true }); continue; }
    if (explicitOnly && !result.has(field.name) && !field.deprecated) {
      result.set(field.name, { title: field.title, type: field.value_type, unit: field.unit || field.units ||
        (field.value_type === 'duration_hours' ? 'h' : ''), source: 'Inherited', value: normalizeSettingValue(field, field.default), text: field.default == null ? 'No override' : settingValue(field.default, field) });
    }
  }
  return result;
}

export function importedSnapshot(text, scope, entries) {
  const payload = JSON.parse(text);
  const { version, defaults_reference: reference } = payload;
  const values = readEnvProfileEntries(text, scope, scope === 'gcs' ? [1, 2] : [1]);
  if (Object.keys(values).length > 4096 || Object.values(values).some(value =>
    !['string','boolean'].includes(typeof value) && !Number.isFinite(value))) throw new Error('Unsupported profile entries.');
  let metadata = entries;
  if (reference) {
    if (reference.version !== 1 || !/^[a-f0-9]{64}$/.test(reference.registry_digest) ||
        !/^[a-f0-9]{40}$/.test(reference.source_commit) || !reference.fields ||
        Array.isArray(reference.fields) || Object.keys(reference.fields).length > 512) throw new Error('Invalid defaults reference.');
    metadata = entries.map(field => {
      const saved = reference.fields[field.name];
      if (!saved) return field;
      if (!['boolean','integer','duration_hours','float','string'].includes(saved.value_type)) throw new Error('Invalid setting type in defaults reference.');
      return { ...field, value_type: saved.value_type };
    });
  }
  return { version, snapshot: settingsSnapshot(metadata, values) };
}

export function compareSettings(left, right) {
  const rows = [];
  for (const name of new Set([...left.keys(), ...right.keys()])) {
    const a = left.get(name), b = right.get(name);
    if (a?.hidden || b?.hidden) continue;
    let status;
    if (a?.status || b?.status) status = a?.status || b.status;
    else if (!a || !b) status = 'Missing';
    else if (a.type !== b.type || a.unit !== b.unit) status = 'Incompatible';
    else status = a.value === b.value && a.source === b.source ? 'Same' : 'Changed';
    rows.push({ name, title: a?.title || b?.title || name, status, left: a, right: b });
  }
  return rows.sort((a,b) => Number(a.status === 'Same') - Number(b.status === 'Same') || a.name.localeCompare(b.name));
}
