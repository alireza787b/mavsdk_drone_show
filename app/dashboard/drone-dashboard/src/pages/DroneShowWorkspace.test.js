import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import DroneShowWorkspace from './DroneShowWorkspace';
import { sendDroneCommand } from '../services/droneApiService';

jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => ({ commandLifecycleCallbacks: {} }) }));
jest.mock('../services/droneApiService', () => ({ ...jest.requireActual('../services/droneApiService'), sendDroneCommand: jest.fn() }));
jest.mock('../utilities/commandLifecycleFeedback', () => ({ trackCommandReceipt: jest.fn() }));

let mockCount = 1;
let mockStale = false;
jest.mock('../components/DeviationView', () => () => <div>Layout evidence</div>);
jest.mock('../components/DronePositionMap', () => () => <div>Map evidence</div>);
jest.mock('../components/VisualizationSection', () => () => <div>Trajectory previews</div>);
jest.mock('../components/ImportSection', () => () => <div>Import</div>);
jest.mock('../components/ExportSection', () => () => <div>Export</div>);
jest.mock('../components/SequentialReturnControl', () => () => <div>Sequential RTL</div>);
jest.mock('../components/ShowPlotImage', () => () => <div>Paths</div>);
jest.mock('../hooks/useGcsResourcePolling', () => ({ __esModule: true, default: (key) => {
  const fleet = Array.from({ length: mockCount }, (_, index) => ({ hw_id: String(index + 1), pos_id: String(index + 1), name: `Aircraft ${index + 1}`, state: 'Hold', telemetry_fresh: !mockStale, ready_to_arm: false, armed: false }));
  if (key === 'showOperationStatus?mission_type=1') return { receivedAt: performance.now(), data: { fleet, state: 'idle', timestamp: Date.now() } };
  if (key === 'showWorkspace') return { receivedAt: performance.now(), data: { package: { available: true, position_ids: fleet.map(d => d.pos_id), drone_count: mockCount }, validation: { validation_status: 'WARNING', findings: [{ title: 'High trajectory speed', detail: '18 m/s; verify aircraft capability.' }] } } };
  if (key === 'origin') return { receivedAt: performance.now(), data: { lat: 1, lon: 2 } };
  return { receivedAt: performance.now(), data: { deviations: Object.fromEntries(fleet.map(d => [d.hw_id, { status: 'ok' }])) } };
} }));

beforeAll(() => { Element.prototype.scrollIntoView = jest.fn(); });
beforeEach(() => { mockStale = false; sessionStorage.clear(); jest.clearAllMocks(); sendDroneCommand.mockResolvedValue({ accepted_for_tracking: true, command_id: 'show-1' }); });

test('launch evidence owns plot/map review and opens directly from Mission Config', () => {
  mockCount = 2;
  render(<MemoryRouter initialEntries={['/drone-show#launch-geometry']}><DroneShowWorkspace runtimeMode="sitl" /></MemoryRouter>);
  expect(document.getElementById('launch-geometry')).toHaveAttribute('open');
  expect(screen.getByText('Layout evidence')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Map', exact: true }));
  expect(screen.getByText('Map evidence')).toBeInTheDocument();
  expect(screen.queryByText('Layout evidence')).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Edit assignments ↗' })).toHaveAttribute('href', '/mission-config?station=1');
  expect(sendDroneCommand).not.toHaveBeenCalled();
});

test.each([1, 50, 100])('operator evidence remains searchable for %i aircraft', count => {
  mockCount = count;
  render(<MemoryRouter><DroneShowWorkspace runtimeMode="sitl" /></MemoryRouter>);
  expect(screen.getByLabelText('Start timing')).toHaveValue('now');
  expect(screen.getByRole('heading', { name: `Aircraft · ${count}/${count} live` })).toBeInTheDocument();
  expect(screen.getAllByRole('row')).toHaveLength(count + 1);
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: `Aircraft ${count}` } });
  expect(screen.getAllByRole('row')).toHaveLength(2);
  fireEvent.click(screen.getByText('View findings'));
  expect(document.getElementById('trajectory-analysis').open).toBe(true);
  expect(screen.getByText('18 m/s; verify aircraft capability.')).toBeInTheDocument();
  expect(screen.queryByText('FAIL · Safety issue: CAUTION')).not.toBeInTheDocument();
});

test('filtering never retargets and a selected subset can review an immediate launch', () => {
  mockCount = 3;
  render(<MemoryRouter><DroneShowWorkspace runtimeMode="sitl" /></MemoryRouter>);
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select Aircraft 3 H3' }));
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Aircraft 3' } });
  expect(screen.getByText('2 selected · 2 hidden')).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText('Start timing'), { target: { value: 'now' } });
  fireEvent.click(screen.getByRole('button', { name: 'Launch show' }));
  expect(screen.getByText('Aircraft 1 · Aircraft 2')).toBeInTheDocument();
  expect(screen.getAllByText(/Synchronized start after aircraft checks/).length).toBeGreaterThan(0);
  expect(sendDroneCommand).not.toHaveBeenCalled();
});


test('brief stale aircraft observation does not veto launch or recovery for exact selected targets', async () => {
  mockCount = 4; mockStale = true;
  render(<MemoryRouter><DroneShowWorkspace runtimeMode="sitl" /></MemoryRouter>);
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select Aircraft 4 H4' }));
  expect(screen.getByRole('button', { name: 'Launch show' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Immediate RTL' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Launch show' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Launch show' }));
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(1));
  expect(sendDroneCommand.mock.calls[0][0]).toMatchObject({ mission_type: 1, target_drone_ids: ['1', '2', '3'] });
});
