import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SequentialReturnControl from './SequentialReturnControl';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';

jest.mock('../services/gcsApiService', () => ({
  fetchGcsResource: jest.fn(), postGcsResource: jest.fn(),
}));

const props = { targetIds: ['1', '2'], targetNames: ['Leader', 'Follower'] };
const waiting = {
  return_id: 'return-1', state: 'waiting', target_drone_ids: ['1', '2'],
  delay_sec: 10, next_hw_id: '2', commands: [{ hw_id: '1', command_id: 'rtl-1' }],
};

function ReturnWithOtherActions() {
  const [open, setOpen] = React.useState(true);
  const [toolbarTarget, setToolbarTarget] = React.useState(null);
  return <>
    <button type="button" onClick={() => setOpen(!open)}>Other actions</button>
    {open && <div ref={setToolbarTarget} />}
    <SequentialReturnControl {...props} toolbarTarget={toolbarTarget} />
  </>;
}

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  fetchGcsResource.mockResolvedValue({ data: null });
  postGcsResource.mockResolvedValue({ data: waiting });
});

test('defaults to 10 seconds, opening sends nothing, confirmation names order', async () => {
  render(<SequentialReturnControl {...props} />);
  expect(screen.getByLabelText('Seconds between RTL commands')).toHaveValue(10);
  fireEvent.click(screen.getByRole('button', { name: /sequential rtl/i }));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByText('Leader · first')).toBeInTheDocument();
  expect(within(dialog).getByText('Follower · +10 s')).toBeInTheDocument();
  expect(postGcsResource).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start return' }));
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(
    '/api/v1/swarm/runtime/sequential-return',
    expect.objectContaining({ target_drone_ids: ['1', '2'], delay_sec: 10 }),
  ));
  expect(await screen.findByText('1/2 RTL commands tracked')).toBeInTheDocument();
});

test('editable interval and changed targets require a fresh review', async () => {
  const { rerender } = render(<SequentialReturnControl {...props} />);
  fireEvent.change(screen.getByLabelText('Seconds between RTL commands'), { target: { value: '20' } });
  fireEvent.click(screen.getByRole('button', { name: /sequential rtl/i }));
  expect(within(screen.getByRole('dialog')).getByText('Follower · +20 s')).toBeInTheDocument();
  rerender(<SequentialReturnControl targetIds={['2']} targetNames={['Follower']} />);
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Start return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Selection changed');
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('refresh recovers the running queue and cancellation targets its identity', async () => {
  fetchGcsResource.mockResolvedValue({ data: waiting });
  render(<SequentialReturnControl {...props} />);
  const cancel = await screen.findByRole('button', { name: 'Cancel remaining' });
  expect(screen.getByRole('button', { name: /sequential rtl/i })).toBeDisabled();
  fireEvent.click(cancel);
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith(
    '/api/v1/swarm/runtime/sequential-return/return-1/cancel',
  ));
});

test('tracked RTL keeps its dispatch count and one poll after Other actions closes', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValueOnce({ data: { ...waiting, rtl_dispatched_count: 0 } })
      .mockResolvedValueOnce({ data: { ...waiting, rtl_dispatched_count: 1 } });
    render(<ReturnWithOtherActions />);
    await act(async () => {});
    expect(screen.getByRole('button', { name: /sequential rtl/i })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
    expect(screen.queryByRole('button', { name: /sequential rtl/i })).not.toBeInTheDocument();
    expect(screen.getByText('0/2 RTL dispatches started')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel remaining' })).toBeVisible();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByText('1/2 RTL dispatches started')).toBeInTheDocument();
    expect(fetchGcsResource).toHaveBeenCalledTimes(2);
    expect(postGcsResource).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test('a lost response stays visible after Other actions closes and recovers read-only after reconnect', async () => {
  let reject;
  postGcsResource.mockReturnValue(new Promise((_, no) => { reject = no; }));
  const first = render(<ReturnWithOtherActions />);
  fireEvent.click(screen.getByRole('button', { name: /sequential rtl/i }));
  const confirm = within(screen.getByRole('dialog')).getByRole('button', { name: 'Start return' });
  fireEvent.click(confirm); fireEvent.click(confirm);
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledTimes(1));
  const request = postGcsResource.mock.calls[0][1];
  expect(screen.getByRole('status')).toHaveTextContent('Sending');
  await act(async () => reject(new Error('network error')));
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  expect(screen.getByRole('status')).toHaveTextContent('Unconfirmed');
  expect(screen.getByRole('button', { name: 'Check return' })).toBeVisible();
  expect(screen.queryByRole('button', { name: /sequential rtl/i })).not.toBeInTheDocument();
  first.unmount();
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, idempotency_key: request.idempotency_key } });
  render(<SequentialReturnControl {...props} />);
  expect(await screen.findByRole('button', { name: 'Cancel remaining' })).toBeInTheDocument();
  expect(fetchGcsResource).toHaveBeenCalledWith('/api/v1/swarm/runtime/sequential-return', {
    params: { idempotency_key: request.idempotency_key },
  });
  expect(postGcsResource).toHaveBeenCalledTimes(1);
  expect(sessionStorage.getItem('mds:managed-return:pending')).toBeNull();
});

test('invalid interval cannot dispatch', async () => {
  render(<SequentialReturnControl {...props} />);
  fireEvent.change(screen.getByLabelText('Seconds between RTL commands'), { target: { value: '0' } });
  expect(screen.getByRole('button', { name: /sequential rtl/i })).toBeDisabled();
  await waitFor(() => expect(fetchGcsResource).toHaveBeenCalled());
});

test('compact Return reviews interval and rejects a changed formation', async () => {
  const { rerender } = render(<SequentialReturnControl {...props} compact contextKey="old" />);
  fireEvent.click(screen.getByRole('button', { name: 'Sequential RTL' }));
  expect(screen.getByRole('spinbutton', { name: 'Return interval' })).toHaveValue(10);
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Return interval' }), { target: { value: '0' } });
  fireEvent.click(screen.getByRole('button', { name: 'Start return' }));
  expect(postGcsResource).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Return interval' }), { target: { value: '10' } });
  rerender(<SequentialReturnControl {...props} compact contextKey="new" />);
  fireEvent.click(screen.getByRole('button', { name: 'Start return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Selection changed');
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('historical terminal return is not shown on initial poll', async () => {
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'dispatched' } });
  render(<SequentialReturnControl {...props} compact />);
  await waitFor(() => expect(fetchGcsResource).toHaveBeenCalled());
  expect(screen.queryByText('RTL commands started')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Sequential RTL' })).toBeEnabled();
});

test.each([null, {}])('empty queue response %p does not render a queue or crash', async (data) => {
  fetchGcsResource.mockResolvedValue({ data });
  render(<SequentialReturnControl {...props} compact />);
  await waitFor(() => expect(fetchGcsResource).toHaveBeenCalled());
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
  if (data === null) expect(screen.getByRole('button', { name: 'Sequential RTL' })).toBeEnabled();
  else expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

test('active queue stays visible across poll failure and selection change offers explicit details', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValueOnce({ data: waiting }).mockRejectedValue(new Error('offline'));
    const { rerender } = render(<SequentialReturnControl {...props} compact />);
    await act(async () => {});
    expect(screen.getByRole('button', { name: 'Cancel remaining' })).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1500); });
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByRole('alert')).toHaveTextContent('Return status unavailable');
    expect(screen.getByRole('button', { name: 'Cancel remaining' })).toBeInTheDocument();
    rerender(<SequentialReturnControl targetIds={['3']} targetNames={['Other']} compact contextKey="other" />);
    expect(screen.queryByRole('button', { name: 'Cancel remaining' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Return active for other aircraft/ }));
    expect(screen.getByRole('button', { name: 'Cancel remaining' })).toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});

test('new dispatched notice expires after 10 seconds, failures need acknowledgement only', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValue({ data: waiting });
    render(<SequentialReturnControl {...props} compact />);
    await act(async () => {});
    fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'dispatched' } });
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByText('RTL commands started')).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(10000); });
    expect(screen.queryByText('RTL commands started')).not.toBeInTheDocument();
    fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'failed', message: 'Drone 2 rejected RTL' } });
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByText('Drone 2 rejected RTL')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss notice' }));
    expect(screen.queryByText('Drone 2 rejected RTL')).not.toBeInTheDocument();
    expect(postGcsResource).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});


test('continues past dispatch and shows individually confirmed landings', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValueOnce({ data: waiting })
      .mockResolvedValueOnce({ data: { ...waiting, state: 'dispatched', rtl_results: { '1': 'landed', '2': 'in_progress' } } })
      .mockResolvedValue({ data: { ...waiting, state: 'dispatched', rtl_results: { '1': 'landed', '2': 'landed' } } });
    render(<SequentialReturnControl {...props} compact />);
    await act(async () => {});
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByText('Return sent · 1/2 landed')).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByText('Landed · 2/2')).toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});

test('stopped return recovers stop and later Hold evidence and offers review without sending', async () => {
  const review = jest.fn();
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'failed', commands: [], message: 'Hold not confirmed',
    hold_confirmation: { stopped_at_ms: 1700000000000, confirmed_at_stop: ['2'], pending_at_stop: ['1'], confirmed_now: ['1', '2'], pending_now: [] } } });
  render(<SequentialReturnControl {...props} compact onReviewImmediateReturn={review} />);
  expect(await screen.findByText('0/2 RTL commands tracked')).toBeInTheDocument();
  expect(screen.getByText(/Hold at queue stop: 1 confirmed/)).toBeInTheDocument();
  expect(screen.getByText(/Latest Hold receipts: 2 confirmed/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /Review Immediate RTL for current To/ }));
  expect(review).toHaveBeenCalledTimes(1);
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('archived zero-RTL failure names H3 and a late Hold cannot make it successful or active', async () => {
  jest.useFakeTimers();
  try {
    const failed = { return_id: '41bb4d93-5081-4c4f-b277-6516243045d9', state: 'failed',
      target_drone_ids: ['1', '2', '3'], commands: [], rtl_dispatched_count: 0,
      message: 'Hold not confirmed: Drone 3: unavailable. No RTL commands sent.',
      updated_at_ms: 1796394902336,
      hold_confirmation: { confirmed_at_stop: [], pending_at_stop: ['1', '2', '3'],
        delivery_at_stop: { '1': { category: 'accepted' }, '2': { category: 'accepted' }, '3': { category: 'offline' } } } };
    fetchGcsResource.mockResolvedValue({ data: failed });
    const review = jest.fn();
    render(<SequentialReturnControl targetIds={['1', '2', '3']} targetNames={['H1', 'H2', 'H3']} compact onReviewImmediateReturn={review} />);
    await act(async () => {});
    expect(screen.getByRole('status')).toHaveTextContent('No RTL sent · H3 unreachable');
    expect(screen.getByText('Return details')).toBeInTheDocument();
    fetchGcsResource.mockResolvedValue({ data: { ...failed, hold_confirmation: {
      ...failed.hold_confirmation, confirmed_now: ['1', '2', '3'], pending_now: [] } } });
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByRole('status')).toHaveTextContent('No RTL sent · H3 unreachable');
    expect(screen.getByText(/Latest Hold receipts: 3 confirmed/)).toBeInTheDocument();
    fetchGcsResource.mockResolvedValue({ data: { ...failed, state: 'holding', updated_at_ms: 1796394902000 } });
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.queryByRole('button', { name: 'Cancel remaining' })).not.toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('No RTL sent · H3 unreachable');
    fireEvent.click(screen.getByRole('button', { name: /Review Immediate RTL/ }));
    expect(review).toHaveBeenCalledTimes(1);
    expect(postGcsResource).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test('status loss retains presentation through grace and leaves the action available', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockRejectedValue(new Error('offline'));
    render(<SequentialReturnControl {...props} compact />);
    await act(async () => {});
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sequential RTL' })).toBeEnabled();
    await act(async () => { jest.advanceTimersByTime(1500); });
    expect(screen.getByRole('alert')).toHaveTextContent('Return status unavailable');
    expect(screen.getByRole('button', { name: 'Sequential RTL' })).toBeEnabled();
    expect(postGcsResource).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test('opening the page during the landing phase shows the existing Return receipt', async () => {
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'dispatched',
    rtl_results: { '1': 'landed', '2': 'in_progress' } } });
  render(<SequentialReturnControl {...props} compact />);

  expect(await screen.findByText('Return sent · 1/2 landed')).toBeInTheDocument();
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('a late manual lookup cannot undo a receipt confirmed by the background poll', async () => {
  jest.useFakeTimers();
  try {
    const request = { idempotency_key: 'saved-return', target_drone_ids: ['1', '2'], delay_sec: 10 };
    sessionStorage.setItem('mds:managed-return:pending', JSON.stringify(request));
    let rejectManual;
    fetchGcsResource.mockRejectedValueOnce(new Error('offline'))
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectManual = reject; }))
      .mockResolvedValue({ data: { ...waiting, idempotency_key: request.idempotency_key } });
    render(<SequentialReturnControl {...props} compact />);
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: 'Check return' }));
    await act(async () => { jest.advanceTimersByTime(1500); });
    await act(async () => rejectManual(new Error('late network failure')));
    expect(screen.queryByText('Unconfirmed · saved Return receipt')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel remaining' })).toBeInTheDocument();
    expect(postGcsResource).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test.each([null, undefined])('an unknown dispatch count %p cannot imply zero RTL from empty command records', async count => {
  const failed = { ...waiting, state: 'failed', commands: [], message: 'Hold not confirmed: Drone 3: unavailable. No RTL commands sent.',
    rtl_dispatched_count: count };
  fetchGcsResource.mockResolvedValue({ data: failed });
  render(<SequentialReturnControl {...props} compact />);
  expect(await screen.findByText('Return queue stopped')).toBeInTheDocument();
  expect(screen.queryByText(/^No RTL sent/)).not.toBeInTheDocument();
});

test('only an explicit legacy no-RTL statement supports a missing dispatch-count field', async () => {
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'failed', commands: [],
    message: 'Hold not confirmed: Drone 3: unavailable. No RTL commands sent.' } });
  render(<SequentialReturnControl {...props} compact />);
  expect(await screen.findByText('No RTL sent · H3 unreachable')).toBeInTheDocument();
});

test('a discarded older submission response preserves its pending recovery identity', async () => {
  fetchGcsResource.mockResolvedValue({ data: { ...waiting, state: 'failed', created_at_ms: 200 } });
  postGcsResource.mockImplementation((_, request) => Promise.resolve({ data: { ...waiting,
    return_id: 'older-reply', created_at_ms: 100, idempotency_key: request.idempotency_key } }));
  render(<SequentialReturnControl {...props} compact />);
  await screen.findByText('Return queue stopped');
  fireEvent.click(screen.getByRole('button', { name: 'Sequential RTL' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Start return' }));
  await screen.findByText('Unconfirmed · saved Return receipt');
  expect(JSON.parse(sessionStorage.getItem('mds:managed-return:pending')).idempotency_key)
    .toBe(postGcsResource.mock.calls[0][1].idempotency_key);
  expect(screen.getByRole('button', { name: 'Check return' })).toBeEnabled();
});
