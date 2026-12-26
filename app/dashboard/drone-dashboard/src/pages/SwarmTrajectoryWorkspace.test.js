import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import Workspace from './SwarmTrajectoryWorkspace';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { fetchGcsResource } from '../services/gcsApiService';
import { sendDroneCommand } from '../services/droneApiService';

jest.mock('../hooks/useGcsResourcePolling');
jest.mock('../services/gcsApiService', () => ({ ...jest.requireActual('../services/gcsApiService'), fetchGcsResource: jest.fn() }));
jest.mock('../services/droneApiService', () => ({ ...jest.requireActual('../services/droneApiService'), sendDroneCommand: jest.fn(), createCommandIdempotencyKey: () => 'request-123' }));
jest.mock('./SwarmTrajectory', () => () => <div>Route editor</div>);
jest.mock('../components/trajectory/TrajectoryRouteReview', () => (props) => <div data-testid="mission-map"
  data-prefer-3d={String(props.prefer3D)} data-route-count={props.preview.drones.length} />);
jest.mock('../components/SequentialReturnControl', () => () => <div>Sequential RTL</div>);
let workspace, operation;
function mount(path='/swarm-trajectory') {
  return render(<MemoryRouter initialEntries={[path]}><Workspace /></MemoryRouter>);
}
beforeEach(() => {
  sessionStorage.clear(); jest.clearAllMocks();
  workspace = { simulation_mode: true, launch_identity: { revision: 'r1', files: { '1': 'a'.repeat(64), '2': 'b'.repeat(64) } },
    status: { clusters: [{ leader_id: 1, follower_ids: [2] }], package_stats: { mission_clock_s: 60 } },
    validation: { ready: true, blockers: [] }, preview: { drones: [] } };
  operation = { state: 'idle', phase: 'idle', timestamp: Date.now(), fleet: [1,2].map((id) => ({
    hw_id: String(id), name: `Drone ${id}`, telemetry_fresh: true, ready_to_arm: false,
    armed: false, landed_state: 1, state: 'Hold', readiness_summary: 'Ready',
  })) };
  useGcsResourcePolling.mockImplementation((route) => ({ data: route.endsWith('workspace') ? workspace : operation,
    loading: false, error: null, receivedAt: performance.now() }));
  sendDroneCommand.mockResolvedValue({ accepted_for_tracking: true, command_id: 'cmd-1' });
});

test('defaults to whole first cluster, requires review and binds reviewed hashes', async () => {
  mount();
  expect(screen.getByTestId('mission-map')).toHaveAttribute('data-prefer-3d', 'true');
  expect(sendDroneCommand).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Start mission' }));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByText('Drone 1 · Drone 2')).toBeInTheDocument();
  expect(within(dialog).getByText(/Launch from the ground in/)).toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start mission' }));
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(1));
  expect(sendDroneCommand.mock.calls[0][0]).toMatchObject({ mission_type: 4, target_drone_ids: ['1','2'],
    swarm_trajectory: workspace.launch_identity });
});

test('missing validation and stale aircraft do not enable start', () => {
  workspace.validation = null;
  operation.fleet[1].telemetry_fresh = false;
  mount();
  expect(screen.getByRole('button', { name: 'Start mission' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Immediate Return' })).toBeEnabled();
});

test('unconfirmed start survives refresh and recovers only the same request', async () => {
  sendDroneCommand.mockRejectedValueOnce(new Error('Network lost'));
  const first = mount();
  fireEvent.click(screen.getByRole('button', { name: 'Start mission' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Start mission' }));
  await screen.findByText('Start receipt unconfirmed');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Recover receipt' })).toBeEnabled());
  const original = sendDroneCommand.mock.calls[0][0];
  first.unmount();
  mount();
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
  fetchGcsResource.mockRejectedValueOnce({ response: { status: 404 } });
  fireEvent.click(screen.getByRole('button', { name: 'Recover receipt' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Recover receipt' })).toBeEnabled());
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
  expect(JSON.parse(sessionStorage.getItem('mds.trajectory.pending.v1'))['SITL.start'].command).toEqual(original);
  fetchGcsResource.mockResolvedValueOnce({ data: { accepted_for_tracking: true, command_id: 'cmd-1' } });
  fireEvent.click(screen.getByRole('button', { name: 'Recover receipt' }));
  await screen.findByText('Command accepted. Aircraft execution is monitored below.');
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
  expect(fetchGcsResource).toHaveBeenCalledWith('/api/v1/commands/lookup', { params: { idempotency_key: original.idempotency_key } });
  expect(screen.queryByText('Start receipt unconfirmed')).not.toBeInTheDocument();
});

test('Plan does not dispatch and Hold describes terminal route behavior', () => {
  const first = mount('/swarm-trajectory?tab=plan');
  expect(screen.getByText('Route editor')).toBeInTheDocument();
  expect(sendDroneCommand).not.toHaveBeenCalled();
  first.unmount(); mount();
  fireEvent.click(screen.getByRole('button', { name: 'Hold' }));
  expect(within(screen.getByRole('dialog')).getByText(/ends the current route/)).toBeInTheDocument();
});


test('stale selected observations defer to command-bound native preparation, not cached admission', async () => {
  operation.fleet.forEach(row => { row.telemetry_fresh = false; row.armed = null; row.landed_state = null; });
  operation.fleet.push({ hw_id: '4', name: 'Parked aircraft', telemetry_fresh: false });
  useGcsResourcePolling.mockImplementation(route => ({ data: route.endsWith('workspace') ? workspace : operation,
    loading: false, error: new Error('Brief gap'), receivedAt: performance.now() - 6000 }));
  mount();
  expect(screen.getByRole('button', { name: 'Start mission' })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: 'Start mission' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Start mission' }));
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(1));
  expect(sendDroneCommand.mock.calls[0][0].target_drone_ids).toEqual(['1', '2']);
});


test('native recovery needs target identity, not an available mission observation or clock', async () => {
  operation = null;
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Immediate Return' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Immediate Return' }));
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(1));
  expect(sendDroneCommand.mock.calls[0][0]).toMatchObject({ trigger_time: 0, target_drone_ids: ['1', '2'] });
});

test('a definite package rejection releases the unsent Start journal for a new reviewed attempt', async () => {
  sendDroneCommand.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Package changed; review again' } } });
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Start mission' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Start mission' }));
  await screen.findByText('Package changed; review again');
  expect(screen.queryByText('Start receipt unconfirmed')).not.toBeInTheDocument();
  expect(JSON.parse(sessionStorage.getItem('mds.trajectory.pending.v1'))['SITL.start']).toBeUndefined();
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }));
  expect(screen.getByRole('button', { name: 'Start mission' })).toBeEnabled();
  expect(sendDroneCommand).toHaveBeenCalledTimes(1);
});

test.each(['Hold', 'Immediate Return'])('idle %s follows the chosen cluster despite an unrelated armed aircraft', async action => {
  workspace.status.clusters.push({ leader_id: 3, follower_ids: [5] });
  operation.operation_target_ids = ['1', '2'];
  operation.fleet.push({ hw_id: '4', armed: true });
  mount();
  fireEvent.change(screen.getByLabelText('Mission cluster'), { target: { value: '3' } });
  fireEvent.click(screen.getByRole('button', { name: action }));
  const review = within(screen.getByRole('dialog'));
  expect(review.getByText('H3 · H5')).toBeInTheDocument();
  fireEvent.click(review.getByRole('button', { name: action }));
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(1));
  expect(sendDroneCommand.mock.calls[0][0].target_drone_ids).toEqual(['3', '5']);
});

test('active recovery keeps the mission recipients despite missing observations', async () => {
  operation.state = 'active';
  operation.operation_target_ids = ['3', '5'];
  mount();
  fireEvent.click(screen.getByRole('button', { name: 'Hold' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Hold' }));
  await waitFor(() => expect(sendDroneCommand).toHaveBeenCalledTimes(1));
  expect(sendDroneCommand.mock.calls[0][0].target_drone_ids).toEqual(['3', '5']);
});
