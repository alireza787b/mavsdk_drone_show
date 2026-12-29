import { attachDroneRuntimeClock } from '../../constants/fieldMappings';
import { getFleetSpacing } from './fleetFormation';

test('Overview compares body-relative spacing in the station observation clock and expires it while cached', () => {
  const received = 1780000000000;
  const station = received - 60000;
  const members = [{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1', frame: 'body', offset_x: 10, offset_y: 0 }];
  const observations = new Map(members.map(({ hw_id }) => [hw_id, {
    current: true, position: { current: true },
    raw: attachDroneRuntimeClock({ position_lat: 45, position_long: 40, global_position_valid: true,
      global_position_age_ms: 100, attitude_timestamp_ms: station - 150, yaw: 90 }, { receivedAtMs: received, serverNowMs: station }),
  }]));

  // The shared display tick can be slightly older than a just-received observation.
  const result = getFleetSpacing({ drones: members }, members, observations, received - 100, received).get('2');
  expect(result).toMatchObject({ distanceM: 10 });
  expect(result.lat).toBeCloseTo(45, 6);
  expect(result.lon).toBeGreaterThan(40);
  expect(getFleetSpacing({ drones: members }, members, observations, received + 4900, received).get('2'))
    .toMatchObject({ reason: 'Parent position unavailable' });
});
