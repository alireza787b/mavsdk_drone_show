import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import ProjectOrigin from './ProjectOrigin';
import { computeOriginResponse, fetchGcsResource } from '../../services/gcsApiService';
jest.mock('../../services/gcsApiService', () => ({
  computeOriginResponse: jest.fn(), fetchGcsResource: jest.fn(), GCS_ROUTE_KEYS: { originShowSlots: 'originShowSlots' },
}));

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

const fleet = [{ hw_id: 2, pos_id: 3, callsign: 'North' }, { hw_id: 3, pos_id: 7 }];
const candidate = {
  status: 'success', origin: { lat: 46.31, lon: 5.2, alt: 92, source: 'drone_global_position_msl' },
  reference: { hw_id: '2', pos_id: 3, position_timestamp_ms: 90000, position_age_ms: 200 },
  intended_offset: { north_m: -2, east_m: 4 }, reference_max_age_ms: 15000,
};
function showEditor(props = {}) {
  const options = { fleet, mode: 'sitl', revision: 'v1', origin: captured, onSave: jest.fn(), onCancel: jest.fn(), ...props };
  render(<ProjectOrigin {...options} />);
  expect(fetchGcsResource).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Station show' }));
  return options;
}
async function chooseNorth() {
  await screen.findByRole('option', { name: 'H2 · North · P3' });
  write('Reference aircraft', '2');
}

beforeEach(() => {
  jest.resetAllMocks();
  fetchGcsResource.mockResolvedValue({ data: { mode: 'sitl', position_ids: [3] } });
  computeOriginResponse.mockResolvedValue({ data: candidate });
});

test('station show uses a matching slot, checks again and saves the exact reviewed fix and typed fields', async () => {
  const { onSave } = showEditor();
  await chooseNorth();
  expect(await screen.findByDisplayValue('46.31')).toHaveAttribute('readonly');
  expect(screen.queryByRole('option', { name: /H3/ })).not.toBeInTheDocument();
  write('Survey Batch', 'East');
  computeOriginResponse.mockResolvedValueOnce({ data: {
    ...candidate, origin: { ...candidate.origin, alt: 92.01 },
    reference: { ...candidate.reference, position_timestamp_ms: 90100 },
  } });
  fireEvent.click(screen.getByRole('button', { name: 'Save origin' }));
  await waitFor(() => expect(onSave).toHaveBeenCalledWith({
    version: 2, lat: 46.31, lon: 5.2, alt: 92, alt_source: 'drone_global_position_msl',
    reference_hw_id: 2, reference_pos_id: 3, reference_position_timestamp_ms: 90000,
    extensions: { ...captured.extensions, survey_batch: 'East' },
  }));
  expect(computeOriginResponse).toHaveBeenCalledTimes(2);
  expect(computeOriginResponse).toHaveBeenLastCalledWith({ hw_id: '2', station_show_mode: 'sitl' });
});

test.each([
  [{ mode: 'sitl', position_ids: [] }, /No station show with launch positions/],
  [{ mode: 'sitl', position_ids: [6] }, /No project aircraft has a slot/],
  [{ mode: 'real', position_ids: [3] }, /different operating mode/],
])('shows why the station has no eligible reference', async (data, reason) => {
  fetchGcsResource.mockResolvedValueOnce({ data });
  showEditor();
  expect(await screen.findByText(reason)).toBeVisible();
  expect(screen.getByLabelText('Reference aircraft')).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Save origin' })).toBeDisabled();
  expect(computeOriginResponse).not.toHaveBeenCalled();
});

test('a different station assignment or unavailable telemetry cannot replace the saved origin', async () => {
  computeOriginResponse.mockResolvedValueOnce({ data: { ...candidate, reference: { ...candidate.reference, pos_id: 7 } } });
  const { onSave } = showEditor();
  await chooseNorth();
  expect(await screen.findByText(/assigned to P7 on the station and P3 here/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Save origin' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Refresh reference' }));
  await screen.findByDisplayValue('46.31');
  computeOriginResponse.mockRejectedValueOnce({ response: { data: { detail: { message: 'Global position is stale.' } } } });
  fireEvent.click(screen.getByRole('button', { name: 'Save origin' }));
  expect(await screen.findByText('Global position is stale.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Save origin' })).toBeDisabled();
  expect(onSave).not.toHaveBeenCalled();
});

test.each([
  { intended_offset: { north_m: 1, east_m: 4 } },
  { reference: { ...candidate.reference, position_timestamp_ms: 160000 } },
])('refreshes an expired fix or changed launch row and requires another review', async replacement => {
  const { onSave } = showEditor();
  await chooseNorth();
  await screen.findByDisplayValue('46.31');
  computeOriginResponse.mockResolvedValue({ data: { ...candidate, ...replacement, origin: { ...candidate.origin, lat: 49 } } });
  const save = screen.getByRole('button', { name: 'Save origin' });
  fireEvent.click(save);
  expect(await screen.findByText('Reference changed. Review the new coordinates.')).toBeVisible();
  expect(screen.getByLabelText('Latitude (°)')).toHaveValue('49');
  expect(onSave).not.toHaveBeenCalled();
  fireEvent.click(save);
  await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ lat: 49 })));
});

test('returning to coordinates ignores a pending station result and keeps the manual draft', async () => {
  let finish;
  computeOriginResponse.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const { onSave } = showEditor();
  await chooseNorth();
  await waitFor(() => expect(finish).toBeDefined());
  fireEvent.click(screen.getByRole('button', { name: 'Coordinates' }));
  write('Latitude (°)', '40');
  await act(async () => finish({ data: candidate }));
  expect(screen.getByLabelText('Latitude (°)')).toHaveValue('40');
  fireEvent.click(screen.getByRole('button', { name: 'Save origin' }));
  expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ lat: 40, alt_source: 'manual' }));
});
