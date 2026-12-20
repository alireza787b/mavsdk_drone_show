import { validateAircraftEdits } from './projectAircraftFields';

const aircraft = { hw_id: 4, pos_id: 4, ip: '192.0.2.4', mavlink_port: 14554 };
const editPin = (row, value) => validateAircraftEdits([row], new Map([
  ['4', new Map([['mav_sys_id', value]])],
]));

test('an optional PX4 source binding saves as a number and can return to Auto', () => {
  const pinned = editPin(aircraft, '4');
  expect(pinned.errors.size).toBe(0);
  expect(pinned.fleet[0].mav_sys_id).toBe(4);
  const automatic = editPin(pinned.fleet[0], '');
  expect(automatic.errors.size).toBe(0);
  expect(automatic.fleet[0]).not.toHaveProperty('mav_sys_id');
  expect(automatic.fleet[0].hw_id).toBe(4);
});

test.each(['0', '256', '-1', '4.5', 'not-an-id'])(
  'an invalid explicit PX4 source binding %s cannot silently select discovery', value => {
    const result = editPin({ ...aircraft, mav_sys_id: 4 }, value);
    expect(result.errors.get('4').has('mav_sys_id')).toBe(true);
    expect(result.fleet[0].mav_sys_id).toBe(4);
  },
);
