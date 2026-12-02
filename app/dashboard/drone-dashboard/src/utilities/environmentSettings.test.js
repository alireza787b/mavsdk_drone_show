import { groupLabel, groupSettings, normalizeSettingValue } from './environmentSettings';

test('float choices normalize JSON numbers and text to the exact declared option', () => {
  const entry = { value_type: 'float', allowed_values: ['1.0', '2.0'] };
  for (const raw of [2, '2', '2.000', '2e0']) expect(normalizeSettingValue(entry, raw)).toBe('2.0');
  expect(normalizeSettingValue(entry, '2.01')).toBeNull();
});

test.each(['integer', 'duration_hours'])('%s rejects an imprecise JSON number and keeps every digit of a quoted integer', value_type => {
  const entry = { value_type, allowed_values: [] };
  const largestSafe = Number.MAX_SAFE_INTEGER;
  expect(normalizeSettingValue(entry, largestSafe)).toBe(String(largestSafe));
  for (const digits of ['9007199254740993', '-9007199254740993']) {
    expect(normalizeSettingValue(entry, JSON.parse(digits))).toBeNull();
    expect(normalizeSettingValue(entry, digits)).toBe(digits);
  }
});

test('numeric bounds apply without rounding a quoted integer', () => {
  const entry = { value_type: 'integer', exclusive_minimum: 0, maximum: 9007199254740992 };
  expect(normalizeSettingValue(entry, '0')).toBeNull();
  expect(normalizeSettingValue(entry, '1.5')).toBeNull();
  expect(normalizeSettingValue(entry, '9007199254740992')).toBe('9007199254740992');
  expect(normalizeSettingValue(entry, '9007199254740993')).toBeNull();
  expect(normalizeSettingValue({ value_type: 'float', maximum: 1.5 }, '1.5')).toBe('1.5');
  expect(normalizeSettingValue({ value_type: 'float', maximum: 1.5 }, '1.51')).toBeNull();
});

test.each(['constructor', 'toString', '__proto__'])('treats a new group identifier %s as a label on older servers', domain => {
  const entry = { domain };
  expect(groupSettings([entry])[domain]).toEqual([entry]);
  expect(groupLabel(entry)).toBe(domain);
  expect(groupLabel({ ...entry, group_label: 'Weather station' })).toBe('Weather station');
});

test('inclusive minimum accepts equal values and rejects values below the bound', () => {
  const count = { value_type: 'integer', minimum: 1 };
  expect(normalizeSettingValue(count, '1')).toBe('1');
  expect(normalizeSettingValue(count, '0')).toBeNull();
  const ratio = { value_type: 'float', minimum: 1 / 24 };
  expect(normalizeSettingValue(ratio, String(1 / 24))).toBe(String(1 / 24));
  expect(normalizeSettingValue(ratio, '0.04')).toBeNull();
});
