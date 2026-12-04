import { toFiniteTelemetryNumber, resolveMslAltitude, resolveCommonAltitude, formatAltitudeMeters } from './telemetryAltitude';
import { buildGlobeDroneViewModels } from './globeTelemetryViewModel';
const cases = require('../../../../../tests/fixtures/altitude-observations.json');

test.each(cases)('$name stays distinct through the shared readout and Globe', ({ value, expected, fresh }) => {
  const altitude_report = { display_m: value, source: expected === null ? 'unavailable' : 'relative_home', label: 'REL',
    available: expected !== null, valid: expected !== null, stale: !fresh };
  const drone = { hw_id: '1', altitude_report };
  expect(resolveMslAltitude(drone).value).toBe(expected);
  expect(buildGlobeDroneViewModels({ 1: drone })[0].altitude_available).toBe(expected !== null);
  expect(formatAltitudeMeters(value, 'REL')).toBe(expected === null ? 'Alt n/a' : `${Math.abs(expected) >= 10 ? expected.toFixed(0) : expected.toFixed(1)} m REL`);
});

test.each([undefined, null, '', '  ', false, true, [], {}, NaN, Infinity, -Infinity])('invalid telemetry %p is absent', value => {
  expect(toFiniteTelemetryNumber(value)).toBeNull();
});

test('fleet uses AMSL and keeps own-home height separate; home edits cannot alter comparison', () => {
  const report = { display_m: 5, label: 'REL', source: 'relative_home', sources: {
    absolute_msl: { valid: true, value_m: 150, fresh: true, age_ms: 20, timing_status: 'known' },
    relative_home: { valid: true, value_m: 5 },
  } };
  expect(resolveCommonAltitude({ altitude_report: report }).value).toBe(150);
  expect(resolveCommonAltitude({ altitude_report: { ...report, display_m: 8 } }).value).toBe(150);
  expect(resolveMslAltitude({ altitude_report: report }).value).toBe(5);
  expect(resolveCommonAltitude({ altitude_report: { ...report, sources: {} } }).value).toBeNull();
});
