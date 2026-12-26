import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SwarmReturnControl from './SwarmReturnControl';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';

jest.mock('../utilities/commandLifecycleFeedback', () => ({ submitCommandWithLifecycleFeedback: jest.fn(), trackCommandReceipt: jest.fn() }));

jest.mock('../services/gcsApiService', () => ({
  fetchGcsResource: jest.fn(), postGcsResource: jest.fn(), COMMAND_SUBMIT_TIMEOUT_MS: 12000,
}));

const route = '/api/v1/swarm/runtime/swarm-return';
const ids = ['1', '2', '3'];
const props = {
  targetIds: ids, clusterId: '1', revision: 'r1', recoveryRevision: 0,
  storageKey: 'return-test-scope', disabled: false, onReviewChange: jest.fn(),
  members: [
    { hw_id: '1', callsign: 'Leader', offset_x: 0, offset_y: 0 },
    { hw_id: '2', offset_x: -8, offset_y: -6 },
    { hw_id: '3', offset_x: -8, offset_y: 6 },
  ],
};
const plan = {
  target_drone_ids: ids, cluster_id: '1', revision: 'r1', leader_hw_id: '1',
  plan_id: 'p1', destination: 'original_launch_spots',
  pads: ids.map((hw_id, i) => ({
    hw_id, latitude: 47 - i * 0.0001, longitude: 8 + [0, -0.0001, 0.0001][i],
    altitude_msl_m: 400, flight_id: `flight-${hw_id}`,
  })),
};
const operation = {
  ...plan, return_id: 'return-1', state: 'returning', commands: [], landed_hw_ids: [],
  aircraft_states: { '1': 'returning', '2': 'following', '3': 'following' },
};

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  submitCommandWithLifecycleFeedback.mockResolvedValue({ command_id: 'native-1', accepted_for_tracking: true });
  fetchGcsResource.mockResolvedValue({ data: null });
  postGcsResource.mockImplementation((path, payload) => Promise.resolve({ data: path.endsWith('/preview')
    ? plan : { ...operation, idempotency_key: payload.idempotency_key } }));
});

async function review() {
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Swarm Return' }));
  const start = dialog.getByRole('button', { name: 'Start Swarm Return' });
  await waitFor(() => expect(start).toBeEnabled());
  return { dialog, start };
}

test('review freezes exact identities and original launch pads before sending', async () => {
  render(<SwarmReturnControl {...props} />);
  const { dialog, start } = await review();
  expect(dialog.getByText('3 aircraft')).toBeVisible();
  expect(dialog.getByText('Drone 1 · Leader, Drone 2, Drone 3')).toBeVisible();
  expect(dialog.getByText('Original launch spots')).toBeVisible();
  fireEvent.click(dialog.getByText('Fallback: PX4 Return'));
  expect(dialog.getByText(/PX4 can choose home, a rally point or a mission landing/)).toBeVisible();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
  expect(postGcsResource).toHaveBeenCalledWith(`${route}/preview`, { target_drone_ids: ids }, expect.anything());
  fireEvent.click(start);
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(route,
    { target_drone_ids: ids, plan_id: 'p1', idempotency_key: expect.any(String) }, expect.anything()));
  const phases = screen.getByRole('list', { name: 'Return phases' });
  expect(within(phases).getByRole('listitem', { current: 'step' })).toHaveTextContent('Returning');
  expect(within(phases).getByText('0/3')).toBeVisible();
});

test.each([
  { targetIds: ['2', '3'] },
  { revision: 'r2' },
  { recoveryRevision: 1 },
])('changed review context %p cannot dispatch the old plan', async change => {
  const { rerender } = render(<SwarmReturnControl {...props} />);
  const { start } = await review();
  rerender(<SwarmReturnControl {...props} {...change} />);
  expect(start).toBeDisabled();
  fireEvent.click(start);
  expect(screen.getByRole('alert')).toHaveTextContent('Selection or formation changed');
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test('a preview cannot widen To or replace verified launch pads', async () => {
  render(<SwarmReturnControl {...props} targetIds={['2', '3']} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Formation or landing spots changed');
  expect(screen.getByRole('button', { name: /^Return [0-9]+$/ })).toBeDisabled();
  expect(postGcsResource).toHaveBeenCalledWith(`${route}/preview`, { target_drone_ids: ['2', '3'] }, expect.anything());
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test.each([
  [409, 'H3 original launch spot unavailable.', 'H3 original launch spot unavailable.'],
  [422, [], 'Formation return unavailable for this selection.'],
])('an unavailable maneuver (%i) shows the reason in review', async (status, detail, reason) => {
  postGcsResource.mockRejectedValueOnce({ response: { status, data: { detail } } });
  render(<SwarmReturnControl {...props} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(reason);
  expect(screen.getByRole('button', { name: /^Return [0-9]+$/ })).toBeDisabled();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test('preview can finish the server observation grace before the browser times out', async () => {
  jest.useFakeTimers();
  try {
    postGcsResource.mockImplementationOnce((path, payload, { timeout }) => new Promise((resolve, reject) => {
      const deadline = setTimeout(() => reject(new Error('preview request timed out')), timeout);
      setTimeout(() => { clearTimeout(deadline); resolve({ data: plan }); }, 5500);
    }));
    render(<SwarmReturnControl {...props} />);
    fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
    await act(async () => { jest.advanceTimersByTime(5100); });
    expect(screen.getByRole('status')).toHaveTextContent('Checking original launch spots');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(400); });
    expect(screen.getByRole('button', { name: 'Start Swarm Return' })).toBeEnabled();
    expect(postGcsResource).toHaveBeenCalledTimes(1);
  } finally { jest.useRealTimers(); }
});

test('a lost submit response is looked up after reload and never replayed', async () => {
  let rejectSubmission;
  postGcsResource.mockResolvedValueOnce({ data: plan }).mockReturnValueOnce(
    new Promise((_, reject) => { rejectSubmission = reject; }),
  );
  const { unmount } = render(<SwarmReturnControl {...props} />);
  const { start } = await review();
  fireEvent.click(start);
  fireEvent.click(start);
  const request = postGcsResource.mock.calls[1][1];
  await act(async () => { rejectSubmission(new Error('network error')); });
  expect(screen.getByRole('status')).toHaveTextContent('Swarm Return unconfirmed');
  unmount();

  fetchGcsResource.mockRejectedValueOnce({ response: { status: 404 } })
    .mockResolvedValueOnce({ data: { ...operation, idempotency_key: 'different-request' } })
    .mockResolvedValueOnce({ data: { ...operation, idempotency_key: request.idempotency_key } });
  render(<SwarmReturnControl {...props} targetIds={['2', '3']} primary={false} />);
  const check = screen.getByRole('button', { name: 'Check return receipt' });
  expect(check).toHaveClass('operator-button--primary');
  await waitFor(() => expect(fetchGcsResource).toHaveBeenCalledWith(route,
    expect.objectContaining({ params: { idempotency_key: request.idempotency_key } })));
  fireEvent.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  expect(screen.queryByRole('list', { name: 'Return phases' })).not.toBeInTheDocument();
  fireEvent.click(check);
  expect(await screen.findByRole('list', { name: 'Return phases' })).toBeVisible();
  expect(screen.getByRole('status')).toHaveTextContent('H1, H2, H3');
  expect(JSON.parse(sessionStorage.getItem(props.storageKey)).return_id).toBe('return-1');
  expect(postGcsResource).toHaveBeenCalledTimes(2);
});

test('progress follows the observed journey and only counts measured landings', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValueOnce({ data: operation })
      .mockResolvedValueOnce({ data: { ...operation, leg_index: 1, leg_count: 17 } })
      .mockResolvedValueOnce({ data: { ...operation, leg_index: 2, leg_count: 17 } })
      .mockResolvedValueOnce({ data: { ...operation, state: 'approaching' } })
      .mockResolvedValueOnce({ data: { ...operation, state: 'landing', landed_hw_ids: ['1'] } })
      .mockResolvedValueOnce({ data: { ...operation, state: 'completed', landed_hw_ids: ids } });
    render(<SwarmReturnControl {...props} />);
    const phases = within(await screen.findByRole('list', { name: 'Return phases' }));
    expect(phases.getByRole('listitem', { current: 'step' })).toHaveTextContent('Returning');
    expect(phases.queryByText(/^Leg /)).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByText('Leg 1/17')).toBeVisible();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByText('Leg 2/17')).toBeVisible();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByRole('listitem', { current: 'step' })).toHaveTextContent('Approaching');
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByRole('listitem', { current: 'step' })).toHaveTextContent('Landing');
    expect(phases.getByText('1/3')).toBeVisible();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByRole('listitem', { current: 'step' })).toHaveTextContent('Landed 3/3');
    expect(fetchGcsResource).toHaveBeenCalledWith(`${route}/return-1`, expect.anything());
  } finally { jest.useRealTimers(); }
});

test.each([
  ['completed', 'Landing unconfirmed'],
  ['stopped', 'Return stopped'],
  ['interrupted', 'Return interrupted'],
])('terminal %s keeps named exceptions and missing landing evidence visible', async (state, label) => {
  sessionStorage.setItem(props.storageKey, JSON.stringify({
    idempotency_key: 'saved', plan_id: 'p1', target_drone_ids: ids, return_id: 'return-1',
  }));
  fetchGcsResource.mockResolvedValue({ data: {
    ...operation, state, idempotency_key: 'saved', landed_hw_ids: ['1'],
    aircraft_states: { '2': 'takeover', '3': 'landed' }, message: 'H2 changed control.',
  } });
  render(<SwarmReturnControl {...props} />);
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent(`${label} · Check H2`));
  expect(screen.getByText('1/3')).toBeVisible();
  fireEvent.click(screen.getByText('Aircraft details'));
  const evidence = within(screen.getByRole('list', { name: 'Aircraft return evidence' }));
  expect(evidence.getByText(/Control changed/)).toHaveTextContent('H2 · Control changed');
  expect(evidence.getByText(/Unconfirmed/)).toHaveTextContent('H3 · Unconfirmed');
});

test('fallback reports native return confirmation and keeps those landings separate from original pads', async () => {
  jest.useFakeTimers();
  try {
    const fallback = { ...operation, state: 'fallback', fallback_results: { '1': 'requested', '2': 'requested', '3': 'skipped' },
      aircraft_states: { '1': 'rtl_requested', '2': 'rtl_requested', '3': 'takeover' } };
    const stopped = { ...fallback, state: 'stopped',
      fallback_results: { '1': 'confirmed', '2': 'unconfirmed', '3': 'skipped' } };
    fetchGcsResource.mockResolvedValueOnce({ data: fallback })
      .mockResolvedValueOnce({ data: stopped })
      .mockResolvedValueOnce({ data: { ...stopped, landed_hw_ids: ['1'],
        fallback_results: { ...stopped.fallback_results, '1': 'landed' } } });
    render(<SwarmReturnControl {...props} />);
    expect(await screen.findByRole('status')).toHaveTextContent('PX4 Return · 0/3 confirmed');
    expect(screen.getByRole('button', { name: 'Swarm Return' })).toBeEnabled();
    fireEvent.click(screen.getByText('Aircraft details'));
    const detail = within(screen.getByRole('list', { name: 'Aircraft return evidence' }));
    expect(detail.getAllByText(/PX4 Return requested/)).toHaveLength(2);
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByRole('status')).toHaveTextContent('PX4 Return · 1/3 confirmed · Check H2, H3');
    expect(detail.getByText(/In PX4 Return/)).toHaveTextContent('H1');
    expect(detail.getByText(/PX4 Return unconfirmed/)).toHaveTextContent('H2');
    expect(detail.getByText(/Control changed.*Fallback skipped/)).toHaveTextContent('H3');
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(detail.getByText(/Landed after PX4 Return/)).toHaveTextContent('H1');
    const phases = within(screen.getByRole('list', { name: 'Return phases' }));
    expect(phases.getByText('0/3')).toBeVisible();
    expect(phases.queryByRole('listitem', { current: 'step' })).not.toBeInTheDocument();
    expect(postGcsResource).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test('cancel remaining addresses the operation rather than current To', async () => {
  fetchGcsResource.mockResolvedValue({ data: operation });
  postGcsResource.mockResolvedValueOnce({ data: { ...operation, state: 'cancelled' } });
  render(<SwarmReturnControl {...props} targetIds={['2']} />);
  await screen.findByRole('list', { name: 'Return phases' });
  fireEvent.click(screen.getByText('Aircraft details'));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel remaining' }));
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(`${route}/return-1/cancel`, {}, expect.anything()));
  expect(await screen.findByRole('status')).toHaveTextContent('Return cancelled');
});


test('a known receipt stays actionable while its current job is unavailable', async () => {
  sessionStorage.setItem(props.storageKey, JSON.stringify({
    idempotency_key: 'known-request', plan_id: 'p1', return_id: 'known-return', target_drone_ids: ids,
    cluster_id: '1', revision: 'r1',
  }));
  fetchGcsResource.mockRejectedValue(new Error('offline'));
  render(<SwarmReturnControl {...props} primary={false} />);
  const check = screen.getByRole('button', { name: 'Check return receipt' });
  expect(check).toBeEnabled();
  expect(check).toHaveClass('operator-button--primary');
  fireEvent.click(check);
  await waitFor(() => expect(check).toBeEnabled());
  expect(fetchGcsResource).toHaveBeenCalledWith(route + '/known-return', expect.anything());
  expect(postGcsResource).not.toHaveBeenCalled();
  expect(screen.getByRole('status')).toHaveTextContent('Swarm Return unconfirmed');
});

test.each([[['1']], [['1', '2']], [['1', '2', '3', '4', '5']]])('native recovery retains exact recipients %j and requires confirmation', async (selected) => {
  postGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'H3 position stale.' } } });
  render(<SwarmReturnControl {...props} targetIds={selected} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  const option = await screen.findByRole('checkbox', { name: 'Return without formation' });
  const confirm = await screen.findByRole('button', { name: `Return ${selected.length}` });
  expect(confirm).toBeDisabled();
  fireEvent.click(option);
  expect(confirm).toBeEnabled();
  expect(screen.getByText(/PX4 may choose home or rally; formation spacing is not maintained/)).toBeVisible();
  fireEvent.click(confirm); fireEvent.click(confirm);
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({ mission_type: 104, target_drone_ids: selected });
  expect(postGcsResource.mock.calls.filter(([path]) => path === route)).toHaveLength(0);
});

test('native choice with a valid plan bypasses formation actuation', async () => {
  render(<SwarmReturnControl {...props} />); await review();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Return without formation' }));
  fireEvent.click(screen.getByRole('button', { name: 'Return 3' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test('changed To invalidates native review rather than silently retargeting', async () => {
  const { rerender } = render(<SwarmReturnControl {...props} targetIds={['1']} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Return without formation' }));
  rerender(<SwarmReturnControl {...props} targetIds={['2']} />);
  expect(screen.getByRole('button', { name: 'Return 1' })).toBeDisabled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test.each([Object.assign(new Error('timeout'), { code: 'ECONNABORTED' }), new Error('Unconfirmed receipt')])('uncertain native receipt survives remount and only checks the original command: %s', async error => {
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce(error);
  const { unmount } = render(<SwarmReturnControl {...props} targetIds={['1']} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Return without formation' }));
  fireEvent.click(screen.getByRole('button', { name: 'Return 1' }));
  await screen.findByText('PX4 Return unconfirmed. Check receipt.');
  const pending = JSON.parse(sessionStorage.getItem('return-test-scope:native-rtl'));
  expect(pending.target_drone_ids).toEqual(['1']);
  unmount(); render(<SwarmReturnControl {...props} targetIds={['2', '3']} />);
  fetchGcsResource.mockImplementation(path => Promise.resolve({ data: path === '/api/v1/commands/lookup'
    ? { accepted_for_tracking: true, command_id: 'native-recovered' } : null }));
  fireEvent.click(screen.getByRole('button', { name: 'Check return receipt' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledWith(pending,
    { accepted_for_tracking: true, command_id: 'native-recovered' }, expect.anything()));
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});


test('omitted follower advisory stays behind a compact accessible hint and never expands Return', async () => {
  postGcsResource.mockResolvedValueOnce({ data: { ...plan, omitted_follower_ids: ['4'] } });
  render(<SwarmReturnControl {...props} />); const { start } = await review();
  expect(start).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Unselected followers' }));
  expect(screen.getByRole('tooltip')).toHaveTextContent('Not commanded: H4. These aircraft may still be following.');
  fireEvent.click(start);
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(route,
    expect.objectContaining({ target_drone_ids: ids }), expect.anything()));
});
