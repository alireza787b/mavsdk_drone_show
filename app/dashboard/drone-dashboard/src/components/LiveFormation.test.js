import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import LiveFormation from './LiveFormation';

test('a late poll cannot keep stale fixes live or invent a heading', () => {
  const fix = { available: true, global_position_valid: true, position_lat: 47, position_long: 8, yaw: 80 };
  const props = { inspected: null, targets: ['1'], sampleAt: 20000, statuses: {}, onInspect: jest.fn(), members: [
    { ...fix, hw_id: '1', follow: '0', global_position_age_ms: 4100, attitude_timestamp_ms: 10000 },
    { ...fix, hw_id: '2', follow: '1', global_position_age_ms: null },
  ] };
  const view = render(<LiveFormation {...props} observedAt={20000} />);
  expect(screen.getAllByRole('button')).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: /Inspect D1, recipient, heading unknown/ }));
  expect(props.onInspect).toHaveBeenCalledWith('1');
  view.rerender(<LiveFormation {...props} observedAt={21000} />);
  expect(screen.getByText('Live · 0/2')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /Last seen 5 s ago/ })).toBeVisible();
  expect(screen.queryByRole('button', { name: /80 degrees/ })).toBeNull();
});
