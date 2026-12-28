import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SwarmCaptureDialog from './SwarmCaptureDialog';
import { previewSwarmCaptureResponse } from '../services/gcsApiService';

jest.mock('../services/gcsApiService', () => ({ previewSwarmCaptureResponse: jest.fn() }));
jest.mock('../hooks/useSwarmCaptureLiveView', () => () => ({ positions: [], freshCount: 0, loading: false }));
const assignments = [
  { hw_id: '1', follow: '0', frame: 'ned', offset_x: 0, offset_y: 0, offset_z: 0 },
  { hw_id: '2', follow: '1', frame: 'ned', offset_x: 5, offset_y: 2, offset_z: 2 },
  { hw_id: '3', follow: '0', frame: 'body', offset_x: 0, offset_y: 0, offset_z: 0 },
  { hw_id: '4', follow: '3', frame: 'body', offset_x: 5, offset_y: 2, offset_z: 2 },
];
const clusters = [{ clusterId: '1', hwIds: ['1', '2'], frame: 'ned' }, { clusterId: '3', hwIds: ['3', '4'], frame: 'body' }];
const request = { assignments, revision: 'reviewed', clusters: [clusters[0]], clusterId: '1' };
const configData = assignments.map(entry => ({ hw_id: entry.hw_id, callsign: `Aircraft ${entry.hw_id}` }));
const snapshot = (ids = ['1', '2']) => ({ capture_id: 'capture', captured_at_ms: Date.now(), revision: 'reviewed',
  flight_state: 'airborne', recommended_height_mode: 'current',
  saved: false, commands_sent: false, current_heights_available: true,
  observations: Object.fromEntries(ids.map((id, index) => [id, {
    north_m: index * 5, east_m: index * 2, planned_up_m: index * 2, current_up_m: index * .7, heading_deg: 90,
  }])), reference: { latitude: 35, longitude: 51, altitude_msl_m: 120 } });
beforeEach(() => { jest.clearAllMocks(); previewSwarmCaptureResponse.mockImplementation(async p => ({ data: snapshot(p.cluster_id === '3' ? ['3', '4'] : ['1', '2']) })); });
const open = (props = {}) => {
  const onUse = jest.fn(), onClose = jest.fn();
  render(<SwarmCaptureDialog request={request} configData={configData} onUse={onUse} onClose={onClose} {...props} />);
  return { onUse, onClose };
};
const ready = async () => waitFor(() => expect(screen.getByRole('button', { name: 'Use capture' })).toBeEnabled());

test('one cluster opens in 3D with Current airborne heights and collapsed adjustments', async () => {
  const { onUse } = open(); await ready();
  expect(screen.queryByRole('combobox', { name: 'Capture formation' })).not.toBeInTheDocument();
  expect(screen.getByRole('group', { name: 'Capture 3D view' })).toBeInTheDocument();
  expect(screen.getByRole('group', { name: 'Adjust formation' })).not.toHaveAttribute('open');
  expect(screen.getByRole('radio', { name: 'Current', exact: true })).toBeChecked();
  fireEvent.click(screen.getByText('Adjust formation'));
  expect(screen.getByRole('radio', { name: 'Geographic' })).toBeChecked();
  fireEvent.click(screen.getByRole('radio', { name: 'Current', exact: true }));
  fireEvent.click(screen.getByRole('button', { name: 'Use capture' }));
  expect(onUse.mock.calls[0][0].assignments[1].offset_z).toBe(.7);
  expect(onUse.mock.calls[0][0].assignments.slice(2)).toEqual(assignments.slice(2));
  expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1);
});

test('Current is unavailable without native airborne height evidence', async () => {
  previewSwarmCaptureResponse.mockResolvedValue({ data: { ...snapshot(), current_heights_available: false,
    flight_state: 'grounded', recommended_height_mode: 'level',
    current_heights_reason: 'All aircraft must be settled airborne.' } });
  open(); await ready();
  expect(screen.getByRole('radio', { name: 'Current', exact: true })).toBeDisabled();
  await waitFor(() => expect(screen.getByRole('radio', { name: 'Same height' })).toBeChecked());
  expect(screen.getByRole('radio', { name: 'Keep plan' })).toBeEnabled();
});

test('unverifiable refresh retains the drawing, explicitly invalidates Use and leaves the parent draft untouched', async () => {
  const { onUse } = open(); await ready();
  previewSwarmCaptureResponse.mockRejectedValueOnce(new Error('Aircraft link delayed. Refresh after it returns.'));
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
  await screen.findByText('Aircraft link delayed. Refresh after it returns.');
  expect(screen.getByRole('group', { name: 'Capture 3D view' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Use capture' })).toBeDisabled();
  expect(screen.getByText('Check signal')).toBeInTheDocument();
  expect(onUse).not.toHaveBeenCalled();
});

test('mixed or unavailable recommendation needs an explicit height choice, not a silent default', async () => {
  previewSwarmCaptureResponse.mockResolvedValue({ data: { ...snapshot(), flight_state: 'mixed', recommended_height_mode: null } });
  open();
  await screen.findByText('Choose height before continuing.');
  expect(screen.getByRole('button', { name: 'Use capture' })).toBeDisabled();
  fireEvent.click(screen.getByRole('radio', { name: 'Keep plan' }));
  await ready();
});

test('a deliberate height choice survives Refresh; automatic default can adapt before a deliberate choice', async () => {
  const result = open(); await ready();
  previewSwarmCaptureResponse.mockResolvedValue({ data: { ...snapshot(), flight_state: 'grounded',
    current_heights_available: false, recommended_height_mode: 'level' } });
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' })); await ready();
  await waitFor(() => expect(screen.getByRole('radio', { name: 'Same height' })).toBeChecked());
  fireEvent.click(screen.getByRole('radio', { name: 'Keep plan' }));
  previewSwarmCaptureResponse.mockResolvedValue({ data: snapshot() });
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' })); await ready();
  expect(screen.getByRole('radio', { name: 'Keep plan' })).toBeChecked();
  expect(result.onUse).not.toHaveBeenCalled();
});

test('All clusters asks for scope; changing it cannot accept an old in-flight response', async () => {
  let finishOld;
  previewSwarmCaptureResponse.mockImplementationOnce(() => new Promise(resolve => { finishOld = resolve; }));
  const { onUse } = open({ request: { ...request, clusters, clusterId: null } });
  expect(previewSwarmCaptureResponse).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('combobox', { name: 'Capture formation' }), { target: { value: '1' } });
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByRole('combobox', { name: 'Capture formation' }), { target: { value: '3' } });
  await ready();
  await act(async () => finishOld({ data: snapshot() }));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByRole('combobox', { name: 'Capture formation' })).toHaveValue('3');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Use capture' }));
  expect(onUse.mock.calls[0][0].hwIds).toEqual(['3', '4']);
  expect(onUse.mock.calls[0][0].assignments.slice(0, 2)).toEqual(assignments.slice(0, 2));
});


test('partial capture sends only To, preserves the fourth aircraft and exposes one quiet unchanged hint', async () => {
  const source = [assignments[0], assignments[1], { ...assignments[1], hw_id: '3' },
    { ...assignments[1], hw_id: '4', offset_x: -9, custom: { zero: 0, enabled: false } }];
  const scope = { clusterId: '1', hwIds: ['1', '2', '3'], targetHwIds: ['1', '2', '3'],
    clusterHwIds: ['1', '2', '3', '4'], unchangedHwIds: ['4'], frame: 'ned' };
  previewSwarmCaptureResponse.mockResolvedValue({ data: { ...snapshot(['1', '2', '3']),
    captured_hw_ids: ['1', '2', '3'], reference_hw_ids: [], unchanged_hw_ids: ['4'] } });
  const { onUse } = open({ request: { ...request, assignments: source, clusters: [scope] } }); await ready();
  expect(previewSwarmCaptureResponse.mock.calls[0][0].target_hw_ids).toEqual(['1', '2', '3']);
  const unchanged = screen.getByRole('button', { name: 'Aircraft 4 unchanged' });
  expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
  fireEvent.focus(unchanged);
  expect(screen.getByRole('tooltip')).toHaveTextContent('Aircraft 4 unchanged');
  fireEvent.blur(unchanged); fireEvent.click(unchanged);
  expect(screen.getByRole('tooltip')).toHaveTextContent('Aircraft 4 unchanged');
  fireEvent.click(screen.getByRole('button', { name: 'Use capture' }));
  expect(onUse.mock.calls[0][0].hwIds).toEqual(['1', '2', '3']);
  expect(onUse.mock.calls[0][0].assignments[3]).toEqual(source[3]);
});

test('references remain readonly and a mismatched scope cannot be used', async () => {
  const scope = { ...clusters[0], targetHwIds: ['2'], unchangedHwIds: ['1'] };
  previewSwarmCaptureResponse.mockResolvedValue({ data: { ...snapshot(),
    captured_hw_ids: ['1', '2'], reference_hw_ids: [], unchanged_hw_ids: [] } });
  const { onUse } = open({ request: { ...request, clusters: [scope] } });
  await screen.findByText('Capture scope changed. Refresh before using it.');
  expect(screen.getByRole('button', { name: 'Use capture' })).toBeDisabled();
  expect(onUse).not.toHaveBeenCalled();
});

test('bounded collection failure offers Refresh without mutating or inventing a capture', async () => {
  previewSwarmCaptureResponse.mockRejectedValue({ response: { data: { detail: {
    code: 'capture_timeout', message: 'Position samples did not advance before the collection deadline.' } } } });
  const { onUse } = open();
  await screen.findByText('Position samples did not advance before the collection deadline.');
  expect(screen.getByRole('button', { name: 'Use capture' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
  expect(onUse).not.toHaveBeenCalled();
});

test('a late sample preserves the verified capture and retries silently', async () => {
  const { onUse } = open(); await ready();
  previewSwarmCaptureResponse.mockRejectedValueOnce({ response: { status: 409,
    data: { detail: { code: 'capture_position_stale', hw_id: '2' } } } });
  fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
  await screen.findByText('Reconnecting · Aircraft 2');
  expect(screen.getByRole('button', { name: 'Use capture' })).toBeEnabled();
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(3));
  expect(onUse).not.toHaveBeenCalled();
});

const offset = axis => screen.getByRole('spinbutton', { name: `${axis}, metres` });
const click = name => fireEvent.click(screen.getByRole('button', { name }));
const expand = async () => {
  await ready();
  fireEvent.click(screen.getByText('Adjust formation'));
  await screen.findByRole('group', { name: 'Capture Top view' });
};

test('signed adjustments stay on the verified sample, update the drawing and undo as a single field edit', async () => {
  const { onUse } = open();
  await expand();
  const north = offset('North');
  const marker = screen.getByRole('button', { name: 'Aircraft 2, follower' });
  const start = marker.getAttribute('transform');
  fireEvent.focus(north);
  fireEvent.change(north, { target: { value: '' } });
  expect(screen.getByRole('button', { name: 'Use capture' })).toBeDisabled();
  for (const value of ['-2', '-2.75']) fireEvent.change(north, { target: { value } });
  fireEvent.blur(north);
  expect(marker.getAttribute('transform')).not.toBe(start);
  expect(screen.getByRole('button', { name: 'Refresh' })).toBeDisabled();
  click('Undo');
  expect(north).toHaveValue(5);
  expect(marker.getAttribute('transform')).toBe(start);
  fireEvent.change(offset('East'), { target: { value: '-3.5' } });
  fireEvent.change(offset('Above'), { target: { value: '-1.1' } });
  fireEvent.click(screen.getByRole('radio', { name: 'Same height' }));
  expect(offset('Above')).toHaveValue(0);
  expect(offset('East')).toHaveValue(-3.5);
  click('Undo');
  expect(offset('Above')).toHaveValue(-1.1);
  click('Reset all');
  expect(offset('East')).toHaveValue(2);
  expect(screen.getByRole('button', { name: 'Refresh' })).toBeEnabled();
  click('Undo');
  click('Use capture');
  expect(onUse.mock.calls[0][0].assignments[1]).toMatchObject({ follow: '1', offset_x: 5, offset_y: -3.5, offset_z: -1.1 });
  expect(onUse.mock.calls[0][1].observations['2'].east_m).toBe(2);
  expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1);
});

test('manual spacing survives changing frame and reversing a link, with individual Reset and Undo', async () => {
  const { onUse } = open();
  await expand();
  fireEvent.change(offset('North'), { target: { value: '-7' } });
  fireEvent.click(screen.getByRole('radio', { name: 'Leader-relative' }));
  expect(offset('Forward')).toHaveValue(2);
  expect(offset('Right')).toHaveValue(7);
  expect(screen.getByText(/After yaw, Return/)).toBeVisible();
  fireEvent.change(screen.getByRole('combobox', { name: /Leader/ }), { target: { value: '2' } });
  expect(offset('Right')).toHaveValue(-7);
  click('Reset');
  expect(offset('Right')).toHaveValue(5);
  click('Undo');
  expect(offset('Right')).toHaveValue(-7);
  click('Undo');
  expect(offset('Right')).toHaveValue(7);
  click('Undo');
  expect(offset('North')).toHaveValue(-7);
  click('Use capture');
  expect(onUse.mock.calls[0][0].assignments[1]).toMatchObject({ follow: '1', frame: 'ned', offset_x: -7 });
});

test('a relay moves with its children and a read-only reference cannot be edited or reparented', async () => {
  const source = [assignments[0], assignments[1], { ...assignments[1], hw_id: '3', follow: '2' },
    { ...assignments[1], hw_id: '4', offset_x: 77 }];
  const scope = { ...clusters[0], hwIds: ['1', '2', '3'], targetHwIds: ['2', '3'], unchangedHwIds: ['1', '4'] };
  previewSwarmCaptureResponse.mockResolvedValue({ data: { ...snapshot(scope.hwIds),
    captured_hw_ids: ['2', '3'], reference_hw_ids: ['1'], unchanged_hw_ids: ['1', '4'] } });
  const { onUse } = open({ request: { ...request, assignments: source, clusters: [scope] } });
  await expand();
  const followers = screen.getByRole('combobox', { name: 'Follower' });
  expect(within(followers).getAllByRole('option')).toHaveLength(2);
  expect(screen.getByRole('option', { name: 'Aircraft 2' })).toBeDisabled();
  const child = screen.getByRole('button', { name: 'Aircraft 3, follower' });
  const before = child.getAttribute('transform');
  fireEvent.change(offset('North'), { target: { value: '-4' } });
  expect(child.getAttribute('transform')).not.toBe(before);
  fireEvent.change(followers, { target: { value: '3' } });
  expect(offset('North')).toHaveValue(5);
  fireEvent.change(offset('East'), { target: { value: '-6' } });
  click('Reset');
  click('Use capture');
  const result = onUse.mock.calls[0][0];
  expect(result.hwIds).toEqual(['2', '3']);
  expect(result.assignments[0]).toEqual(source[0]);
  expect(result.assignments[1]).toMatchObject({ follow: '1', offset_x: -4 });
  expect(result.assignments[2]).toMatchObject({ follow: '2', offset_x: 5, offset_y: 2 });
  expect(result.assignments[3]).toEqual(source[3]);
});

test('only an explicit flat-view drag moves the selected follower, and Escape cancels a whole gesture', async () => {
  const previous = window.PointerEvent;
  window.PointerEvent = MouseEvent;
  try {
    const { onClose } = open();
    await expand();
    const scene = screen.getByRole('group', { name: 'Capture Top view' });
    const follower = screen.getByRole('button', { name: 'Aircraft 2, follower' });
    const drag = target => {
      fireEvent.pointerDown(target, { button: 0, clientX: 120, clientY: 130 });
      fireEvent.pointerMove(scene, { clientX: 150, clientY: 130 });
      fireEvent.pointerMove(scene, { clientX: 180, clientY: 130 });
    };
    drag(scene);
    fireEvent.pointerUp(scene);
    expect(offset('East')).toHaveValue(2);
    drag(follower);
    expect(Number(offset('East').value)).toBeGreaterThan(2);
    fireEvent.keyDown(scene, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    expect(offset('East')).toHaveValue(2);
    drag(follower);
    fireEvent.pointerUp(scene);
    expect(Number(offset('East').value)).toBeGreaterThan(2);
    click('Undo');
    expect(offset('East')).toHaveValue(2);
  } finally { window.PointerEvent = previous; }
});

test('a verified sample stays frozen and starting an edit cancels a queued retry', async () => {
  const { onUse } = open();
  await expand();
  jest.useFakeTimers();
  try {
    previewSwarmCaptureResponse.mockRejectedValueOnce({ response: { status: 503 } });
    await act(async () => click('Refresh'));
    expect(screen.getByText('Reconnecting…')).toBeVisible();
    fireEvent.change(offset('East'), { target: { value: '-3' } });
    act(() => jest.advanceTimersByTime(6000));
    expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(2);
    expect(offset('East')).toHaveValue(-3);
    click('Use capture');
    expect(onUse.mock.calls[0][0].assignments[1].offset_y).toBe(-3);
  } finally { jest.useRealTimers(); }
});
