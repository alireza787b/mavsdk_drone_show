import { FlightTimingContext } from '../contexts/FlightTimingContext';
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SwarmReturnControl from './SwarmReturnControl';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';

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
  plan_id: 'p1', destination: 'formation_at_leader_launch',
  leader_destination: { latitude: 47, longitude: 8, source: 'launch_reference' },
  advisories: [],
};
const operation = {
  ...plan, return_id: 'return-1', state: 'returning', commands: [], landed_hw_ids: [],
  aircraft_states: { '1': 'returning', '2': 'following', '3': 'following' },
};

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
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

test('review freezes exact identities and leader home before formation landing', async () => {
  render(<SwarmReturnControl {...props} />);
  const { dialog, start } = await review();
  expect(dialog.getAllByText('3 aircraft')[0]).toBeVisible();
  expect(dialog.getByRole('img', { name: 'Estimated landing positions' })).toBeVisible();
  expect(dialog.getByText('Leader home → Land in place')).toBeVisible();
  expect(dialog.getByText('H2')).toBeVisible();
  expect(dialog.queryByText('Original launch spots')).not.toBeInTheDocument();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
  expect(postGcsResource).toHaveBeenCalledWith(`${route}/preview`, { target_drone_ids: ids }, expect.anything());
  fireEvent.click(start);
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(route,
    { target_drone_ids: ids, plan_id: 'p1', idempotency_key: expect.any(String) }, expect.anything()));
  const phases = screen.getByRole('list', { name: 'Return phases' });
  expect(within(phases).getByRole('listitem', { current: 'step' })).toHaveTextContent('Going home');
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

test('a preview cannot widen To or replace verified leader home', async () => {
  render(<SwarmReturnControl {...props} targetIds={['2', '3']} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Return route or selection changed');
  expect(screen.getByRole('button', { name: 'Retry preview' })).toBeEnabled();
  expect(postGcsResource).toHaveBeenCalledWith(`${route}/preview`, { target_drone_ids: ['2', '3'] }, expect.anything());
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test.each([
  [409, 'H1 home unavailable.', 'Leader home unavailable.'],
  [422, [], 'Formation return unavailable for this selection.'],
])('an unavailable maneuver (%i) shows the reason in review', async (status, detail, reason) => {
  postGcsResource.mockRejectedValueOnce({ response: { status, data: { detail } } });
  render(<SwarmReturnControl {...props} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent(reason);
  expect(screen.getByRole('button', { name: 'Retry preview' })).toBeEnabled();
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
    expect(screen.getByRole('status')).toHaveTextContent('Checking leader home');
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
  expect(screen.getByRole('status')).toHaveTextContent('Leader, H2, H3');
  expect(JSON.parse(sessionStorage.getItem(props.storageKey)).return_id).toBe('return-1');
  expect(postGcsResource).toHaveBeenCalledTimes(2);
});

test('progress follows the observed journey and only counts measured landings', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValueOnce({ data: operation })
      .mockResolvedValueOnce({ data: { ...operation, leg_index: 1, leg_count: 17 } })
      .mockResolvedValueOnce({ data: { ...operation, leg_index: 2, leg_count: 17 } })
      .mockResolvedValueOnce({ data: { ...operation, state: 'landing', landed_hw_ids: ['1'] } })
      .mockResolvedValueOnce({ data: { ...operation, state: 'completed', landed_hw_ids: ids } });
    render(<SwarmReturnControl {...props} />);
    const phases = within(await screen.findByRole('list', { name: 'Return phases' }));
    expect(phases.getByRole('listitem', { current: 'step' })).toHaveTextContent('Going home');
    expect(phases.queryByText(/^Leg /)).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByText('Leg 1/17')).toBeVisible();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(phases.getByText('Leg 2/17')).toBeVisible();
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
    expect(screen.queryByRole('button', { name: 'Swarm Return' })).toBeNull();
    fireEvent.click(screen.getByText('Aircraft details'));
    const detail = within(screen.getByRole('list', { name: 'Aircraft return evidence' }));
    expect(detail.getAllByText(/PX4 Return requested/)).toHaveLength(2);
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByRole('status')).toHaveTextContent('PX4 Return · 1/3 confirmed · Check H2, H3');
    expect(detail.getByText(/In PX4 Return/)).toHaveTextContent('Leader');
    expect(detail.getByText(/PX4 Return unconfirmed/)).toHaveTextContent('H2');
    expect(detail.getByText(/Control changed.*Fallback skipped/)).toHaveTextContent('H3');
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(detail.getByText(/Landed after PX4 Return/)).toHaveTextContent('Leader');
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

test('advisory confirmation continues the same managed action with the exact selected To', async () => {
  const selected = ['1', '2'];
  postGcsResource.mockResolvedValueOnce({ data: { ...plan, target_drone_ids: selected,
    advisories: [{ code: 'leader_link_delayed', message: 'Leader data delayed.' }] } });
  render(<SwarmReturnControl {...props} targetIds={selected} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  await screen.findByText('Leader data delayed.');
  expect(screen.queryByRole('checkbox', { name: 'Continue with advisories' })).toBeNull();
  const start = screen.getByRole('button', { name: 'Start Swarm Return' });
  expect(start).toBeEnabled();
  fireEvent.click(start); fireEvent.click(start);
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(route,
    expect.objectContaining({ target_drone_ids: selected, plan_id: 'p1' }), expect.anything()));
  expect(postGcsResource.mock.calls.filter(([path]) => path === route)).toHaveLength(1);
});

test('missing selected route evidence cannot be replaced by an advisory or different command', async () => {
  postGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Selected leader home unavailable.' } } });
  render(<SwarmReturnControl {...props} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  await screen.findByText('Selected leader home unavailable.');
  expect(screen.getByRole('button', { name: 'Retry preview' })).toBeEnabled();
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test('single selected leader cannot invent a managed formation or expand the target set', async () => {
  postGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Select the leader and its returning followers in To' } } });
  render(<SwarmReturnControl {...props} targetIds={['1']} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  await screen.findByText('Select the leader and its returning followers in To');
  expect(screen.getByRole('button', { name: 'Retry preview' })).toBeEnabled();
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(postGcsResource).toHaveBeenCalledWith(`${route}/preview`, { target_drone_ids: ['1'] }, expect.anything());
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test('a session without fixed guidance warns before submission and during the wait', async () => {
  postGcsResource.mockResolvedValueOnce({ data: { ...plan, advisories: [{
    code: 'guidance_unavailable', message: 'H2 · Fixed landing guidance unavailable.',
  }] } });
  const view = render(<SwarmReturnControl {...props} />);
  const { dialog, start } = await review();
  expect(dialog.getByRole('alert')).toHaveTextContent('H2 · Fixed landing guidance unavailable.');
  expect(start).toBeEnabled();
  view.unmount();
  fetchGcsResource.mockResolvedValue({ data: { ...operation, state: 'rejoining',
    waiting_reasons: { 2: 'guidance_unavailable' }, server_time_ms: 90000, rejoin_until_ms: 98000 } });
  render(<SwarmReturnControl {...props} />);
  expect(await screen.findByText(/H2 · Fixed landing guidance unavailable/)).toBeVisible();
  expect(screen.getByRole('button', { name: /Land now/ })).toBeEnabled();
});

test('reload observes the station deadline and Land now addresses only that job', async () => {
  const waiting = { ...operation, state: 'rejoining', waiting_hw_ids: ['3'], server_time_ms: 90000, rejoin_until_ms: 98000 };
  fetchGcsResource.mockResolvedValue({ data: waiting });
  const { unmount } = render(<SwarmReturnControl {...props} />);
  expect(await screen.findByRole('timer')).toHaveTextContent('8s');
  unmount();
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, server_time_ms: 95000 } });
  render(<SwarmReturnControl {...props} />);
  expect(await screen.findByRole('timer')).toHaveTextContent('3s');
  expect(postGcsResource).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /Land now/ }));
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(`${route}/return-1/land-now`, {}, expect.anything()));
});

test('completed landing cannot claim a later armed flight has landed', async () => {
  const view = render(<SwarmReturnControl {...props} />);
  const { start } = await review();
  postGcsResource.mockImplementationOnce((path, payload) => Promise.resolve({ data: {
    ...operation, state: 'completed', landed_hw_ids: ids, idempotency_key: payload.idempotency_key,
  } }));
  fireEvent.click(start);
  await screen.findByRole('region', { name: 'Swarm Return progress' });
  view.rerender(<SwarmReturnControl {...props} members={props.members.map(m => ({ ...m, available: true, armed: true }))} />);
  expect(screen.queryByRole('region', { name: 'Swarm Return progress' })).toBeNull();
});

test('session storage failure keeps the same request in memory', async () => {
  const write = jest.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('Storage unavailable'); });
  try {
    render(<SwarmReturnControl {...props} />);
    const { start } = await review();
    fireEvent.click(start);
    await screen.findByRole('region', { name: 'Swarm Return progress' });
    expect(postGcsResource.mock.calls.filter(([path]) => path === route)).toHaveLength(1);
  } finally { write.mockRestore(); }
});

const inactive = { response: { status: 409, data: {
  detail: 'Legacy problem',
  recovery: { code: 'swarm_inactive', message: 'Swarm is off.', hw_ids: ['1'], actions: ['start', 'rtl', 'land', 'holdAll'] },
} } };

test.each([['Start Swarm', 'start'], ['RTL', 'rtl'], ['Land here', 'land'], ['Hold all · cluster', 'holdAll']])(
  'inactive swarm offers %s with frozen review IDs and never auto-dispatches', async (name, action) => {
    const onRecovery = jest.fn();
    postGcsResource.mockRejectedValueOnce(inactive);
    render(<SwarmReturnControl {...props} targetIds={['1', '3']} onRecovery={onRecovery} />);
    fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Leader · Swarm is off.');
    expect(onRecovery).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name }));
    expect(onRecovery).toHaveBeenCalledWith(action, ['1', '3']);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(postGcsResource).toHaveBeenCalledTimes(1);
  },
);

test('a late planner refusal cannot reopen a recovery action for an older intent', async () => {
  const onRecovery = jest.fn();
  const view = render(<SwarmReturnControl {...props} onRecovery={onRecovery} />);
  const { start } = await review();
  let reject;
  postGcsResource.mockImplementationOnce(() => new Promise((resolve, fail) => { reject = fail; }));
  fireEvent.click(start);
  view.rerender(<SwarmReturnControl {...props} recoveryRevision={1} onRecovery={onRecovery} />);
  await act(async () => { reject(inactive); });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(onRecovery).not.toHaveBeenCalled();
});

test('retry preview repeats a read, never submits a flight command', async () => {
  postGcsResource.mockRejectedValueOnce(new Error('offline'));
  render(<SwarmReturnControl {...props} onRecovery={jest.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Retry preview' }));
  await screen.findByText('Leader home → Land in place');
  expect(postGcsResource.mock.calls.map(([path]) => path)).toEqual([route + '/preview', route + '/preview']);
});

test('start refusal offers fresh recovery with the submitted scope after its own intent change', async () => {
  const onRecovery = jest.fn();
  const view = render(<SwarmReturnControl {...props} onRecovery={onRecovery} onBeforeManagedReturn={() => 1} />);
  const { start } = await review();
  let reject;
  postGcsResource.mockImplementationOnce(() => new Promise((resolve, fail) => { reject = fail; }));
  fireEvent.click(start);
  view.rerender(<SwarmReturnControl {...props} recoveryRevision={1} onRecovery={onRecovery} />);
  await act(async () => { reject(inactive); });
  expect(screen.getByRole('alert')).toHaveTextContent('Leader · Swarm is off.');
  fireEvent.click(screen.getByRole('button', { name: 'RTL' }));
  expect(onRecovery).toHaveBeenCalledWith('rtl', ids);
  expect(postGcsResource).toHaveBeenCalledTimes(2);
});

test('a later recipient change invalidates every recovery choice in an open review', async () => {
  const onRecovery = jest.fn();
  postGcsResource.mockRejectedValueOnce(inactive);
  const view = render(<SwarmReturnControl {...props} onRecovery={onRecovery} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  await screen.findByText('Leader · Swarm is off.');
  view.rerender(<SwarmReturnControl {...props} targetIds={['1', '2']} onRecovery={onRecovery} />);
  expect(screen.queryByRole('group', { name: 'Recovery actions' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Start Swarm' })).toBeDisabled();
  expect(onRecovery).not.toHaveBeenCalled();
});

test('a dropped Return preview retries the same selection without starting Return', async () => {
  postGcsResource.mockRejectedValueOnce({ code: 'ERR_NETWORK' });
  render(<SwarmReturnControl {...props} />);
  await review();
  expect(postGcsResource.mock.calls.map(([path, body]) => [path, body.target_drone_ids]))
    .toEqual([[route + '/preview', ids], [route + '/preview', ids]]);
});

test('switching layout reviews a new station footprint and submits that plan exactly once', async () => {
  const slots = ids.map((hw_id, i) => ({ hw_id, north_m: 3 * i, east_m: 0, launch_delta_m: i * 0.6 }));
  const captured = { ...plan, slots, captured_available: true, layout: 'captured' };
  postGcsResource.mockResolvedValueOnce({ data: captured }).mockResolvedValueOnce({ data: {
    ...captured, layout: 'current', plan_id: 'rotated', slots: [slots[0]],
  } });
  render(<SwarmReturnControl {...props} />);
  const { dialog, start } = await review();
  expect(dialog.getByText('1.2 m from launch')).toBeVisible();
  fireEvent.change(dialog.getByRole('combobox', { name: /Land in/ }), { target: { value: 'current' } });
  expect(start).toBeDisabled();
  await waitFor(() => expect(start).toBeEnabled());
  expect(dialog.getAllByText('Estimate unavailable')).toHaveLength(2);
  expect(postGcsResource.mock.calls[1][1]).toEqual({ target_drone_ids: ids, layout: 'current' });
  fireEvent.click(start);
  expect(postGcsResource.mock.calls.filter(([path]) => path === route).map(([, p]) => p.plan_id)).toEqual(['rotated']);
});

test('a later flight retires an interrupted return even if telemetry drops again', async () => {
  const view = render(<SwarmReturnControl {...props} />);
  const { start } = await review();
  postGcsResource.mockImplementationOnce((path, payload) => Promise.resolve({ data: {
    ...operation, state: 'interrupted', flight_ids: { '1': 'first' }, idempotency_key: payload.idempotency_key,
  } }));
  fireEvent.click(start);
  await screen.findByRole('region', { name: 'Swarm Return progress' });
  const rerender = flight_id => view.rerender(<SwarmReturnControl {...props}
    members={props.members.map(m => ({ ...m, available: true, armed: true, flight_id }))} />);
  rerender('first');
  expect(screen.getByText(/Return interrupted/)).toBeVisible();
  rerender('second');
  view.rerender(<SwarmReturnControl {...props} />);
  expect(screen.queryByRole('region', { name: 'Swarm Return progress' })).toBeNull();
});

test('finishing Jog refreshes the same review without sending Return', async () => {
  postGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { recovery: {
    code: 'leader_moving', hw_ids: ['1'], message: 'Finishing movement.',
  } } } });
  render(<SwarmReturnControl {...props} onRecovery={jest.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  expect(await screen.findByText(/Finishing movement/)).toHaveAttribute('role', 'status');
  expect(screen.getByRole('button', { name: 'Land here' })).toBeEnabled();
  expect(await screen.findByRole('button', { name: 'Start Swarm Return' }, { timeout: 3500 })).toBeEnabled();
  expect(postGcsResource.mock.calls.map(([url]) => url)).toEqual([route + '/preview', route + '/preview']);
});

test('a late disarm heartbeat keeps the completed receipt until the next takeoff', async () => {
  const members = props.members.map(m => ({ ...m, available: true, armed: true, landed_state: 1 }));
  const view = render(<SwarmReturnControl {...props} members={members} />);
  const { start } = await review();
  postGcsResource.mockImplementationOnce((path, payload) => Promise.resolve({ data: {
    ...operation, state: 'completed', landed_hw_ids: ids, flight_ids: { '1': 'first' },
    idempotency_key: payload.idempotency_key,
  } }));
  fireEvent.click(start);
  const progress = await screen.findByRole('region', { name: 'Swarm Return progress' });
  expect(progress).toHaveAttribute('data-landed', 'true');
  view.rerender(<SwarmReturnControl {...props} members={members} groundedIds={['1', '2']} />);
  expect(screen.getByText('Live ground status · 2/3 confirmed')).toBeVisible();
  view.rerender(<SwarmReturnControl {...props} groundedIds={ids} members={members.map(m => ({ ...m, armed: false }))} />);
  expect(screen.queryByText(/Live ground status/)).toBeNull();
  expect(progress).toBeVisible();
  view.rerender(<SwarmReturnControl {...props} members={members.map(m => ({ ...m, landed_state: 3 }))} />);
  expect(progress).not.toBeInTheDocument();
});

test('landing timing changes require a matching new preview with the original recipients', async () => {
  postGcsResource.mockImplementation((path, payload) => Promise.resolve({ data: path.endsWith('/preview')
    ? { ...plan, plan_id: payload.landing_timing, layout: 'captured', landing_timing: payload.landing_timing, recovery_sec: 35 }
    : { ...operation, idempotency_key: payload.idempotency_key, plan_id: payload.plan_id } }));
  render(<FlightTimingContext.Provider value={{ landing_timing: 'best_effort' }}>
    <SwarmReturnControl {...props} />
  </FlightTimingContext.Provider>);
  const { dialog } = await review();
  expect(dialog.getByText(/35 s then land/)).toBeVisible();
  const select = dialog.getByRole('combobox', { name: 'Landing timing' });
  expect(select).toHaveValue('best_effort');
  fireEvent.change(select, { target: { value: 'independent' } });
  expect(await dialog.findByRole('combobox', { name: 'Landing timing' })).toHaveValue('independent');
  expect(postGcsResource).toHaveBeenLastCalledWith(route + '/preview',
    { target_drone_ids: ids, layout: 'captured', landing_timing: 'independent' }, expect.anything());
  fireEvent.click(dialog.getByRole('button', { name: 'Start Swarm Return' }));
  await waitFor(() => expect(postGcsResource).toHaveBeenLastCalledWith(route,
    { target_drone_ids: ids, plan_id: 'independent', idempotency_key: expect.any(String) }, expect.anything()));
});

test('missing launch evidence advises only for the selected airborne leader and never blocks review', () => {
  const members = props.members.map(m => ({ ...m, follow: m.hw_id === '1' ? '0' : '1',
    available: true, armed: true, landed_state: 2 }));
  const view = render(<SwarmReturnControl {...props} members={members} />);
  expect(screen.getByText(/Launch point unconfirmed/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Swarm Return' })).toBeEnabled();
  view.rerender(<SwarmReturnControl {...props} members={members} targetIds={['2', '3']} />);
  expect(screen.queryByText(/Launch point unconfirmed/)).toBeNull();
  for (const update of [{ landed_state: 1 }, { armed: false }, { available: false }, { flight_id: 'current' }]) {
    view.rerender(<SwarmReturnControl {...props} members={[{ ...members[0], ...update }, ...members.slice(1)]} />);
    expect(screen.queryByText(/Launch point unconfirmed/)).toBeNull();
  }
});

test('a long Jog keeps direct recovery available past the request timeout and closing stops previews', async () => {
  jest.useFakeTimers();
  try {
    postGcsResource.mockRejectedValue({ response: { status: 409, data: { recovery: {
      code: 'leader_moving', hw_ids: ['1'], message: 'Finishing movement.',
    } } } });
    render(<SwarmReturnControl {...props} onRecovery={jest.fn()} />);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' })));
    for (let i = 0; i < 10; i++) await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByText(/Finishing movement/)).toHaveAttribute('role', 'status');
    expect(screen.getByRole('button', { name: 'Land here' })).toBeEnabled();
    const calls = postGcsResource.mock.calls.length;
    expect(calls).toBeGreaterThan(8);
    expect(postGcsResource.mock.calls.every(([url]) => url === route + '/preview')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Land here' }));
    await act(async () => { jest.advanceTimersByTime(4500); });
    expect(postGcsResource).toHaveBeenCalledTimes(calls);
  } finally {
    jest.useRealTimers();
  }
});
