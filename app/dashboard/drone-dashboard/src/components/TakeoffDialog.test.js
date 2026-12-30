import { FlightTimingContext } from '../contexts/FlightTimingContext';
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import TakeoffDialog from './TakeoffDialog';
import { useTakeoffOperation } from '../hooks/useTakeoffOperation';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';

jest.mock('../services/gcsApiService', () => ({ fetchGcsResource: jest.fn(), postGcsResource: jest.fn() }));
jest.mock('../utilities/commandLifecycleFeedback', () => ({ submitCommandWithLifecycleFeedback: jest.fn(), trackCommandReceipt: jest.fn() }));
const mockCallbacks = { onStatusUpdate: jest.fn() };
jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => ({ commandLifecycleCallbacks: mockCallbacks }) }));
const command = { mission_type: 10, trigger_time: 0, target_drone_ids: ['1', '2'], takeoff_altitude: 10 };
const mockRefresh = jest.fn();
const mode = (2 << 24) | (4 << 16);
let mockRows, mockReceivedAt, mockLoading;
const ground = { telemetry_available: true, is_armed: false, landed_state: 1, heartbeat_age_ms: 0,
  landed_state_age_ms: 0, coordinated_takeoff_supported: true };
const report = (can_arm, custom_mode = mode) => ({ source: 'px4_events', custom_mode, mode: custom_mode === mode ? 'Takeoff' : 'Hold',
  can_arm, revision: 'a'.repeat(24), expires_at_gcs_ms: Date.now() + 5000 });
jest.mock('./ui/Px4ArmingStatus', () => {
  const actual = jest.requireActual('./ui/Px4ArmingStatus');
  const { default: useClock } = jest.requireActual('../hooks/useObservationClock');
  return { ...actual, usePx4Fleet: () => ({ rows: mockRows, now: useClock(), loading: mockLoading, receivedAt: mockReceivedAt, refresh: mockRefresh }) };
});
const aircraft = [{ hw_id: '1', callsign: 'Scout' }, { hw_id: '2', callsign: 'Wing' }];

test.each([true, false])('only an applicable native PX4 report colors Takeoff (Position verdict %s)', async (positionVerdict) => {
  mockRows['1'].px4_takeoff_arming_report = report(true);
  mockRows['2'].px4_takeoff_arming_report = report(positionVerdict, 50593792);
  await ready();
  expect(screen.getByRole('img', { name: 'PX4 can arm · Takeoff' })).toBeInTheDocument();
  expect(screen.queryByRole('img', { name: /Hold/ })).not.toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});
beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  mockLoading = false;
  mockReceivedAt = Date.now();
  mockRows = { 1: { ...ground }, 2: { ...ground } };
  submitCommandWithLifecycleFeedback.mockResolvedValue({ command_id: 'launch-1', accepted_for_tracking: true });
  trackCommandReceipt.mockImplementation((_command, response) => response);
});
async function ready(props = {}) {
  const view = render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} {...props} />);
  await waitFor(() => expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled());
  return view;
}

test('accepted scope bookkeeping gets the exact submitted targets, not the initiating roster', async()=>{
  const onAccepted=jest.fn();const beforeSubmit=jest.fn();
  await ready({onAccepted,beforeSubmit});
  fireEvent.click(screen.getByRole('checkbox',{name:/Include Wing/}));
  await waitFor(()=>expect(screen.getByRole('button',{name:/^Arm & take off/})).toBeEnabled());
  fireEvent.click(screen.getByRole('button',{name:/^Arm & take off/}));
  await waitFor(()=>expect(onAccepted).toHaveBeenCalledTimes(1));
  expect(beforeSubmit.mock.calls[0][0].target_drone_ids).toEqual(['1']);
  expect(onAccepted.mock.calls[0][0].target_drone_ids).toEqual(['1']);
});

test('a known rejection never tells the workspace that a different scope was accepted',async()=>{
  const onAccepted=jest.fn();
  submitCommandWithLifecycleFeedback.mockRejectedValue({response:{status:409,data:{detail:'Not ready'}}});
  await ready({onAccepted});
  fireEvent.click(screen.getByRole('button',{name:/^Arm & take off/}));
  await screen.findByText('Not ready');
  expect(onAccepted).not.toHaveBeenCalled();
});

test('clicking through a brief observation loss sends one owned preparation; reconnect never resends', async () => {
  let finish;
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const props = { open: true, command, aircraft, onClose: jest.fn() };
  const view = render(<TakeoffDialog {...props} />);
  mockRows = {};
  view.rerender(<TakeoffDialog {...props} />);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  expect(screen.getByRole('status')).toHaveTextContent('Sending');
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  mockReceivedAt = Date.now(); mockRows = { 1: { ...ground }, 2: { ...ground } };
  view.rerender(<TakeoffDialog {...props} />);
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  await act(async () => finish({ command_id: 'launch-1', accepted_for_tracking: true }));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['1', '2']);
});

test('review is read-only and multi-aircraft defaults to the armed barrier', async () => {
  await ready();
  expect(screen.getByRole('radio', { name: 'All armed first' })).toBeChecked();
  expect(screen.getByRole('spinbutton', { name: 'Takeoff height' })).toHaveValue(10);
  expect(screen.getAllByRole('button', { name: /· Ground confirmed$/ })).toHaveLength(2);
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '15' } });
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toEqual(expect.objectContaining({
    target_drone_ids: ['1', '2'], takeoff_altitude: 15, takeoff_mode: 'coordinated', idempotency_key: expect.any(String),
  }));
});

test('blocked aircraft remains visible and prevents group confirmation', async () => {
  mockRows['2'].landed_state = 2;
  render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
  await screen.findByText('Aircraft must be disarmed and on the ground');
  expect(screen.getByText('Wing')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeDisabled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('unavailable ground observations submit through command-bound native preparation', async () => {
  mockRows = {};
  render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
  expect(fetchGcsResource).not.toHaveBeenCalled();
  expect(screen.getAllByRole('button', { name: /· Ground state unavailable$/ })).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({ takeoff_mode: 'coordinated', target_drone_ids: ['1', '2'] });
});

test('Recheck reads shared telemetry and preserves the selected aircraft and height', async () => {
  await ready();
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '17' } });
  fireEvent.click(screen.getByRole('button', { name: 'Recheck' }));
  expect(mockRefresh).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('checkbox', { name: 'Include Wing (H2)' })).toBeChecked();
  expect(screen.getByRole('spinbutton')).toHaveValue(17);
  expect(fetchGcsResource).not.toHaveBeenCalled();
});

test('independent mode is explicit and does not hide a member', async () => {
  await ready();
  fireEvent.click(screen.getByRole('radio', { name: 'Independent' }));
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalled());
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toEqual(expect.objectContaining({ takeoff_mode: 'independent', target_drone_ids: ['1', '2'] }));
});

test('independent launch delegates missing ground observations but preserves current unsafe state', async () => {
  mockRows = { 1: { ...ground } };
  const props = { open: true, command, aircraft, onClose: jest.fn() };
  const view = render(<TakeoffDialog {...props} />);
  fireEvent.click(screen.getByRole('radio', { name: 'Independent' }));
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled();

  mockRows['2'] = { ...ground, landed_state: 2 };
  view.rerender(<TakeoffDialog {...props} />);
  expect(screen.getByText('Aircraft must be disarmed and on the ground')).toBeVisible();
  expect(screen.queryByRole('checkbox', { name: 'Continue with unverified MDS observations' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeDisabled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test.each([true, false])('cached capability cannot change coordinated intent (visible %s)', async (visible) => {
  mockRows['2'] = { ...ground, telemetry_available: visible, coordinated_takeoff_supported: false };
  render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled();
  expect(screen.getByText('Coordinated support unconfirmed')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({
    target_drone_ids: ['1', '2'], takeoff_mode: 'coordinated',
  });
});

test('current airborne evidence takes priority over cached capability', () => {
  mockRows['2'] = { ...ground, landed_state: 2, coordinated_takeoff_supported: false };
  render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
  expect(screen.getByText('Aircraft must be disarmed and on the ground')).toBeVisible();
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeDisabled();
});

test('single-aircraft dialog uses the same height review without the checkbox', async () => {
  await ready({ command: { ...command, target_drone_ids: ['1'] } });
  expect(screen.queryByRole('radio', { name: 'All armed first' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Select all' })).not.toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: 'Include Scout (H1)' })).toBeChecked();
  expect(screen.queryByText('Wing')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalled());
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].takeoff_mode).toBeUndefined();
});

test('closing review sends no command', async () => {
  const onClose = jest.fn();
  await ready({ onClose });
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(onClose).toHaveBeenCalled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('only aircraft use checkboxes and group mode survives a single-aircraft selection', async () => {
  await ready();
  expect(screen.getAllByRole('checkbox')).toHaveLength(2);
  expect(screen.getByRole('group', { name: 'Launch mode' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('radio', { name: 'Independent' }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Include Wing (H2)' }));
  expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  expect(screen.getByText('Single aircraft')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Include Wing (H2)' }));
  expect(screen.getByRole('radio', { name: 'Independent' })).toBeChecked();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('progress reuses the tracked command and Cancel launch is separate from Close', async () => {
  const onClose = jest.fn();
  await ready({ onClose });
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalled());
  const lifecycle = submitCommandWithLifecycleFeedback.mock.calls[0][1];
  await act(async () => lifecycle.onStatusUpdate({ isTerminal: false }, { coordinated_takeoff: {
    phase: 'arming', armed_count: 1, total: 2, targets: { '1': { state: 'armed' }, '2': { state: 'arming' } },
  } }));
  expect(screen.getByText('Arming 1/2')).toBeInTheDocument();
  expect(mockCallbacks.onStatusUpdate).toHaveBeenCalled();
  postGcsResource.mockResolvedValue({ data: { coordinated_takeoff: { phase: 'aborted', reason: 'Cancelled by operator' } } });
  fireEvent.click(screen.getByRole('button', { name: 'Cancel launch' }));
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledWith('/api/v1/commands/launch-1/cancel-launch', {}));
  await screen.findByText('Cancelling', { selector: '.takeoff-review__progress' });
  expect(screen.queryByRole('button', { name: 'Done' })).not.toBeInTheDocument();
  expect(screen.queryByText('Launch cancelled')).not.toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  expect(onClose).not.toHaveBeenCalled();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(onClose).toHaveBeenCalled();
});

test('cancelled cleanup is shown confirmed only from terminal aircraft evidence', async () => {
  await ready();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalled());
  const lifecycle = submitCommandWithLifecycleFeedback.mock.calls[0][1];
  await act(async () => lifecycle.onStatusUpdate({ isTerminal: false }, {
    coordinated_takeoff: { phase: 'aborted' },
    executions: { details: { '1': { action_result: { final_vehicle_state: { armed: false } } } } },
  }));
  expect(screen.getByText('Cancelling', { selector: '.takeoff-review__progress' })).toBeInTheDocument();
  expect(screen.getByText('Disarmed')).toBeInTheDocument();
  expect(screen.getByText('Checking aircraft')).toBeInTheDocument();
  await act(async () => lifecycle.onTrackingComplete({ isTerminal: true, outcome: 'failed' }, {
    coordinated_takeoff: { phase: 'aborted' },
    executions: { details: { '1': { action_result: { final_vehicle_state: { armed: false } } },
      '2': { action_result: { final_vehicle_state: { armed: true, recovery_status: 'disarm_unconfirmed' } } } } },
  }));
  expect(screen.getByText('Check aircraft')).toBeInTheDocument();
  expect(screen.getByText('Recovery unconfirmed')).toBeInTheDocument();
  await act(async () => lifecycle.onTrackingComplete({ isTerminal: true, outcome: 'failed' }, {
    coordinated_takeoff: { phase: 'aborted' },
    executions: { details: Object.fromEntries(['1', '2'].map((id) => [id, { action_result: { final_vehicle_state: { armed: false } } }])) },
  }));
  expect(screen.getByText('Launch cancelled')).toBeInTheDocument();
  expect(screen.getAllByText('Disarmed')).toHaveLength(2);
});

test('reports takeoff never started when both simulators reject it during software update', async () => {
  await ready();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalled());
  const lifecycle = submitCommandWithLifecycleFeedback.mock.calls[0][1];
  const rejection = { delivery_state: 'rejected', error_code: 'E203',
    error_detail: 'Current state: MISSION_EXECUTING, mission: 103 (currently executing)' };
  await act(async () => lifecycle.onTrackingComplete({ isTerminal: true, outcome: 'failed' }, {
    coordinated_takeoff: { phase: 'aborted' }, acks: { details: { '1': rejection, '2': rejection } },
  }));
  expect(screen.getByText('Takeoff not started')).toBeVisible();
  expect(screen.getAllByText('Software update still running')).toHaveLength(2);
  expect(screen.queryByText('Recovery unconfirmed')).not.toBeInTheDocument();
});

test('short native lease does not flicker review; stalled preview still expires', async () => {
  jest.useFakeTimers();
  try {
    mockReceivedAt = Date.now();
    render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
    expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled();
    await act(async () => { jest.advanceTimersByTime(2100); });
    expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled();
    expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
    await act(async () => { jest.advanceTimersByTime(3100); });
    const launch = screen.getByRole('button', { name: /^Arm & take off/ });
    expect(launch).toBeEnabled();
    fireEvent.click(launch);
    await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
    expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('Ready')).not.toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});

test('StrictMode remount still receives progress without duplicate submission', async () => {
  render(<React.StrictMode><TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} /></React.StrictMode>);
  await waitFor(() => expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  await act(async () => submitCommandWithLifecycleFeedback.mock.calls[0][1].onStatusUpdate({}, {
    coordinated_takeoff: { phase: 'arming', armed_count: 1, total: 2 },
  }));
  expect(screen.getByText('Arming 1/2')).toBeInTheDocument();
});

test('uncertain receipt survives close/reopen and is recovered without resubmission', async () => {
  submitCommandWithLifecycleFeedback.mockRejectedValue(Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' }));
  const first = await ready();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await screen.findByRole('button', { name: 'Check command' });
  expect(screen.getAllByText('Unconfirmed')).toHaveLength(2);
  const sent = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  first.unmount();
  fetchGcsResource.mockResolvedValue({ data: { accepted_for_tracking: true, command_id: 'recovered-1' } });
  render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
  expect(screen.queryByRole('radio', { name: 'All armed first' })).not.toBeInTheDocument();
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getAllByRole('listitem')).toHaveLength(2);
  expect(screen.getAllByText('Unconfirmed')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Check command' }));
  expect(screen.queryByText('Unconfirmed')).not.toBeInTheDocument();
  expect(screen.getByText('Checking receipt')).toBeVisible();
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledWith(expect.objectContaining({
    idempotency_key: sent.idempotency_key, takeoff_altitude: 10, takeoff_mode: 'coordinated',
  }), expect.anything(), expect.anything()));
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test('incoming scope is selected by default, without adding aircraft outside that scope', async () => {
  await ready({ command: { ...command, target_drone_ids: ['2'] } });
  expect(screen.getByRole('checkbox', { name: 'Include Wing (H2)' })).toBeChecked();
  expect(screen.queryByText('Scout')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Arm & take off · 1 aircraft' })).toBeEnabled();
});

test('zero group lease preserves the blocked reason; explicit exclusion changes only Takeoff targets', async () => {
  mockRows['2'].landed_state = 2;
  render(<TakeoffDialog open command={{ ...command, takeoff_mode: 'coordinated', uiMeta: { targetLabel: 'Cluster 1' } }} aircraft={aircraft} onClose={jest.fn()} />);
  await screen.findByText('Aircraft must be disarmed and on the ground');
  expect(screen.getByRole('checkbox', { name: 'Include Wing (H2)' })).toBeChecked();
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Include Wing (H2)' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Arm & take off · 1 aircraft' })).toBeEnabled());
  expect(screen.getAllByRole('listitem')[1]).toHaveClass('takeoff-review__aircraft--excluded');
  expect(screen.getByText('Not included')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Select all' })).toBeEnabled();
  expect(fetchGcsResource).not.toHaveBeenCalled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  const sent = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  expect(sent.target_drone_ids).toEqual(['1']);
  expect(sent.takeoff_mode).toBeUndefined();
  expect(sent.uiMeta.targetLabel).toBe('1 aircraft');
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getByRole('listitem')).toHaveTextContent('Scout');
});

test('select all supports none and restore, with no launch or empty readiness request', async () => {
  await ready();
  const calls = fetchGcsResource.mock.calls.length;
  fireEvent.click(screen.getByRole('button', { name: 'Clear' }));
  expect(screen.getByText('0 of 2')).toBeInTheDocument();
  expect(screen.getAllByText('Not included')).toHaveLength(2);
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeDisabled();
  expect(fetchGcsResource).toHaveBeenCalledTimes(calls);
  fireEvent.click(screen.getByRole('button', { name: 'Select all' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Arm & take off · 2 aircraft' })).toBeEnabled());
  expect(screen.getByRole('radio', { name: 'All armed first' })).toBeChecked();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('selection freezes before asynchronous preparation finishes', async () => {
  let finish;
  await ready({ beforeSubmit: () => new Promise((resolve) => { finish = resolve; }) });
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getAllByRole('listitem')).toHaveLength(2);
  expect(screen.queryByRole('button', { name: 'Select all' })).not.toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  await act(async () => finish());
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['1', '2']);
});

test('uncertain subset survives close/reopen with exactly the reviewed payload and no resubmit', async () => {
  submitCommandWithLifecycleFeedback.mockRejectedValue(Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' }));
  const first = await ready();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Include Wing (H2)' }));
  await waitFor(() => expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await screen.findByRole('button', { name: 'Check command' });
  expect(screen.getByText('Unconfirmed')).toBeVisible();
  expect(screen.getByRole('listitem')).toHaveTextContent('Scout');
  const sent = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  first.unmount();
  fetchGcsResource.mockResolvedValue({ data: { command_id: 'recovered-1', accepted_for_tracking: true } });
  render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  expect(screen.getByRole('listitem')).toHaveTextContent('Scout');
  fireEvent.click(screen.getByRole('button', { name: 'Check command' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledWith(sent, expect.anything(), expect.anything()));
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test('after a definite rejection an edited selection gets a new identity and ambiguous recovery uses that identity', async () => {
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Review required' } } })
    .mockRejectedValueOnce(Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' }));
  await ready();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await screen.findByText('Review required');
  fireEvent.click(screen.getByRole('checkbox', { name: 'Include Wing (H2)' }));
  await waitFor(() => expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await screen.findByRole('button', { name: 'Check command' });
  const first = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  const second = submitCommandWithLifecycleFeedback.mock.calls[1][0];
  expect(second.idempotency_key).not.toBe(first.idempotency_key);
  expect(second.target_drone_ids).toEqual(['1']);
  fetchGcsResource.mockResolvedValue({ data: { command_id: 'recovered-2', accepted_for_tracking: true } });
  fireEvent.click(screen.getByRole('button', { name: 'Check command' }));
  await waitFor(() => expect(fetchGcsResource).toHaveBeenLastCalledWith('/api/v1/commands/lookup', {
    params: { idempotency_key: second.idempotency_key },
  }));
  expect(trackCommandReceipt).toHaveBeenCalledWith(second, expect.anything(), expect.anything());
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2);
});

test('a missing native report stays in Details without a caution badge', async () => {
  await ready();
  fireEvent.click(screen.getByRole('button', { name: 'PX4 report for Scout' }));
  expect(await screen.findByText('PX4 report unavailable')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /Caution/ })).not.toBeInTheDocument();
});

test('opening a different PX4 report preserves targets and replaces the expanded report', async () => {
  mockRows['1'].px4_takeoff_arming_report = report(false);
  mockRows['2'].px4_takeoff_arming_report = report(true);
  fetchGcsResource.mockResolvedValue({ data: { revision: 'a'.repeat(24), mode_problems: [] } });
  await ready();
  const scout = screen.getByRole('button', { name: 'PX4 report for Scout' });
  const wing = screen.getByRole('button', { name: 'PX4 report for Wing' });
  fireEvent.click(scout);
  const reportRegion = screen.getByRole('region', { name: 'PX4 report for Scout' });
  expect(scout).toHaveAttribute('aria-controls', reportRegion.id);
  expect(within(reportRegion).getByText('PX4 cannot arm · Takeoff')).toBeVisible();
  await waitFor(() => expect(within(reportRegion).queryByRole('status')).not.toBeInTheDocument());

  fireEvent.click(wing);
  expect(scout).toHaveAttribute('aria-expanded', 'false');
  expect(wing).toHaveAttribute('aria-expanded', 'true');
  expect(screen.getAllByRole('region', { name: /^PX4 report for/ })).toHaveLength(1);
  const wingRegion = screen.getByRole('region', { name: 'PX4 report for Wing' });
  expect(within(wingRegion).getByText('PX4 can arm · Takeoff')).toBeVisible();
  await waitFor(() => expect(within(wingRegion).queryByRole('status')).not.toBeInTheDocument());
  expect(screen.getAllByRole('checkbox', { checked: true })).toHaveLength(2);
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('an explicit native red verdict is shown independently of aircraft admission', async () => {
  mockRows['1'].px4_takeoff_arming_report = report(false);
  await ready();
  expect(screen.getByRole('img', { name: 'PX4 cannot arm · Takeoff' })).toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: 'Include Scout (H1)' })).toBeChecked();
});

test('the native badge survives missed updates and disappears on its original deadline', async () => {
  jest.useFakeTimers();
  try {
    mockReceivedAt = Date.now();
    mockRows['1'].px4_takeoff_arming_report = report(false);
    await ready();
    expect(screen.getByRole('img', { name: 'PX4 cannot arm · Takeoff' })).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(4200); });
    expect(screen.getByRole('img', { name: 'PX4 cannot arm · Takeoff' })).toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1000); });
    expect(screen.queryByRole('img', { name: 'PX4 cannot arm · Takeoff' })).not.toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});

test('an unanswered initial ground check becomes unavailable while leaving the review in place', () => {
  jest.useFakeTimers();
  try {
    mockLoading = true;
    mockRows = {};
    render(<TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />);
    expect(screen.getAllByRole('button', { name: /· Checking$/ })).toHaveLength(2);
    act(() => jest.advanceTimersByTime(2100));
    expect(screen.getAllByRole('button', { name: /· Ground state unavailable$/ })).toHaveLength(2);
    expect(screen.getByRole('spinbutton', { name: 'Takeoff height' })).toHaveValue(10);
    expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled();
  } finally { jest.useRealTimers(); }
});

test('a released group with mixed outcomes reports a partial launch', async () => {
  await ready();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  const lifecycle = submitCommandWithLifecycleFeedback.mock.calls[0][1];
  await act(async () => lifecycle.onTrackingComplete({ isTerminal: true, outcome: 'partial' }, {
    coordinated_takeoff: { phase: 'aborted', release_at_unix_ms: Date.now(),
      reason: 'Takeoff aborted before coordinated release.',
      targets: { '1': { state: 'airborne' }, '2': { state: 'failed' } } },
  }));
  expect(screen.getByText('Partial launch')).toBeVisible();
  expect(screen.getByText('Airborne reported')).toBeVisible();
  expect(screen.getByText('Recovery unconfirmed')).toBeVisible();
  expect(screen.queryByText('Launch cancelled')).not.toBeInTheDocument();
});

function SwarmTakeoff({ contextKey = 'swarm', monitors = [], members = aircraft, beforeSubmit, onAccepted }) {
  const operation = useTakeoffOperation({ contextKey, commandMonitors: monitors, members, receivedAtMs: Date.now(), onAccepted });
  const [review, setReview] = React.useState(true);
  return <>
    <button type="button" onClick={operation.supersede}>Hold all</button>
    {operation.progress}
    <TakeoffDialog open={review && !operation.progress} operation={operation} command={command}
      aircraft={aircraft} beforeSubmit={beforeSubmit} onAccepted={onAccepted}
      onClose={() => setReview(false)} onSubmitted={() => setReview(false)} />
  </>;
}

test.each(['Hold', 'scope', 'unmount'])('delayed preparation cannot post after %s or leave a receipt behind', async event => {
  let release;
  const beforeSubmit = () => new Promise(resolve => { release = resolve; });
  const view = render(<SwarmTakeoff beforeSubmit={beforeSubmit} />);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent('Checking');
  expect(sessionStorage).toHaveLength(0);
  if (event === 'Hold') fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  if (event === 'scope') view.rerender(<SwarmTakeoff contextKey="other" />);
  if (event === 'unmount') view.unmount();
  await act(async () => release());
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  expect(sessionStorage).toHaveLength(0);
});

test('accepted launch restores shared command progress and Cancel launch after remount', async () => {
  const accepted = jest.fn();
  const view = render(<SwarmTakeoff onAccepted={accepted} />);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(accepted).toHaveBeenCalledTimes(1));
  view.unmount();
  const shared = { commandId: 'launch-1', coordinatedTakeoff: { phase: 'arming', armed_count: 1 }, isTerminal: false };
  const { rerender } = render(<SwarmTakeoff monitors={[shared]} />);
  expect(screen.getByRole('status')).toHaveTextContent('Arming 1/2');
  expect(screen.getByRole('button', { name: 'Cancel launch' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
  rerender(<SwarmTakeoff monitors={[{ ...shared, isTerminal: true, outcome: 'completed' }]} />);
  expect(screen.queryByRole('region', { name: 'Takeoff progress' })).not.toBeInTheDocument();
  expect(sessionStorage).toHaveLength(0);
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test('failure takes priority over an earlier release or airborne phase', async () => {
  await ready();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  const lifecycle = submitCommandWithLifecycleFeedback.mock.calls[0][1];
  act(() => lifecycle.onTrackingComplete({ isTerminal: true, outcome: 'failed' }, {
    coordinated_takeoff: { phase: 'airborne' },
  }));
  expect(screen.getByRole('status')).toHaveTextContent('Check aircraft');
  expect(screen.queryByText('Airborne')).not.toBeInTheDocument();
});

test('independent flight displays measured relative altitude and actual progress without coordinator data', async () => {
  const members = [5.2, 6.3].map((relative_altitude_m, i) => ({ hw_id: String(i + 1), available: true, armed: true,
    landed_state: 3, landed_state_age_ms: 10, global_position_age_ms: 10, relative_altitude_m }));
  const accepted = jest.fn();
  render(<SwarmTakeoff members={members} onAccepted={accepted} />);
  fireEvent.click(screen.getByRole('radio', { name: 'Independent' }));
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(accepted).toHaveBeenCalledTimes(1));
  expect(screen.getByRole('status')).toHaveTextContent('Climbing');
  expect(screen.getByText('5.2 / 10 m')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Cancel launch' })).not.toBeInTheDocument();
});

test('a late launch response after Hold never changes the reviewed selection', async () => {
  let finish;
  const accepted = jest.fn();
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  render(<SwarmTakeoff onAccepted={accepted} />);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await act(async () => finish({ command_id: 'old', accepted_for_tracking: true }));
  expect(accepted).not.toHaveBeenCalled();
  expect(screen.queryByRole('region', { name: 'Takeoff progress' })).not.toBeInTheDocument();
  expect(sessionStorage).toHaveLength(0);
});

test('a recovered receipt with different targets never owns the requested operation', async () => {
  const accepted = jest.fn();
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce({ code: 'ERR_NETWORK' });
  fetchGcsResource.mockResolvedValueOnce({ data: { command_id: 'foreign', accepted_for_tracking: true,
    target_drones: ['1', '3'], mission_type: 10 } });
  render(<SwarmTakeoff onAccepted={accepted} />);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Check command' }));
  await screen.findByText('Receipt still unavailable.');
  expect(accepted).not.toHaveBeenCalled();
  expect(trackCommandReceipt).not.toHaveBeenCalled();
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test('release racing Cancel removes Cancel and keeps Hold available', async () => {
  const accepted = jest.fn();
  postGcsResource.mockRejectedValueOnce({ response: { status: 409 } });
  render(<SwarmTakeoff onAccepted={accepted} />);
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  fireEvent.click(await screen.findByRole('button', { name: 'Cancel launch' }));
  await screen.findByText(/Takeoff already released/);
  expect(screen.queryByRole('button', { name: 'Cancel launch' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
});

test('stalled progress offers a status check and leaves aircraft recovery accessible', async () => {
  jest.useFakeTimers();
  try {
    const accepted = jest.fn();
    render(<SwarmTakeoff onAccepted={accepted} />);
    fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
    await waitFor(() => expect(accepted).toHaveBeenCalledTimes(1));
    act(() => jest.advanceTimersByTime(17000));
    expect(screen.getByRole('status')).toHaveTextContent('Takeoff unconfirmed');
    expect(screen.getByRole('button', { name: 'Check command' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
    expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  } finally { jest.useRealTimers(); }
});

test('takeoff shows a reported zero and emergency warning without sending a command', async () => {
  mockRows['1'] = { ...ground, battery_remaining_percent: 0, battery_voltage: 13.2,
    battery_charge_state: 4, battery_age_ms: 1000 };
  await ready();
  expect(screen.getByRole('button', { name: /Scout battery: 0% · 13.2V/ })).toBeVisible();
  expect(screen.getByText('Battery: Emergency')).toBeVisible();
  expect(screen.getByRole('button', { name: /Wing battery: N\/A/ })).toBeVisible();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('opening a group review freezes its timing default, with a one-flight override', async () => {
  const panel = timing => <FlightTimingContext.Provider value={{ takeoff_timing: timing }}>
    <TakeoffDialog open command={command} aircraft={aircraft} onClose={jest.fn()} />
  </FlightTimingContext.Provider>;
  const view = render(panel('best_effort'));
  const timing = screen.getByRole('combobox', { name: 'Takeoff timing' });
  expect(timing).toHaveValue('best_effort');
  view.rerender(panel('independent'));
  expect(timing).toHaveValue('best_effort');
  fireEvent.change(timing, { target: { value: 'coordinated' } });
  expect(timing).toHaveValue('coordinated');
  fireEvent.click(screen.getByRole('radio', { name: 'Independent' }));
  expect(screen.queryByRole('combobox', { name: 'Takeoff timing' })).toBeNull();
  fireEvent.click(screen.getByRole('radio', { name: 'All armed first' }));
  const restored = screen.getByRole('combobox', { name: 'Takeoff timing' });
  expect(restored).toHaveValue('coordinated');
  fireEvent.change(restored, { target: { value: 'best_effort' } });
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].takeoff_mode).toBe('best_effort');
});
