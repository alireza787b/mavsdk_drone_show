import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import ProjectOrigin from './ProjectOrigin';

const captured = {
  version: 2, lat: 45, lon: 4, alt: 120, alt_source: 'drone_global_position_msl',
  reference_hw_id: 2, reference_pos_id: 3, reference_position_timestamp_ms: 8000,
  timestamp: '2026-11-12T01:02:03+00:00', extensions: { survey_batch: 'N', hold_flag: false },
};
const write = (name, value) => fireEvent.change(screen.getByLabelText(name), { target: { value } });

test('metadata edits preserve the source, exact position, reference and other typed fields', () => {
  const onSave = jest.fn();
  render(<ProjectOrigin origin={captured} onSave={onSave} onCancel={()=>{}} />);
  write('Survey Batch', 'West');
  fireEvent.click(screen.getByRole('button', { name: 'Save origin' }));
  expect(onSave).toHaveBeenCalledWith({ ...captured, extensions: { ...captured.extensions, survey_batch: 'West' } });
});

test('edited coordinates explicitly become manual and retain all unrelated metadata', () => {
  const onSave = jest.fn();
  render(<ProjectOrigin origin={captured} onSave={onSave} onCancel={()=>{}} />);
  const save = screen.getByRole('button', { name: 'Save origin' });
  expect(save).toBeDisabled();
  write('Latitude (°)', '92');
  expect(save).toBeDisabled();
  expect(screen.getByText('Enter a value from −90 to 90.')).toBeVisible();
  write('Latitude (°)', '44');
  expect(screen.getByText('Saving these coordinates sets a manual origin.')).toBeVisible();
  fireEvent.click(save);
  expect(onSave).toHaveBeenCalledWith({ version: 2, lat: 44, lon: 4, alt: 120, alt_source: 'manual', extensions: captured.extensions });
});

test('a new origin requires three explicit numbers and accepts the equator, prime meridian and sea level', () => {
  const onSave = jest.fn();
  render(<ProjectOrigin origin={null} onSave={onSave} onCancel={()=>{}} />);
  const save = screen.getByRole('button', { name: 'Save origin' });
  expect(save).toBeDisabled();
  write('Latitude (°)', '0');
  write('Longitude (°)', '0');
  expect(save).toBeDisabled();
  write('Altitude (m MSL)', '0');
  fireEvent.click(save);
  expect(onSave).toHaveBeenCalledWith({ version: 2, lat: 0, lon: 0, alt: 0, alt_source: 'manual' });
});

test('stale review keeps only the operator field edits and shows the current same-field value', () => {
  const onSave = jest.fn(), onReview = jest.fn(), onCancel = jest.fn();
  const props = { origin: captured, onSave, onReview, onCancel };
  const view = render(<ProjectOrigin {...props} />);
  write('Survey Batch', 'West');
  view.rerender(<ProjectOrigin {...props} requiresReview />);
  fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
  expect(onReview).toHaveBeenCalledTimes(1);
  expect(onSave).not.toHaveBeenCalled();
  const concurrent = { ...captured, lat: 50, extensions: { survey_batch: 'South', equipment: 12 } };
  view.rerender(<ProjectOrigin {...props} origin={concurrent} reviewed />);
  expect(screen.getByText('Saved value: South')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Save origin' }));
  expect(onSave).toHaveBeenCalledWith({ ...concurrent, extensions: { survey_batch: 'West', equipment: 12 } });
});
