import { spacingObservations, inspectedBranch } from './swarmSpacing';

const origin = { position_lat: 0, position_long: 0, global_position_valid: true, global_position_age_ms: 10,
  available: true, attitude_timestamp_ms: 19900, yaw: 90, frame: 'ned', offset_x: 0, offset_y: 0 };
const relay = [
  { ...origin, hw_id: '1', follow: '0' },
  { ...origin, hw_id: '2', follow: '1', frame: 'body', offset_x: 4, position_long: 5 / 111195 },
  { ...origin, hw_id: '3', follow: '2', offset_x: 5, position_long: 5 / 111195, position_lat: 5 / 111195 },
  { ...origin, hw_id: '4', follow: '1', offset_x: -5, position_lat: -5 / 111195 },
];

test('body axes use live parent heading and relay offsets use the immediate observed parent', () => {
  const spacing = spacingObservations(relay, 20000, 20000);
  expect(spacing.has('1')).toBe(false);
  expect(spacing.get('2').distanceM).toBeCloseTo(1);
  expect(spacing.get('3').distanceM).toBeCloseTo(0);
  expect(spacing.get('4').distanceM).toBeCloseTo(0);
  expect(inspectedBranch(relay, '2')).toEqual(new Set(['1', '2', '3']));
});

test('missing heading, invalid offsets or delayed telemetry never produce invented positions', () => {
  const stale = spacingObservations([{ ...relay[0], attitude_timestamp_ms: 10000 }, ...relay.slice(1)], 20000, 20000);
  expect(stale.get('2').reason).toMatch(/heading/);
  expect(stale.get('4').distanceM).toBeCloseTo(0);
  expect(spacingObservations(relay, 25000, 20000).get('3').reason).toMatch(/position/);
  expect(spacingObservations([relay[0], { ...relay[1], offset_y: null }], 20000, 20000).get('2').reason).toMatch(/Spacing/);
});

test('signed errors use the measured direct parent and oldest input, never a home-relative height', () => {
  const leader = { ...relay[0], position_alt: 105 };
  const child = { ...relay[1], position_alt: 108, offset_z: 2 };
  const comparison = spacingObservations([leader, child], 20100, 20000).get('2');
  expect(comparison).toMatchObject({ ageMs: 200, alt: 107, upM: 1 });
  expect(comparison.eastM).toBeCloseTo(1);
  expect(comparison.northM).toBeCloseTo(0);
  expect(spacingObservations([{ ...relay[0], relative_altitude_m: 10 }, child], 20100, 20000).get('2'))
    .toMatchObject({ upM: null, alt: null });
});
