import isEqual from 'lodash/isEqual';
import { canonicalHost } from '../../utilities/networkAddress';
import {
  CUSTOM_FIELD_TYPES,
  coerceMissionCustomFieldValueForEditor,
  inferMissionCustomFieldType,
  parseMissionCustomFieldDraftValue,
} from '../../utilities/missionConfigFields';

const extensionPrefix = 'extensions.';
const positiveInteger = /^[1-9]\d*$/;
const wholeNumber = /^\d+$/;
const colorPattern = /^#[0-9a-f]{6}$/i;

export const removeExtension = Symbol('remove additional field');
export const extensionField = key => extensionPrefix + key;
const isExtension = field => field.startsWith(extensionPrefix);
const extensionName = field => field.slice(extensionPrefix.length);

export function browserSafeValues(value) {
  if (typeof value === 'number') return Number.isFinite(value) && (!Number.isInteger(value) || Number.isSafeInteger(value));
  if (value && typeof value === 'object') return Object.values(value).every(browserSafeValues);
  return true;
}

function positiveIdentity(value) {
  return typeof value === 'string' ? positiveInteger.test(value) : Number.isSafeInteger(value) && value > 0;
}

// Numbers submitted by a browser must survive JSON serialization exactly.
export function validNewAircraftId(value) {
  return positiveInteger.test(value) && Number.isSafeInteger(Number(value));
}

export function validAircraftIdentities(fleet) {
  return fleet.every(row => row && positiveIdentity(row.hw_id) && positiveIdentity(row.pos_id))
    && new Set(fleet.map(row => String(row.hw_id))).size === fleet.length;
}

export function extensionInputFor(value) {
  if (value === null) return { type: CUSTOM_FIELD_TYPES.JSON, value: 'null' };
  const type = inferMissionCustomFieldType(value);
  return { type, value: coerceMissionCustomFieldValueForEditor(type, value) };
}

export function savedFieldValue(row, field) {
  if (isExtension(field)) {
    const key = extensionName(field);
    return Object.hasOwn(row.extensions || {}, key) ? row.extensions[key] : undefined;
  }
  return row[field];
}

export function unchangedAircraftInput(row, field, draft) {
  const saved = savedFieldValue(row, field);
  if (!isExtension(field)) return draft === String(saved ?? '');
  return draft === removeExtension ? saved === undefined : saved !== undefined && isEqual(draft, extensionInputFor(saved));
}

export function parseExtensionInput(draft) {
  if (draft === removeExtension) return undefined;
  if (draft.type === CUSTOM_FIELD_TYPES.NUMBER && !String(draft.value).trim()) throw new Error('Enter a number.');
  if (draft.type === CUSTOM_FIELD_TYPES.COLOR && !/^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(draft.value.trim())) {
    throw new Error('Use #RGB or #RRGGBB.');
  }
  const value = parseMissionCustomFieldDraftValue(draft);
  if (!browserSafeValues(value)) throw new Error('Enter a number the browser can represent exactly, or use text.');
  return value;
}

function parseField(field, draft) {
  if (isExtension(field)) return parseExtensionInput(draft);
  if (field === 'mav_sys_id') {
    if (draft === '') return undefined;
    const value = Number(draft);
    if (!wholeNumber.test(draft) || !Number.isInteger(value) || value < 1 || value > 255) {
      throw new Error('Use 1–255, or leave blank for Auto.');
    }
    return value;
  }
  if (field === 'pos_id' || field === 'mavlink_port' || field === 'baudrate') {
    const number = Number(draft);
    if (!wholeNumber.test(draft) || !Number.isSafeInteger(number) || (field !== 'baudrate' && number < 1)) {
      throw new Error(field === 'baudrate' ? 'Enter a nonnegative whole number.' : 'Enter a positive whole number.');
    }
    if (field === 'mavlink_port' && number > 65535) throw new Error('Enter a port from 1 to 65535.');
    return field === 'pos_id' ? String(number) : number;
  }
  if (field === 'ip') {
    const value = canonicalHost(draft.trim());
    if (!value) throw new Error('Enter an IP address or hostname.');
    return value;
  }
  if (field === 'serial_port' && draft) {
    const parts = draft.replace(/^\//, '').split('/');
    if (parts.some(part => !/^[a-z0-9_.+-]+$/i.test(part) || part === '.' || part === '..')) {
      throw new Error('Enter a device name or path.');
    }
  }
  if (field === 'color') {
    if (!draft) return undefined;
    if (!colorPattern.test(draft)) throw new Error('Use #RRGGBB.');
  }
  return field === 'callsign' ? draft.trim() : draft;
}

function matchesSavedField(row, field, draft) {
  try {
    const saved = savedFieldValue(row, field);
    const value = parseField(field, draft);
    if (field === 'pos_id') return value === String(saved);
    return isEqual(value, saved ?? (field === 'callsign' ? '' : saved));
  } catch {
    return false;
  }
}

export function reviewAircraftEdits(fleet, edits) {
  const saved = new Map(fleet.map(row => [String(row.hw_id), row]));
  const reviewed = new Map();
  for (const [hardware, fields] of edits) {
    const row = saved.get(hardware);
    const remaining = row ? new Map([...fields].filter(([field, draft]) => !matchesSavedField(row, field, draft))) : fields;
    if (remaining.size) reviewed.set(hardware, remaining);
  }
  return reviewed;
}

export function validateAircraftEdits(fleet, edits) {
  const errors = new Map();
  const slots = new Map();
  const setError = (hardware, field, message) => {
    if (!errors.has(hardware)) errors.set(hardware, new Map());
    errors.get(hardware).set(field, message);
  };
  const updated = fleet.map(row => {
    const hardware = String(row.hw_id);
    const fields = edits.get(hardware);
    const saved = { ...row };
    for (const [field, draft] of fields || []) {
      try {
        const value = parseField(field, draft);
        if (isExtension(field)) {
          const key = extensionName(field);
          if (value === undefined) {
            saved.extensions = { ...saved.extensions };
            delete saved.extensions[key];
          } else {
            saved.extensions = { ...saved.extensions, [key]: value };
          }
        } else if (field === 'pos_id') {
          saved.pos_id = typeof row.pos_id === 'string' ? value : Number(value);
        } else if (value === undefined) {
          delete saved[field];
        } else {
          saved[field] = value;
        }
      } catch (error) {
        setError(hardware, field, error instanceof SyntaxError ? 'Enter valid JSON.' : error.message);
      }
    }
    if (!errors.get(hardware)?.has('pos_id')) {
      const slot = String(saved.pos_id);
      const owner = slots.get(slot);
      if (owner) {
        if (fields?.has('pos_id')) setError(hardware, 'pos_id', `Slot P${slot} is also assigned to H${owner}.`);
        if (edits.get(owner)?.has('pos_id')) setError(owner, 'pos_id', `Slot P${slot} is also assigned to H${hardware}.`);
      }
      slots.set(slot, hardware);
    }
    return fields?.size ? saved : row;
  });
  return { fleet: updated, errors };
}

export function readProjectConfiguration(response, id) {
  const { data, headers } = response;
  const payload = data?.configuration?.payload;
  const config = payload?.data;
  const version = payload?.schema_version ?? 1;
  if (!headers?.etag || data?.metadata?.project_id !== id || data.operational_adoption !== false ||
    ![1, 2].includes(version) || !Array.isArray(config?.fleet) || !Array.isArray(config.swarm)) {
    throw new Error('Incomplete project configuration');
  }
  const { desired_revision: revision, desired_digest: digest } = data.metadata;
  const saved = Number.isSafeInteger(revision) && revision > 0 && typeof digest === 'string' && /^[0-9a-f]{64}$/.test(digest)
    ? { project_id: id, revision, digest } : null;
  const editable = browserSafeValues(config);
  if (editable && !validAircraftIdentities(config.fleet)) throw new Error('Invalid aircraft identities');
  return { config, tag: headers.etag, saved, editable, version };
}
