/* global BigInt */
const DOMAIN_LABELS = {
  agent: 'Simurgh', auth: 'Auth', connectivity: 'Connectivity', frontend: 'Frontend',
  git: 'Git', logging: 'Logging', mavlink: 'MAVLink', px4: 'PX4', runtime: 'Runtime',
  sitl: 'SITL', system: 'System',
};

export function groupLabel(entry) {
  const domain = entry.domain || 'system';
  return entry.group_label || (Object.hasOwn(DOMAIN_LABELS, domain) ? DOMAIN_LABELS[domain] : domain);
}

export function groupSettings(entries) {
  const groups = Object.create(null);
  for (const entry of entries) {
    const domain = entry.domain || 'system';
    if (!groups[domain]) groups[domain] = [];
    groups[domain].push(entry);
  }
  return groups;
}

export function settingDisplayValue(entry) {
  if (entry.secret) {
    return entry.secret_configured ? 'Configured' : 'Unset';
  }
  if (!entry.value_present || entry.value === null || entry.value === undefined || entry.value === '') {
    if (entry.inherited_value != null) return `Project: ${settingValue(entry.inherited_value, entry)}`;
    return entry.default === null || entry.default === undefined || entry.default === '' ? 'Unset' : `Default: ${settingValue(entry.default, entry)}`;
  }
  return settingValue(entry.value, entry);
}

export function filterSettings(entries, query, showAdvanced, domain = 'all') {
  const text = query.trim().toLowerCase();
  const qualified = text.startsWith('params.');
  const attribute = text.slice('params.'.length);
  return entries.filter((entry) => {
    if (domain !== 'all' && entry.domain !== domain) return false;
    const searchableKey = !entry.secret && !entry.deprecated && ['operator', 'advanced'].includes(entry.ui_visibility || 'operator');
    if (qualified) return searchableKey && Boolean(attribute) && entry.params_attribute?.toLowerCase() === attribute;
    const name = entry.name.toLowerCase();
    if (searchableKey && text && (text === name || `mds_${text}` === name || entry.title?.toLowerCase().includes(text))) return true;
    if (!showAdvanced && ['advanced', 'diagnostic', 'hidden'].includes(entry.ui_visibility)) return false;
    if (!text) return true;
    return [entry.name, entry.title, entry.domain, entry.value_type, entry.notes, entry.docs, settingDisplayValue(entry)]
      .join(' ').toLowerCase().includes(text);
  });
}


export const isNumericSetting = entry => ['integer', 'duration_hours', 'float'].includes(entry.value_type);

export function isUnsafeSettingInteger(entry, value) {
  return ['integer', 'duration_hours'].includes(entry.value_type) && typeof value === 'number' &&
    Number.isInteger(value) && !Number.isSafeInteger(value);
}

function booleanValue(value) {
  const text = String(value).trim().toLowerCase();
  if (['true', '1', 'yes', 'on', 'enabled'].includes(text)) return 'true';
  if (['false', '0', 'no', 'off', 'disabled'].includes(text)) return 'false';
  return null;
}

export function settingValue(value, entry) {
  if (entry.value_type === 'boolean') {
    const canonical = booleanValue(value);
    if (canonical !== null) return canonical === 'true' ? 'Enabled' : 'Disabled';
  }
  return value === '' ? 'Empty string' : String(value);
}

export function inheritedLabel(entry) {
  const value = entry.inherited_value ?? entry.default;
  return value == null ? 'Inherited' : `Inherited (${settingValue(value, entry)})`;
}

// Return a native profile string. A missing or invalid scalar has no canonical value.
export function normalizeSettingValue(entry, value) {
  if (!['string', 'boolean'].includes(typeof value) && !Number.isFinite(value)) return null;
  let text = String(value).trim();
  if (entry.value_type === 'boolean') {
    text = booleanValue(value);
    if (text == null) return null;
  } else if (isNumericSetting(entry)) {
    const integer = entry.value_type !== 'float';
    const syntax = integer ? /^[+-]?\d+$/ : /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;
    if (!syntax.test(text) || isUnsafeSettingInteger(entry, value)) return null;
    const number = integer ? BigInt(text) : Number(text);
    if (!integer && !Number.isFinite(number)) return null;
    if (entry.minimum != null && number < entry.minimum) return null;
    if (entry.exclusive_minimum != null && number <= entry.exclusive_minimum) return null;
    if (entry.maximum != null && number > entry.maximum) return null;
    text = String(number);
  } else if (typeof value !== 'string') {
    return null;
  }
  if (!entry.allowed_values?.length) return text;
  const choice = entry.allowed_values.find(option => entry.value_type === 'float'
    ? Number(option) === Number(text) : String(option).toLowerCase() === text.toLowerCase());
  return choice == null ? null : String(choice);
}
