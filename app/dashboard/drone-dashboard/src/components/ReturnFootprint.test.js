import React from 'react';
import { render, screen } from '@testing-library/react';
import ReturnFootprint, { landingEstimates } from './ReturnFootprint';

const home = { latitude: 48, longitude: 2 };
const plan = { leader_destination: home, leader_hw_id: '1', target_drone_ids: ['1', '2', '3'] };
const members = [
  { hw_id: '1', callsign: 'NORTH', follow: '0', launch_position: home, yaw: 60, attitude_timestamp_ms: 10000, available: true },
  { hw_id: '2', follow: '1', frame: 'body', offset_x: 6, offset_y: 0,
    launch_position: { ...home, latitude: 48 + 6 / 111195 } },
  { hw_id: '3', follow: '2', frame: 'ned', offset_x: 0, offset_y: -2 },
];

test('a 60 degree turn changes the projected landing mark for a body offset and its descendants', () => {
  const [leader, follower, relay] = landingEstimates(plan, members, 10500);
  expect(leader.difference).toBe(0);
  expect(follower.position.x).toBeCloseTo(5.196);
  expect(follower.position.y).toBeCloseTo(-3);
  expect(follower.difference).toBeCloseTo(6);
  expect(relay.position.x).toBeCloseTo(3.196);
  expect(relay.difference).toBeNull();
  render(<ReturnFootprint plan={plan} members={members} now={10500} />);
  expect(screen.getByText('At launch mark')).toBeVisible();
  expect(screen.getByText(/Projected landing/)).toBeVisible();
  expect(screen.getByText('6.0 m from launch')).toBeVisible();
  expect(screen.getByText(/20 s then land in place/)).toBeVisible();
});

test('missing headings only suppress projections that depend on them', () => {
  const stale = landingEstimates(plan, members, 17000);
  expect(stale[1].position).toBeNull();
  expect(stale[2].position).toBeNull();
  const fixed = members.map(m => ({ ...m, frame: 'ned' }));
  expect(landingEstimates(plan, fixed, 17000)[1].difference).toBeCloseTo(0);
  expect(landingEstimates(plan, fixed.slice(0, 1), 17000)[1].mark).toBeNull();
});
