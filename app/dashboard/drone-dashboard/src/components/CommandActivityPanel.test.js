import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

import CommandActivityPanel from './CommandActivityPanel';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { sendDroneCommand } from '../services/droneApiService';
import { fetchGcsResource } from '../services/gcsApiService';
import {
  buildLifecycleSnapshotFromStatus,
  submitCommandWithLifecycleFeedback,
} from '../utilities/commandLifecycleFeedback';

jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: jest.fn() }));
jest.mock('../services/droneApiService', () => ({
  sendDroneCommand: jest.fn(),
}));
jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'),
  fetchGcsResource: jest.fn(),
}));
jest.mock('../utilities/commandLifecycleFeedback', () => ({
  ...jest.requireActual('../utilities/commandLifecycleFeedback'),
  submitCommandWithLifecycleFeedback: jest.fn(),
}));

const dismiss = jest.fn();
const snapshot = (status = {}) => buildLifecycleSnapshotFromStatus({
  command_id: 'command-1', mission_name: 'Drone Show', mission_type: 1,
  target_drones: ['1', '2'], phase: 'in_progress', updated_at: 1234,
  progress: { stage: 'executing', label: 'Running', message: 'Aircraft executing' },
  ...status,
});
const provide = (monitors) => useCommandActivity.mockReturnValue({
  commandMonitors: monitors, newResults: monitors.filter(row => row.isTerminal), clearResults: dismiss,
});
const openActivity = () => fireEvent.click(screen.getByRole('button', { name: /^Activity/ }));
const commandRows = () => within(screen.getByRole('list', { name: 'Recent command activity' })).getAllByRole('heading', { level: 3 });
const commandItem = index => within(screen.getByRole('list', { name: 'Recent command activity' })).getAllByRole('listitem')[index];
const disclosure = (index = 0) => within(commandRows()[index]).getByRole('button');
const renderPanel = () => render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <CommandActivityPanel />
</MemoryRouter>);

beforeEach(() => {
  jest.clearAllMocks();
  provide([]);
});

test('Activity keeps the page in place and releases the scroll lock when closed', () => {
  renderPanel();
  const before = document.body.style.overflow;
  openActivity();
  expect(document.body.style.overflow).toBe('hidden');
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(document.body.style.overflow).toBe(before);
});

test('an open receipt keeps its details and keyboard focus when its stage changes', () => {
  provide([snapshot()]);
  const view = renderPanel();
  openActivity();
  const summary = disclosure();
  fireEvent.click(summary);
  summary.focus();

  provide([snapshot({ phase: 'terminal', outcome: 'completed' })]);
  view.rerender(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <CommandActivityPanel />
  </MemoryRouter>);
  expect(disclosure()).toBe(summary);
  expect(summary).toHaveAttribute('aria-expanded', 'true');
  expect(summary).toHaveFocus();
});


test('empty activity remains available without polling or creating commands', () => {
  renderPanel();

  expect(screen.queryByText('No commands recorded')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveAttribute('aria-expanded', 'false');
  openActivity();
  expect(screen.getByText('No current commands.')).toBeVisible();
  expect(fetchGcsResource).not.toHaveBeenCalled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('renders actual recovered snapshot fields and only allows terminal dismissal', () => {
  provide([snapshot(), snapshot({ command_id: 'finished', mission_name: 'Land', mission_type: 101,
    phase: 'terminal', outcome: 'completed', progress: { stage: 'completed', label: 'Completed' } })]);
  renderPanel();
  openActivity();

  expect(disclosure()).toHaveTextContent('Drone Show');
  expect(screen.getByText('Running')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Clear Drone Show' })).not.toBeInTheDocument();
  fireEvent.click(disclosure(1));
  fireEvent.click(screen.getByRole('button', { name: 'Clear Land' }));
  expect(dismiss).toHaveBeenCalledWith([expect.objectContaining({ commandId: 'finished' })]);
  expect(screen.queryByRole('button', { name: 'Cancel Land' })).not.toBeInTheDocument();
});

test('partial outcomes and bounded per-aircraft reasons remain visible', () => {
  provide([snapshot({ phase: 'terminal', outcome: 'partial',
    executions: { expected: 2, succeeded: 1, failed: 1, details: {
      '1': { success: true, outcome: 'completed' },
      '2': { success: false, outcome: 'failed', error: 'Flight controller rejected launch' },
    } },
  })]);
  renderPanel();

  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent('Partial result');
  expect(screen.getByText('1 needs review')).toBeInTheDocument();
  openActivity();
  expect(commandItem(0)).toHaveTextContent('Partial result');
  expect(commandItem(0)).toHaveClass('command-activity__item--warning');
  expect(disclosure()).toHaveTextContent('1 affected');
  fireEvent.click(disclosure());
  expect(screen.getByText('Drone 2 · Execution: Flight controller rejected launch')).toBeVisible();
  expect(screen.getByText('Targets: H1, H2')).toBeVisible();
});

test.each(['timeout', 'unavailable'])('tracking issue %s stays highlighted when collapsed', (trackingIssue) => {
  provide([{ ...snapshot(), trackingIssue }]);
  renderPanel();

  expect(screen.getByText('1 needs review')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent(
    trackingIssue === 'timeout' ? 'Outcome unconfirmed' : 'Tracking unavailable'
  );
});

test('terminal timeouts are uncertain, while supersession is informational', () => {
  provide([snapshot({ phase: 'terminal', outcome: 'timeout' }), snapshot({ command_id: 'replaced',
    mission_name: 'Hold', phase: 'terminal', outcome: 'superseded' })]);
  renderPanel();
  openActivity();

  expect(commandItem(0)).toHaveTextContent('Outcome unconfirmed');
  expect(commandItem(0)).toHaveClass('command-activity__item--warning');
  expect(commandItem(1)).toHaveTextContent('Replaced');
  expect(commandItem(1)).toHaveClass('command-activity__item--neutral');
  expect(screen.getByText('1 needs review')).toBeInTheDocument();
});

test('disclosure never renders more than eight distinct command rows', () => {
  const monitors = Array.from({ length: 10 }, (_, index) => snapshot({ command_id: `cmd-${index}` }));
  provide([monitors[0], ...monitors]);
  renderPanel();
  openActivity();

  expect(screen.getAllByRole('heading', { level: 3 })).toHaveLength(8);
  expect(screen.getByText('10 commands active')).toBeInTheDocument();
});

test('unknown target counts remain unknown without exposing flight actions', () => {
  provide([snapshot({ target_drones: [] })]);
  renderPanel();
  openActivity();

  expect(disclosure()).toHaveTextContent('Targets not reported');
  expect(screen.queryByRole('button', { name: 'Cancel Drone Show' })).not.toBeInTheDocument();
});

test.each([
  [1, '/drone-show'], [2, '/swarm-design'], [3, '/custom-show'],
  [4, '/swarm-trajectory'], [5, '/quickscout'],
])('mission %i links its owning workspace without dispatch or receipt requests', (missionType, route) => {
  provide([snapshot({ mission_type: missionType })]);
  renderPanel();
  openActivity();

  fireEvent.click(disclosure());
  const link = screen.getByRole('link', { name: /^Open mission workspace/ });
  expect(link).toHaveAttribute('href', route);
  fireEvent.click(link);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /cancel|recover|stop/i })).not.toBeInTheDocument();
  expect(fetchGcsResource).not.toHaveBeenCalled();
  expect(sendDroneCommand).not.toHaveBeenCalled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test.each([0, 10, 101, 102, 104, 105, 112, 999])(
  'action or unknown type %i links fleet controls without guessing an originating mission', (missionType) => {
    provide([snapshot({ mission_type: missionType })]);
    renderPanel();
    openActivity();

    fireEvent.click(disclosure());
    expect(screen.getByRole('link', { name: /^Open fleet controls/ })).toHaveAttribute('href', '/');
    expect(screen.queryByRole('link', { name: /^Open mission workspace/ })).not.toBeInTheDocument();
    expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  }
);

test('mission links remain available for failed and uncertain terminal outcomes', () => {
  provide([snapshot({ mission_type: 3, phase: 'terminal', outcome: 'timeout' })]);
  renderPanel();
  openActivity();

  fireEvent.click(disclosure());
  expect(screen.getByRole('link', { name: /^Open mission workspace/ })).toHaveAttribute('href', '/custom-show');
  expect(screen.getByRole('button', { name: 'Clear Drone Show' })).toBeInTheDocument();
});

test('an inspected command keeps its disclosure and focus across progress updates', () => {
  provide([snapshot()]);
  const view = renderPanel();
  openActivity();
  const summary = disclosure();
  fireEvent.click(summary);
  summary.focus();
  provide([snapshot({ progress: { stage: 'executing', label: 'Updated', message: 'Progress updated' } })]);
  view.rerender(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><CommandActivityPanel /></MemoryRouter>);
  expect(disclosure()).toBe(summary);
  expect(summary).toHaveFocus();
  expect(screen.getByText('command-1')).not.toBeVisible();
  expect(screen.getByText('Progress updated')).toBeVisible();
});


test('newer request attribution names only its exact target without implying delivery', () => {
  provide([snapshot({ target_drones: ['1', '3'], superseded_by: { '3': 'new-land-intent', '4': 'unrelated-intent' } })]);
  renderPanel(); openActivity();
  fireEvent.click(disclosure());
  expect(screen.getByText(/^H3 · Newer request/)).toHaveTextContent('delivery unconfirmed by this record');
  expect(screen.getByText('new-land-intent')).not.toBeVisible();
  expect(screen.queryByText('unrelated-intent')).not.toBeInTheDocument();
  expect(sendDroneCommand).not.toHaveBeenCalled();
});

test('active progress leads over a new partial result, stale readback is explicit and older failures stay in History', () => {
  const running = snapshot({ progress: { stage: 'executing', label: 'Executing', completed: 1 } });
  const result = snapshot({ command_id: 'partial', mission_name: 'Land', phase: 'terminal', outcome: 'partial' });
  const earlier = snapshot({ command_id: 'old', mission_name: 'Hold', phase: 'terminal', outcome: 'failed' });
  const value = { commandMonitors: [earlier, running, result], commandHistory: [result, earlier],
    newResults: [result], clearResults: dismiss, activeObservation: { receivedAtMs: Date.now() } };
  useCommandActivity.mockReturnValue(value);
  const view = renderPanel();
  const button = screen.getByRole('button', { name: /^Activity/ });
  expect(button).toHaveTextContent('Executing · 1/2');
  expect(button).toHaveTextContent('1 needs review');
  useCommandActivity.mockReturnValue({ ...value, activeObservation: { receivedAtMs: Date.now() - 15000 } });
  view.rerender(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><CommandActivityPanel /></MemoryRouter>);
  expect(button).toHaveTextContent('Status unavailable');
  openActivity();
  expect(screen.queryByText('Failed')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'History · 1' }));
  expect(screen.getByText('Failed')).toBeVisible();
  expect(sendDroneCommand).not.toHaveBeenCalled();
});

test('activity keeps one receipt open and restores focus without acknowledging on Close, Escape or backdrop', () => {
  provide([snapshot(), snapshot({ command_id: 'other', mission_name: 'Land', mission_type: 101, phase: 'terminal', outcome: 'failed',
    error_summary: 'Request rejected' })]);
  renderPanel();
  const opener = screen.getByRole('button', { name: /^Activity/ });
  opener.focus();
  openActivity();
  expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus();
  expect(screen.getByText('Request rejected')).toBeVisible();
  expect(screen.queryByRole('link')).not.toBeInTheDocument();
  fireEvent.click(disclosure());
  expect(screen.getByText('command-1')).not.toBeVisible();
  fireEvent.click(disclosure(1));
  expect(disclosure()).toHaveAttribute('aria-expanded', 'false');
  expect(screen.queryByText('command-1')).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('Command details'));
  expect(screen.getByText('other')).toBeVisible();
  expect(screen.getAllByRole('link')).toHaveLength(1);
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(opener).toHaveFocus();
  openActivity();
  expect(disclosure(1)).toHaveAttribute('aria-expanded', 'false');
  fireEvent(screen.getByRole('dialog'), new Event('cancel', { bubbles: true, cancelable: true }));
  expect(opener).toHaveFocus();
  openActivity();
  fireEvent.click(screen.getByRole('dialog'));
  expect(opener).toHaveFocus();
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(dismiss).not.toHaveBeenCalled();
  expect(sendDroneCommand).not.toHaveBeenCalled();
});

test('Smart Swarm owns normal live progress while Activity retains the command details', () => {
  provide([{ ...snapshot({ mission_type: 2, mission_name: 'Smart Swarm' }), originPath: '/swarm-design' }]);
  render(<MemoryRouter initialEntries={['/swarm-design']} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <CommandActivityPanel />
  </MemoryRouter>);
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent('1 command active');
  expect(screen.queryByText(/Running/)).not.toBeInTheDocument();
  openActivity();
  expect(disclosure()).toHaveTextContent('Running');
});

test('a replaced follower with incomplete release proof names the aircraft and retains the failure', () => {
  const row = snapshot({ mission_type: 2, mission_name: 'Smart Swarm', phase: 'terminal', outcome: 'failed',
    executions: { expected: 2, failed: 1, details: {
      1: { outcome: 'superseded' },
      2: { outcome: 'failed', control_release: {
        kind: 'control_release', producers_stopped: true, hold_accepted: false, external_control_preserved: false,
      } },
    } },
  });
  provide([row]);
  renderPanel();
  expect(row.outcome).toBe('failed');
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent('Release unconfirmed · H2');
  expect(screen.getByText('1 needs review')).toBeInTheDocument();
});

test.each([
  ['completed', ['1', '2'], 'Followed by Land'],
  ['completed', ['1'], 'Replaced'],
  ['failed', ['1', '2'], 'Replaced'],
])('history identifies the actual completed successor only for covered targets (%s, %j)', (outcome, targets, label) => {
  const prior = snapshot({ mission_name: 'Smart Swarm', mission_type: 2, phase: 'terminal', outcome: 'superseded',
    superseded_by: { 1: 'next', 2: 'next' } });
  const next = snapshot({ command_id: 'next', mission_name: 'Land', phase: 'terminal', outcome, target_drones: targets });
  useCommandActivity.mockReturnValue({ commandMonitors: [], commandHistory: [next, prior], newResults: [] });
  renderPanel(); openActivity();
  fireEvent.click(screen.getByText(/History · 2/));
  expect(disclosure(1)).toHaveTextContent(label);
  fireEvent.click(disclosure(1));
  expect(screen.queryAllByText(/delivery unconfirmed/)).toHaveLength(label === 'Replaced' ? 1 : 0);
  expect(screen.queryAllByText('Land completed for all 2 aircraft.')).toHaveLength(label === 'Replaced' ? 0 : 1);
});

test('a failed attempt stays reviewable after a later confirmed landing without reporting the landing as failed', () => {
  const prior = snapshot({ mission_name: 'Smart Swarm', mission_type: 2, phase: 'terminal', outcome: 'failed',
    superseded_by: { 1: 'landing', 2: 'landing' }, error_summary: 'Legacy stdout (diagnostic only)',
    executions: { details: { 1: { success: false, outcome: 'superseded' }, 2: { success: false, outcome: 'failed' } } } });
  const land = snapshot({ command_id: 'landing', mission_name: 'Land', phase: 'terminal', outcome: 'completed' });
  useCommandActivity.mockReturnValue({ commandMonitors: [], commandHistory: [land, prior], newResults: [prior] });
  renderPanel();
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent('Earlier Smart Swarm failed · Land complete');
  openActivity();
  expect(screen.getByText('Review · 1')).toBeVisible();
  fireEvent.click(disclosure());
  expect(screen.getByText('Earlier failure · H2')).toBeVisible();
  expect(screen.getByText('Land completed for all 2 aircraft.')).toBeVisible();
  expect(screen.getByText(/Legacy stdout/)).not.toBeVisible();
  fireEvent.click(screen.getByText('Original report'));
  expect(screen.getByText(/Legacy stdout/)).toBeVisible();
  expect(screen.queryByText(/delivery unconfirmed/)).not.toBeInTheDocument();
});

test('active failures show the affected aircraft, keeping diagnostic output out of the main message', () => {
  const raw = 'Legacy stdout (diagnostic only): INFO session_start';
  const record = snapshot({ mission_name: 'Smart Swarm', mission_type: 2,
    executions: { details: { 2: { success: false, outcome: 'failed', error: raw } } } });
  provide([{ ...record, targetIssues: [{ droneId: '2', stageLabel: 'Execution', reason: raw },
    { droneId: '1', stageLabel: 'Execution', reason: 'PX4 rejected the request' }] }]);
  renderPanel(); openActivity();
  fireEvent.click(disclosure());
  expect(screen.getByText('H2 · Execution failed')).toBeVisible();
  expect(screen.getByText(/PX4 rejected/)).toBeVisible();
  expect(screen.getByText(/Legacy stdout/)).not.toBeVisible();
  fireEvent.click(screen.getByText('H2 · Execution failed'));
  expect(screen.getByText(/Legacy stdout/)).toBeVisible();
});

test.each([
  [['1', '2'], 'Hold Position complete · Earlier release unconfirmed · H2'],
  [['1'], 'Release unconfirmed · H2'],
])('release evidence stays visible when a later Hold completed for %j', (targets, status) => {
  const prior = snapshot({ mission_name: 'Smart Swarm', mission_type: 2, phase: 'terminal', outcome: 'failed',
    superseded_by: { 1: 'hold', 2: 'hold' },
    executions: { details: { 1: { outcome: 'superseded' }, 2: { outcome: 'failed', control_release: {
      kind: 'control_release', producers_stopped: true, hold_accepted: false, external_control_preserved: false,
    } } } } });
  const held = snapshot({ command_id: 'hold', mission_name: 'Hold Position', mission_type: 102,
    target_drones: targets, phase: 'terminal', outcome: 'completed' });
  useCommandActivity.mockReturnValue({ commandMonitors: [], commandHistory: [held, prior], newResults: [prior] });
  renderPanel();
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent(status);
  expect(screen.getByText('1 needs review')).toBeVisible();
  openActivity();
  expect(disclosure()).toHaveTextContent('Release unconfirmed · H2');
  fireEvent.click(disclosure());
  expect(screen.queryAllByText('Hold Position completed for all 2 aircraft.')).toHaveLength(targets.length === 2 ? 1 : 0);
});


test('confirmed Swarm Return explains the earlier mixed controller result once in History', () => {
  const prior = snapshot({ mission_name: 'Smart Swarm', mission_type: 2, phase: 'terminal', outcome: 'partial',
    target_drones: ['1', '2', '3'], superseded_by: { 1: 'return-id', 2: 'return-id', 3: 'return-id' },
    completed_swarm_return_id: 'return-id', error_summary: '2/3 executions failed',
    executions: { details: { 1: { success: false, outcome: 'superseded' },
      2: { success: false, outcome: 'superseded' }, 3: { success: true, outcome: 'completed' } } } });
  useCommandActivity.mockReturnValue({ commandMonitors: [], commandHistory: [prior], newResults: [] });
  renderPanel(); openActivity();
  fireEvent.click(screen.getByText('History · 1'));
  expect(disclosure()).toHaveTextContent('Swarm Return complete');
  expect(disclosure()).not.toHaveTextContent('affected');
  fireEvent.click(disclosure());
  expect(screen.getByText('All 3 aircraft released control for Swarm Return.')).toBeVisible();
  expect(screen.queryByText(/delivery unconfirmed/)).not.toBeInTheDocument();
  expect(screen.getByText('return-id')).not.toBeVisible();
  expect(screen.getByText('2/3 executions failed')).not.toBeVisible();
  fireEvent.click(screen.getByText('Command details'));
  expect(screen.getByText('return-id')).toBeVisible();
  expect(screen.getByText('2/3 executions failed')).toBeVisible();
});


test('a released swarm in History does not claim touchdown while Land is still executing', () => {
  const prior = snapshot({ mission_name: 'Smart Swarm', mission_type: 2, phase: 'terminal', outcome: 'partial',
    superseded_by: { 1: 'return-id', 2: 'return-id' }, active_swarm_return_id: 'return-id',
    error_summary: '1/2 executions failed' });
  const land = snapshot({ command_id: 'return-id', mission_name: 'Land', mission_type: 101 });
  useCommandActivity.mockReturnValue({ commandMonitors: [land], commandHistory: [prior], newResults: [] });
  renderPanel();
  expect(screen.getByRole('button', { name: /^Activity/ })).toHaveTextContent('Land · Running');
  expect(screen.queryByText(/needs review/)).not.toBeInTheDocument();
  openActivity();
  fireEvent.click(screen.getByText('History · 1'));
  expect(disclosure()).toHaveTextContent('Handed over to Swarm Return');
  expect(disclosure()).not.toHaveTextContent(/complete|affected|Partial/);
});
