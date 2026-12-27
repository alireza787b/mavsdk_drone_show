import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import SwarmJog from './SwarmJog';
import { submitCommandWithLifecycleFeedback } from '../utilities/commandLifecycleFeedback';

const mockActivity = {};
jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => mockActivity }));
jest.mock('../utilities/commandLifecycleFeedback', () => ({ submitCommandWithLifecycleFeedback: jest.fn() }));
jest.mock('./PrecisionMoveDialog', () => ({ onSubmit, targetHwId, displacementM }) =>
  <><output>{displacementM}</output>
  <button onClick={() => onSubmit({ mission_type: 112 }, { closeOnSuccess: false })}>Move D{targetHwId}</button></>);

test('Jog shows measured displacement only with fresh positions, separately from acceptance', async () => {
  const chooser = (latitude, age) => <SwarmJog context="move" open targets={['1']} sampleAgeMs={age}
    members={[{ hw_id: '1', follow: '0', available: true, armed: true, landed_state: 2,
      position_lat: latitude, position_long: 9, global_position_valid: true, global_position_age_ms: 100 }]}
    onClose={jest.fn()} onHoldAll={jest.fn()} />;
  submitCommandWithLifecycleFeedback.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'jog' });
  const { rerender } = render(chooser(47, 0));
  fireEvent.click(await screen.findByRole('button', { name: 'Open Jog' }));
  fireEvent.click(screen.getByText('Move D1'));
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('0'));
  rerender(chooser(47.000009, 300));
  expect(Number(screen.getByRole('status').textContent)).toBeCloseTo(1, 2);
  rerender(chooser(47.000009, 4900));
  expect(screen.getByRole('status')).toBeEmptyDOMElement();
  submitCommandWithLifecycleFeedback.mockClear();
});

test('one follower must confirm its own Hold before Jog and stays independent after a move', async () => {
  const d2 = { hw_id: '2', follow: '1', available: true, armed: true, landed_state: 2, smart_swarm_active: true };
  const chooser = (props, open = true) => <SwarmJog context="test" open={open} targets={['1', '2']} members={[{ ...d2, hw_id: '1', follow: '0' }, { ...d2, ...props }]}
    onClose={jest.fn()} onHoldAll={jest.fn()} />;
  submitCommandWithLifecycleFeedback.mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'hold' })
    .mockResolvedValueOnce({ accepted_for_tracking: true, command_id: 'move' });
  const { rerender } = render(chooser());
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
  fireEvent.click(screen.getByRole('button', { name: /Stop following/ }));
  expect(await screen.findByText('Waiting for Hold')).toBeDisabled();
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({ mission_type: 102, target_drone_ids: ['2'] });
  const held = { smart_swarm_active: false, flight_mode: 0x03040000, last_control_command_id: 'hold' };
  rerender(chooser(held, false));
  rerender(chooser(held));
  fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
  expect(screen.getByText('Waiting for Hold')).toBeDisabled();
  expect(screen.queryByText('Move D2')).toBeNull();
  mockActivity.commandHistory = [{ commandId: 'hold', isTerminal: true, executionDetails: {
    2: { action_result: { success: true, final_vehicle_state: { outcome: 'held' } } },
  } }];
  rerender(chooser({ ...held, last_control_command_id: 'other' }));
  expect(screen.queryByText('Move D2')).toBeNull();
  rerender(chooser(held));
  fireEvent.click(await screen.findByRole('button', { name: 'Open Jog' }));
  fireEvent.click(await screen.findByText('Move D2'));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  expect(submitCommandWithLifecycleFeedback.mock.calls[1][0]).toMatchObject({ mission_type: 112, target_drone_ids: ['2'] });
  rerender(chooser({ ...held, last_control_command_id: 'move' }));
  expect(screen.getByText('Move D2')).toBeEnabled();
  rerender(chooser({ available: false }));
  expect(screen.queryByText('Move D2')).toBeNull();
});
