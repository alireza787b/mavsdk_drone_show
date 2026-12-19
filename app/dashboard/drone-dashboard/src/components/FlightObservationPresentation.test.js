import React from 'react';
import { act, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CommandPreflightSummary from './CommandPreflightSummary';
import CustomShowOperate from './CustomShowOperate';
import { Px4ArmingReportButton } from './ui/Px4ArmingStatus';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import useNormalizedTelemetry from '../hooks/useNormalizedTelemetry';
import DroneShowWorkspace from '../pages/DroneShowWorkspace';
import { px4ArmingVerdict } from '../utilities/px4Arming';

jest.mock('../hooks/useGcsResourcePolling');
jest.mock('../hooks/useNormalizedTelemetry');
jest.mock('./SequentialReturnControl', () => () => null);
jest.mock('./DeviationView', () => () => null);
jest.mock('./DronePositionMap', () => () => null);
jest.mock('./ShowDesignSetup', () => () => null);
jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => ({ commandLifecycleCallbacks: {} }) }));

beforeEach(() => {
  jest.useFakeTimers();
  sessionStorage.clear();
  useNormalizedTelemetry.mockReturnValue({ data: { gcs_status: { commit: 'abc1234' }, git_status: {} }, loading: false });
});
afterEach(() => jest.useRealTimers());

test('a short missing PX4 sample keeps the prior verdict last reported and an explicit denial takes effect immediately', () => {
  const row = { flight_mode: 0x03040000, is_armed: false, landed_state: 1,
    px4_arming_report: { source: 'px4_events', custom_mode: 0x03040000, mode: 'Hold', can_arm: true,
      revision: 'a'.repeat(24), expires_at_gcs_ms: Date.now() + 12000 } };
  const show = observation => <Px4ArmingReportButton hwId="1" name="Scout"
    observation={observation || null} verdict={px4ArmingVerdict(observation, Date.now())} />;
  const { rerender } = render(show(row));
  const allowed = () => screen.queryByRole('img', { name: 'PX4 can arm · Hold' });
  expect(allowed()).toBeVisible();
  rerender(show(undefined));
  const lastReported = () => screen.queryByRole('img', { name: 'Last reported · PX4 can arm · Hold' });
  expect(lastReported()).toBeVisible();
  act(() => jest.advanceTimersByTime(2000));
  expect(lastReported()).toBeVisible();
  rerender(show(row));
  expect(allowed()).toBeVisible();
  rerender(show(undefined));
  act(() => jest.advanceTimersByTime(3100));
  expect(lastReported()).not.toBeInTheDocument();
  rerender(show(row));
  rerender(show({ ...row, flight_mode: 0x02040000, px4_arming_report: null }));
  expect(lastReported()).not.toBeInTheDocument();

  rerender(show(row));
  rerender(show(undefined));
  expect(lastReported()).toBeVisible();
  rerender(show({ ...row, telemetry_available: false, px4_arming_report: { ...row.px4_arming_report, can_arm: false } }));
  expect(screen.getByRole('img', { name: 'PX4 cannot arm · Hold' })).toBeVisible();

  rerender(show({ ...row, px4_arming_report: { ...row.px4_arming_report, expires_at_gcs_ms: Date.now() + 1500 } }));
  rerender(show(undefined));
  expect(lastReported()).toBeVisible();
  act(() => jest.advanceTimersByTime(1500));
  expect(lastReported()).not.toBeInTheDocument();
});

test('Standard Show keeps its last observed phase through a short gap while disabling launch', () => {
  const aircraft = { hw_id: '1', name: 'Scout', pos_id: '1', state: 'Hold', telemetry_fresh: true, armed: false };
  let operationMissing = false;
  useGcsResourcePolling.mockImplementation(key => {
    const snapshot = data => ({ receivedAt: performance.now(), data });
    if (key === 'showOperationStatus?mission_type=1') return operationMissing
      ? { data: null, error: new Error('one missed read') }
      : snapshot({ fleet: [aircraft], state: 'idle', phase: 'idle', timestamp: Date.now() });
    if (key === 'showWorkspace') return snapshot({ package: { available: true, position_ids: ['1'], drone_count: 1 },
      validation: { validation_status: 'WARNING' } });
    if (key === 'origin') return snapshot({ lat: 1, lon: 2 });
    return snapshot({ deviations: { '1': { status: 'ok' } } });
  });
  const show = () => <MemoryRouter future={{ v7_relativeSplatPath: true, v7_startTransition: true }}>
    <DroneShowWorkspace runtimeMode="sitl" />
  </MemoryRouter>;
  const { rerender } = render(show());
  const launch = () => screen.getByRole('button', { name: 'Launch show' });
  expect(launch()).toBeEnabled();
  operationMissing = true;
  rerender(show());
  expect(launch()).toBeDisabled();
  expect(screen.queryByText('Outcome unconfirmed')).not.toBeInTheDocument();
  act(() => jest.advanceTimersByTime(2000));
  expect(screen.queryByText('Outcome unconfirmed')).not.toBeInTheDocument();
  operationMissing = false;
  rerender(show());
  expect(launch()).toBeEnabled();
  operationMissing = true;
  rerender(show());
  act(() => jest.advanceTimersByTime(3100));
  expect(screen.getByText('Outcome unconfirmed')).toBeVisible();
  expect(launch()).toBeDisabled();
});

test('QuickScout displays fresh armed evidence immediately during another aircraft gap', () => {
  const row = (hw_id, extra) => ({ hw_id, pos_id: hw_id, update_time: Date.now(),
    telemetry_available: true, is_ready_to_arm: true, readiness_status: 'ready',
    preflight_last_update: Date.now(), is_armed: false, ...extra });
  const show = drones => <CommandPreflightSummary drones={drones} targetMode="selected"
    targetDroneIds={['1', '2']} referenceNowMs={Date.now()} />;
  const { rerender } = render(show([row('1'), row('2')]));
  const armed = () => within(screen.getByRole('button', { name: /^Armed/ }));
  expect(armed().getByText('0')).toBeVisible();
  const mixed = () => show([row('1', { telemetry_available: false }), row('2', { is_armed: true })]);
  rerender(mixed());
  expect(armed().getByText('1')).toBeVisible();
  expect(screen.queryByText('TELEMETRY CLEAR')).not.toBeInTheDocument();
  const link = () => screen.getByRole('button', { name: /^Live Link/ });
  expect(link()).toHaveClass('command-preflight__metric--neutral');
  act(() => jest.advanceTimersByTime(2000));
  expect(armed().getByText('1')).toBeVisible();
  expect(link()).toHaveClass('command-preflight__metric--neutral');
  rerender(show([row('1'), row('2', { is_armed: true })]));
  expect(armed().getByText('1')).toBeVisible();
  expect(link()).toHaveClass('command-preflight__metric--good');
  rerender(mixed());
  act(() => jest.advanceTimersByTime(3100));
  expect(armed().getByText('0 disarmed · 1 unknown')).toBeVisible();
  expect(link()).toHaveClass('command-preflight__metric--danger');
});

test('Custom Show keeps aircraft state last known during a short gap while launch stays disabled', () => {
  const fleet = ['1', '2', '3'].map(hw_id => ({ hw_id, name: `Aircraft ${hw_id}`, pos_id: hw_id,
    telemetry_fresh: true, armed: false }));
  const current = () => ({ data: { fleet, state: 'idle', timestamp: Date.now() }, receivedAt: performance.now() });
  const show = () => <CustomShowOperate infoState={{ data: { exists: true, sha256: 'a'.repeat(64) },
    receivedAt: performance.now() }} runtimeMode="sitl" />;
  const launch = () => screen.getByRole('button', { name: 'Launch Custom CSV' });
  const gap = () => useGcsResourcePolling.mockReturnValue({ data: null, error: new Error('one missed read') });
  useGcsResourcePolling.mockReturnValue(current());
  const { rerender } = render(show());
  expect(screen.getByText('3/3 current')).toBeVisible();
  expect(launch()).toBeEnabled();
  gap();
  rerender(show());
  expect(screen.getByText('3/3 last known')).toBeVisible();
  expect(screen.getAllByTitle('Disarmed · last known')).toHaveLength(3);
  expect(launch()).toBeDisabled();
  act(() => jest.advanceTimersByTime(2000));
  expect(screen.getByText('3/3 last known')).toBeVisible();
  useGcsResourcePolling.mockReturnValue(current());
  rerender(show());
  expect(screen.getByText('3/3 current')).toBeVisible();
  expect(launch()).toBeEnabled();
  gap();
  rerender(show());
  act(() => jest.advanceTimersByTime(3100));
  expect(screen.getByText('0/3 current')).toBeVisible();
  expect(screen.getAllByText('Unavailable')).toHaveLength(3);
  expect(launch()).toBeDisabled();
});
