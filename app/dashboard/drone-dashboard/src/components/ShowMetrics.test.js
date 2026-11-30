import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import ShowMetrics from './ShowMetrics';

test('shows planned values including zero and opens the closest pair with the keyboard', () => {
  const workspace = { package: { drone_count: 2, duration_ms: 72400, max_altitude: 8 },
    metrics: { metrics: { basic_metrics: { max_distance_from_launch_m: 12.5 },
      safety_metrics: { min_inter_drone_distance_m: 0, min_distance_details: { drone_1: 2, drone_2: 3, time_s: 17 } },
      performance_metrics: { max_velocity_ms: 4 } } } };
  render(<ShowMetrics workspace={workspace} />);
  expect(screen.getByRole('button', { name: 'Aircraft 2' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Show time 1:12' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Max distance 12.5 m' })).toBeVisible();
  const separation = screen.getByRole('button', { name: 'Min separation 0 m' });
  fireEvent.click(separation);
  expect(screen.getByText(/P2 and P3 at 17 s/)).toBeVisible();
  fireEvent.keyDown(separation, { key: 'Escape' });
  expect(separation).toHaveAttribute('aria-expanded', 'false');
});

test('shared paths show scope and unknown separation without inferring a fleet', () => {
  const path = { path_count: 1, elapsed_duration_sec: 12, max_height_above_start_m: 5,
    max_distance_from_start_m: 6.25, max_speed_m_s: 0.7 };
  const view = render(<ShowMetrics custom={path} />);
  expect(screen.getByRole('button', { name: 'Paths 1' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Min separation —' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Max speed 0.7 m/s' })).toBeVisible();
  view.rerender(<ShowMetrics custom={path} selectedCount={0} />);
  expect(screen.getByRole('button', { name: 'Selected aircraft 0' })).toBeVisible();
  view.rerender(<ShowMetrics custom={{}} selectedCount={null} />);
  expect(within(screen.getByRole('button', { name: 'Selected aircraft —' })).getByText('—')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Show time —' })).toBeVisible();
});
