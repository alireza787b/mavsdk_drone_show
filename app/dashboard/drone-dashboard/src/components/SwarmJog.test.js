import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import SwarmJog from './SwarmJog';
import { sendDroneCommand } from '../services/droneApiService';
import { fetchGcsResource, getFleetNodeEnvResponse, getPrecisionMovePolicyResponse } from '../services/gcsApiService';
import { trackCommandReceipt } from '../utilities/commandLifecycleFeedback';

const mockActivity = {};
jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => mockActivity }));
jest.mock('../utilities/commandLifecycleFeedback', () => ({ trackCommandReceipt: jest.fn() }));
jest.mock('../services/droneApiService', () => ({ ...jest.requireActual('../services/droneApiService'), sendDroneCommand: jest.fn() }));
jest.mock('../services/gcsApiService', () => ({ ...jest.requireActual('../services/gcsApiService'),
  getFleetNodeEnvResponse: jest.fn(), getPrecisionMovePolicyResponse: jest.fn(), fetchGcsResource: jest.fn() }));

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mockActivity.commandHistory = [];
  mockActivity.commandMonitors = [];
  getPrecisionMovePolicyResponse.mockResolvedValue({ data: {} });
  getFleetNodeEnvResponse.mockResolvedValue({ data: {} });
});
const openJog = () => fireEvent.click(screen.getByRole('button', { name: 'Open Jog' }));
const forward = () => screen.getByRole('button', { name: /^Forward [0-9]/ });

test('Jog shows measured displacement only with fresh positions, separately from acceptance', async () => {
  const chooser = (latitude, age) => <SwarmJog runtimeMode="sitl" context="move" open targets={['1']} sampleAgeMs={age}
    members={[{ hw_id: '1', follow: '0', available: true, armed: true, landed_state: 2,
      position_lat: latitude, position_long: 9, global_position_valid: true, global_position_age_ms: 100 }]}
    onClose={jest.fn()} onHoldAll={jest.fn()} />;
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'jog' });
  const { rerender } = render(chooser(47, 0));
  fireEvent.click(await screen.findByRole('button', { name: 'Open Jog' }));
  fireEvent.click(forward());
  await screen.findByText('Horizontal change · 0.0 m');
  rerender(chooser(47.000009, 300));
  expect(screen.getByText('Horizontal change · 1.0 m')).toBeVisible();
  rerender(chooser(47.000009, 4900));
  expect(screen.queryByText(/Horizontal change/)).toBeNull();
  sendDroneCommand.mockClear();
});

test('one follower must confirm its own Hold before Jog and stays independent after a move', async () => {
  const d2 = { hw_id: '2', follow: '1', available: true, armed: true, landed_state: 2, smart_swarm_active: true };
  const chooser = (props, open = true) => <SwarmJog runtimeMode="sitl" context="test" open={open} targets={['1', '2']} members={[{ ...d2, hw_id: '1', follow: '0' }, { ...d2, ...props }]}
    onClose={jest.fn()} onHoldAll={jest.fn()} />;
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'hold' })
    .mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'move' });
  const { rerender } = render(chooser());
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
  fireEvent.click(screen.getByRole('button', { name: /Stop following/ }));
  expect(await screen.findByRole('button', { name: 'Waiting for Hold' })).toBeDisabled();
  expect(sendDroneCommand.mock.calls[0][0]).toMatchObject({ mission_type: 102, target_drone_ids: ['2'] });
  const held = { smart_swarm_active: false, flight_mode: 0x03040000, last_control_command_id: 'hold' };
  rerender(chooser(held, false));
  rerender(chooser(held));
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
  expect(screen.getByRole('button', { name: 'Waiting for Hold' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: 'Forward 1 m' })).toBeNull();
  mockActivity.commandHistory = [{ commandId: 'hold', isTerminal: true, executionDetails: {
    2: { action_result: { success: true, final_vehicle_state: { outcome: 'held' } } },
  } }];
  rerender(chooser({ ...held, last_control_command_id: 'other' }));
  expect(screen.queryByRole('button', { name: 'Forward 1 m' })).toBeNull();
  rerender(chooser(held));
  fireEvent.click(await screen.findByRole('button', { name: 'Open Jog' }));
  fireEvent.click(forward());
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(2));
  expect(sendDroneCommand.mock.calls[1][0]).toMatchObject({ mission_type: 112, target_drone_ids: ['2'] });
  rerender(chooser({ ...held, last_control_command_id: 'move' }));
  expect(forward()).toBeDisabled();
  rerender(chooser({ available: false }));
  expect(screen.queryByRole('button', { name: 'Forward 1 m' })).toBeNull();
});

const chooser = (open = true, owner = 'leader-session') => <SwarmJog runtimeMode="sitl" open={open} context="leader" targets={['1']}
  members={[{ hw_id: '1', last_control_command_id: owner, callsign: 'NET-01', follow: '0', available: true, armed: true, landed_state: 2 }]}
  onClose={jest.fn()} onHoldAll={jest.fn()} />;

test('5 m Up cannot be followed by Forward until this exact move finishes, even after reopening', async () => {
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'up' });
  const view = render(chooser());
  openJog();
  expect(screen.getByRole('dialog', { name: /NET-01/ })).not.toHaveAttribute('aria-modal');
  fireEvent.change(screen.getByLabelText('Move step'), { target: { value: '5' } });
  fireEvent.click(screen.getByRole('button', { name: 'Up 5 m' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalled());
  expect(forward()).toBeDisabled();
  expect(sendDroneCommand.mock.calls[0][0].precision_move.translation_m.up).toBe(5);
  mockActivity.commandMonitors = [{ commandId: 'up', isTerminal: false, progress: { label: 'Executing' } }];
  view.rerender(chooser(false));
  view.rerender(chooser());
  openJog();
  expect(screen.getByRole('status', { name: 'Move status' })).toHaveTextContent('Up 5 m');
  expect(screen.getByRole('button', { name: 'Dispatch Hold' })).toBeEnabled();
  fireEvent.change(screen.getByLabelText('Move step'), { target: { value: '2' } });
  expect(forward()).toBeDisabled();
  fireEvent.click(forward());
  fireEvent.click(screen.getByRole('radio', { name: 'Planned' }));
  fireEvent.click(forward());
  expect(screen.getByRole('button', { name: 'Send move' })).toBeDisabled();
  fireEvent.click(screen.getByRole('radio', { name: 'Live Jog' }));
  mockActivity.commandHistory = [{ commandId: 'other', isTerminal: true }];
  view.rerender(chooser());
  expect(forward()).toBeDisabled();
  mockActivity.commandMonitors = [];
  mockActivity.commandHistory.push({ commandId: 'up', isTerminal: true, outcome: 'completed', progress: { label: 'Completed' } });
  view.rerender(chooser());
  expect(forward()).toBeEnabled();
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'forward' });
  fireEvent.click(forward());
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(2));
  expect(sendDroneCommand.mock.calls[0][0].expected_move_owner).toBe('leader-session');
  expect(sendDroneCommand.mock.calls[1][0].expected_move_owner).toBe('up');
  expect(sendDroneCommand.mock.calls[1][0].precision_move.translation_m.forward).toBe(2);
});

test('lost receipt remains read-only across a remount and blocks another move', async () => {
  sendDroneCommand.mockRejectedValueOnce(Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' }));
  const { unmount } = render(chooser());
  openJog();
  fireEvent.click(forward());
  await screen.findByRole('button', { name: 'Check receipt' });
  const sent = sendDroneCommand.mock.calls[0][0];
  unmount();
  render(chooser());
  openJog();
  expect(forward()).toBeDisabled();
  fetchGcsResource.mockResolvedValue({ data: { accepted_for_tracking: true, command_id: 'move' } });
  fireEvent.click(screen.getByRole('button', { name: 'Check receipt' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalled());
  expect(fetchGcsResource).toHaveBeenCalledWith('/api/v1/commands/lookup', { params: { idempotency_key: sent.idempotency_key } });
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
  expect(forward()).toBeDisabled();
});

test('Hold can interrupt a pending POST and minimizing keeps recovery and move feedback visible', async () => {
  let finishMove;
  sendDroneCommand.mockImplementationOnce(() => new Promise(resolve => { finishMove = resolve; }))
    .mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'stop' });
  const { rerender } = render(chooser());
  openJog();
  fireEvent.click(forward());
  fireEvent.click(screen.getByRole('button', { name: 'Minimize Jog' }));
  expect(screen.getByRole('status', { name: 'Move status' })).toHaveTextContent('Sending');
  expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Dispatch Hold' }));
  expect(sendDroneCommand.mock.calls[1][0]).toMatchObject({ mission_type: 102, target_drone_ids: ['1'] });
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledTimes(1));
  finishMove({ accepted_for_tracking: true, command_id: 'move' });
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledTimes(2));
  mockActivity.commandHistory = [{ commandId: 'move', isTerminal: true, progress: { label: 'Superseded' } }];
  rerender(chooser());
  fireEvent.click(screen.getByRole('button', { name: 'Expand Jog' }));
  expect(forward()).toBeDisabled();
  mockActivity.commandHistory.push({ commandId: 'stop', isTerminal: true, progress: { label: 'Completed' } });
  rerender(chooser());
  expect(forward()).toBeEnabled();
  expect(screen.getByRole('status', { name: 'Move status' })).toHaveTextContent('Superseded');
  expect(sendDroneCommand).toHaveBeenCalledTimes(2);
});

test('missing execution evidence cannot be replaced by a different receipt', async () => {
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'original' });
  const { rerender } = render(chooser());
  openJog();
  fireEvent.click(forward());
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledTimes(1));
  mockActivity.commandMonitors = [{ commandId: 'original', trackingIssue: 'timeout', isTerminal: false }];
  rerender(chooser());
  fetchGcsResource.mockResolvedValue({ data: { accepted_for_tracking: true, command_id: 'wrong' } });
  fireEvent.click(screen.getByRole('button', { name: 'Check status' }));
  await screen.findByText(/Receipt identity changed/);
  expect(forward()).toBeDisabled();
  expect(trackCommandReceipt).toHaveBeenCalledTimes(1);
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
});

test('the panel can be moved by keyboard, docked and reset without sending', () => {
  render(chooser());
  openJog();
  const panel = screen.getByRole('dialog');
  fireEvent.keyDown(screen.getByRole('button', { name: 'Move Jog panel' }), { key: 'ArrowDown' });
  expect(panel.style.getPropertyValue('--jog-y')).toEqual('32px');
  fireEvent.click(screen.getByRole('button', { name: 'Dock Jog left' }));
  expect(panel).toHaveAttribute('data-left', 'true');
  fireEvent.click(screen.getByRole('button', { name: 'Reset Jog position' }));
  expect(panel).not.toHaveAttribute('data-left');
  expect(panel.style.getPropertyValue('--jog-y')).toEqual('');
  expect(sendDroneCommand).not.toHaveBeenCalled();
});

test('a joining follower needs a Hold handoff before the first active telemetry', () => {
  render(<SwarmJog runtimeMode="sitl" open context="join" targets={['2']} nodes={{ 2: { starting: true } }}
    members={[{ hw_id: '2', follow: '1', available: true, armed: true, landed_state: 2, smart_swarm_active: false }]}
    onClose={jest.fn()} onHoldAll={jest.fn()} />);
  expect(screen.getByRole('button', { name: /Stop following/ })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Open Jog' })).toBeNull();
});

test('terminal tracker timeout waits for the matching late execution and updates the result', async () => {
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'late' });
  const { rerender } = render(chooser());
  openJog();
  fireEvent.click(forward());
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalled());
  const timeout = { commandId: 'late', isTerminal: true, outcome: 'timeout', errorSummary: 'Outcome unknown' };
  mockActivity.commandHistory = [timeout];
  rerender(chooser());
  expect(forward()).toBeDisabled();
  expect(screen.getByText('Timed out · outcome unconfirmed')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Check status' })).toBeEnabled();
  mockActivity.commandHistory = [{ ...timeout, lateEvidence: { executions: 1, result: 'succeeded', label: 'Late success' } }];
  rerender(chooser());
  expect(forward()).toBeEnabled();
  expect(screen.getByText('Late success')).toBeVisible();
  expect(screen.queryByText('Outcome unknown')).toBeNull();
});

test('a confirmed newer Hold fences a missing move receipt only after matching native ownership', async () => {
  sendDroneCommand.mockRejectedValueOnce(Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' }))
    .mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'new-hold' })
    .mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'fresh' });
  const { rerender } = render(chooser());
  openJog();
  fireEvent.click(forward());
  fetchGcsResource.mockRejectedValueOnce({ response: { status: 404 } });
  fireEvent.click(await screen.findByRole('button', { name: 'Check receipt' }));
  await screen.findByText(/Receipt not found/);
  fireEvent.click(screen.getByRole('button', { name: 'Dispatch Hold' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalled());
  expect(sendDroneCommand.mock.calls[1][0]).not.toHaveProperty('expected_move_owner');
  mockActivity.commandHistory = [{ commandId: 'new-hold', isTerminal: true, outcome: 'completed' }];
  rerender(chooser());
  expect(forward()).toBeDisabled();
  rerender(chooser(true, 'new-hold'));
  expect(forward()).toBeEnabled();
  expect(screen.queryByText(/Receipt not found/)).toBeNull();
  fireEvent.click(forward());
  expect(sendDroneCommand.mock.calls[2][0].expected_move_owner).toBe('new-hold');
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledTimes(2));
});

test('a definite rejection names the new direction and allows another deliberate tap', async () => {
  sendDroneCommand.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'first' })
    .mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Aircraft control changed' } } });
  const { rerender } = render(chooser());
  openJog();
  fireEvent.click(screen.getByRole('button', { name: 'Up 1 m' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalled());
  mockActivity.commandHistory = [{ commandId: 'first', isTerminal: true, outcome: 'completed' }];
  rerender(chooser());
  fireEvent.click(forward());
  await screen.findByText('Aircraft control changed');
  const status = screen.getByRole('status', { name: 'Move status' });
  expect(status).toHaveTextContent('Forward 1 m');
  expect(status).toHaveTextContent('Rejected');
  expect(forward()).toBeEnabled();
});
