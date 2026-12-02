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

test.each(['constructor', 'toString', '__proto__'])('treats a new group identifier %s as a label on older servers', domain => {
  const entry = { domain };
  expect(groupSettings([entry])[domain]).toEqual([entry]);
  expect(groupLabel(entry)).toBe(domain);
  expect(groupLabel({ ...entry, group_label: 'Weather station' })).toBe('Weather station');
});
