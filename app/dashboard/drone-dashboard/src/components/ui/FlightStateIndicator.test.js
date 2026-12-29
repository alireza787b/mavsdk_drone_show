import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import FlightStateIndicator, { hasFlightIcon } from './FlightStateIndicator';

test('hover follows phase changes without activating the aircraft', () => {
  const inspect = jest.fn();
  const row = phase => <button onClick={inspect}><FlightStateIndicator phase={phase} /></button>;
  const { rerender } = render(row('Joining'));
  const icon = screen.getByRole('img', { name: 'Joining' });
  fireEvent.pointerEnter(icon);
  expect(screen.getByRole('tooltip')).toHaveTextContent('Joining');
  rerender(row('Following'));
  expect(screen.getByRole('tooltip')).toHaveTextContent('Following');
  fireEvent.pointerLeave(icon);
  expect(screen.queryByRole('tooltip')).toBeNull();
  expect(inspect).not.toHaveBeenCalled();
});

test('the aircraft button remains the only keyboard stop and Escape dismisses its hint', () => {
  render(<button><FlightStateIndicator phase="Airborne" /></button>);
  const row = screen.getByRole('button');
  expect(screen.getByRole('img')).not.toHaveAttribute('tabindex');
  act(() => row.focus());
  expect(screen.getByRole('tooltip')).toHaveTextContent('Airborne');
  fireEvent.keyDown(row, { key: 'Escape' });
  expect(screen.queryByRole('tooltip')).toBeNull();
});

test('keep exceptions and unrecognised states in words', () => {
  for (const phase of ['Rejoin required', 'Telemetry delayed', 'Pilot control', 'Unconfirmed', 'Failed', 'Unknown']) {
    expect(hasFlightIcon(phase)).toBe(false);
  }
});
