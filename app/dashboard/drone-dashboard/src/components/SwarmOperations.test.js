import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SwarmOperations from './SwarmOperations';
import { fetchGcsResource } from '../services/gcsApiService';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';
let mockAirspace = {};
jest.mock('./ui/Px4ArmingStatus', () => ({
  ...jest.requireActual('./ui/Px4ArmingStatus'),
  usePx4Fleet: () => ({ rows: Object.fromEntries(['1','2','3'].map(id => [id, {
    telemetry_available: true, is_armed: false, landed_state: 1, heartbeat_age_ms: 0, landed_state_age_ms: 0,
    ...mockAirspace[id],
  }])), now: Date.now(), refresh: () => {} }),
}));
jest.mock('../services/gcsApiService', () => ({ fetchGcsResource: jest.fn() }));
jest.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ loading: false, user: { username: 'operator' } }) }));
jest.mock('../utilities/commandLifecycleFeedback', () => ({ submitCommandWithLifecycleFeedback: jest.fn(), trackCommandReceipt: jest.fn() }));
const mockMonitors = [];
jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => ({ commandLifecycleCallbacks: {}, commandMonitors: mockMonitors }) }));
jest.mock('./SequentialReturnControl', () => ({ targetIds, toolbarTarget }) => toolbarTarget
  ? require('react-dom').createPortal(<button>Return {targetIds.join(',')}</button>, toolbarTarget) : null);
const decisions = Object.fromEntries(['1', '2'].map((id) => [id, { hw_id: id, status: 'ready', message: 'Ready', valid_for_ms: 10000 }]));
const takeoffReadiness = { valid_for_ms: 10000, targets: ['1', '2'].map((hw_id) => ({ hw_id, status: 'ready', coordinated_takeoff_supported: true })) };
const chooseRecipients = ids => {
  fireEvent.click(screen.getByRole('button',{name:'Choose command aircraft'}));
  const picker=within(screen.getByRole('dialog',{name:'Command aircraft'}));
  fireEvent.click(picker.getByRole('button',{name:'Clear command aircraft'}));
  ids.forEach(id => fireEvent.click(picker.getByRole('checkbox',{name:`Include H${id}`})));
  fireEvent.click(picker.getByRole('button',{name:`Use ${ids.length} aircraft`}));
};
const preview = { runtime_mode: 'SITL', revision: 'revision', start_admissions: decisions, clusters: [{ cluster_id: '1', members: [
  { hw_id: '1', follow: '0', available: true, armed: false, frame: 'ned' },
  { hw_id: '2', follow: '1', available: true, armed: false, frame: 'ned', offset_x: 6 },
], partial_exclusion_hw_ids: [], altitude_warning: {
  active: true, spread_m: 1.2, threshold_m: 1, reference: 'fused_global_msl', members: [],
} }] };
beforeEach(() => {
  mockAirspace = {};
  jest.clearAllMocks(); sessionStorage.clear();
  mockMonitors.length = 0;
  fetchGcsResource.mockImplementation((path) => Promise.resolve({ data: path.startsWith('/api/v1/commands/takeoff-readiness') ? takeoffReadiness : preview }));
  submitCommandWithLifecycleFeedback.mockResolvedValue({ command_id: 'test' });
});
async function mounted(count = 2) {
  const view = render(<SwarmOperations />);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count',String(count)));
  return view;
}
function openStart() {
  if (!screen.queryByRole('button', { name: 'Start Swarm' })) {
    fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  }
  fireEvent.click(screen.getByRole('button', { name: 'Start Swarm' }));
}
test('default actions use the whole cluster and Start sends only after confirmation', async () => {
  await mounted();
  expect(screen.queryByRole('combobox', { name: 'Swarm formation' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Return 1,2' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Swarm Return' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  expect(screen.getByRole('button', { name: 'Return 1,2' })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Swarm Return' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Start Swarm' }));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getByText('H1 · H2')).toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledWith(
    expect.objectContaining({ target_drone_ids: ['1', '2'], smart_swarm_start: expect.objectContaining({ cluster_id: '1', revision: 'revision' }) }), expect.anything()));
});

test('Takeoff and the height strip follow exact To when the cluster has mixed or unknown flight state', async () => {
  const cluster = { ...preview.clusters[0], altitude_warning: { samples: [] } };
  const [first, second] = cluster.members;
  fetchGcsResource.mockResolvedValue({ data: { ...preview, clusters: [{ ...cluster, members: [
    { ...first, armed: true, landed_state: 2, landed_state_age_ms: 0 },
    { ...second, armed: false, landed_state: 1, landed_state_age_ms: 0 },
  ] }, { cluster_id: '3', members: [{ hw_id: '3', follow: '0', available: true }] }] } });
  await mounted();
  expect(screen.getByRole('button', { name: 'Select aircraft' })).toBeVisible();
  expect(screen.queryByText('HEIGHT', { exact: true })).not.toBeInTheDocument();
  chooseRecipients(['1']);
  expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
  expect(screen.queryByText('HEIGHT', { exact: true })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Swarm Return' })).not.toBeInTheDocument();
  chooseRecipients(['2']);
  expect(screen.getByRole('button', { name: 'Takeoff' })).toBeVisible();
  chooseRecipients(['1']);
  fireEvent.change(screen.getByRole('combobox', { name: 'Swarm formation' }), { target: { value: '3' } });
  expect(screen.getByRole('button', { name: 'Takeoff' })).toBeVisible();
});

test('airborne controls survive sustained observation loss until confirmed landing', async () => {
  jest.useFakeTimers();
  try {
    const cluster = { ...preview.clusters[0], altitude_warning: { samples: [] } };
    const airborne = cluster.members.map(member => ({ ...member, armed: true, landed_state: 2, landed_state_age_ms: 0 }));
    const update = members => fetchGcsResource.mockResolvedValue({ data: { ...preview, clusters: [{ ...cluster, members }] } });
    update(airborne);
    await mounted();
    const directReturn = screen.getByRole('button', { name: 'RTL' });
    expect(directReturn).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Start Swarm' })).toHaveClass('operator-button--primary');
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
    expect(screen.queryByText('HEIGHT', { exact: true })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'H1' }));
    expect(within(screen.getByLabelText('Aircraft details')).queryByText('HEIGHT')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close details' }));

    update([{ ...airborne[0], available: false }, airborne[1]]);
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(directReturn).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Start Swarm' })).toHaveClass('operator-button--primary');
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(1000); });
    expect(screen.queryByText('HEIGHT', { exact: true })).not.toBeInTheDocument();
    update(airborne);
    await act(async () => { jest.advanceTimersByTime(1000); });
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();

    fetchGcsResource.mockRejectedValue(new Error('Preview unavailable'));
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
    await act(async () => { jest.advanceTimersByTime(16000); });
    expect(directReturn).toBeVisible();
    expect(directReturn).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Start Swarm' })).toHaveClass('operator-button--primary');
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
    expect(screen.queryByText('HEIGHT', { exact: true })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '2');
    update(airborne.map(member => ({ ...member, landed_state: 1, armed: false })));
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(screen.getByRole('button', { name: 'Takeoff' })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Swarm Return' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
    expect(screen.queryByRole('button', { name: 'Swarm Return' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'RTL' })).toBeEnabled();
  } finally { jest.useRealTimers(); }
});

test('takeoff is separate, SITL default 7 m and cancelled confirmation sends nothing', async () => {
  await mounted(); fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  expect(screen.getByRole('spinbutton', { name: 'Takeoff height' })).toHaveValue(7);
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /cancel/i }));
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  await waitFor(() => expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeEnabled());
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledWith(expect.objectContaining({ mission_type: 10, takeoff_altitude: 7, target_drone_ids: ['1', '2'] }), expect.anything()));
});
test('reviewed revision changes block dispatch', async () => {
  await mounted(); openStart();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  fetchGcsResource.mockResolvedValue({ data: { ...preview, revision: 'changed' } });
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Confirm Start Swarm' }));
  await screen.findAllByText('Formation changed. Review the targets again.');
  expect(screen.queryByRole('checkbox', { name: /Skip station refresh/ })).not.toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('finishing takeoff leaves confirmation stable but never sends Start', async () => {
  jest.useFakeTimers();
  try {
    fetchGcsResource.mockResolvedValue({ data: { ...preview, start_admissions: {
      ...decisions, '1': { hw_id: '1', status: 'waiting', message: 'Finishing takeoff' },
    } } });
    await mounted(); openStart();
    expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled();
    fetchGcsResource.mockResolvedValue({ data: preview });
    await act(async () => { jest.advanceTimersByTime(1100); });
    expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled();
    expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test('formation setup links are visible, scoped and never dispatch a command', async () => {
  await mounted();
  const source = screen.getByRole('group', { name: 'Formation starting point' });
  expect(within(source).getByRole('link', { name: 'Edit layout' }))
    .toHaveAttribute('href', '/swarm-design?tab=formation&drone=1');
  expect(within(source).getByRole('link', { name: 'Capture positions' }))
    .toHaveAttribute('href', '/swarm-design?tab=formation&capture=1&drone=1&capture_targets=1&target_hw_ids=1&target_hw_ids=2');
  expect(screen.queryByRole('link', { name: 'Capture spacing' })).not.toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('missing cached evidence leaves confirmation available and never dispatches automatically', async () => {
  fetchGcsResource.mockResolvedValue({ data: { ...preview, start_admissions: {} } });
  await mounted(); openStart();
  expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('lost response preserves the same confirmed Start across remount', async () => {
  const instance = await mounted();
  openStart();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  let fail;
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise((resolve, reject) => { fail = reject; }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  const button = screen.getByRole('button', { name: 'Sending…' });
  expect(screen.queryByText('Check command receipt')).not.toBeInTheDocument();
  act(() => submitCommandWithLifecycleFeedback.mock.calls[0][1].onReceiptChecking());
  expect(button).toHaveAccessibleName('Checking receipt…');
  expect(button).toBeDisabled();
  await act(async () => { fail(Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK', request: {} })); });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Check command' })).toBeEnabled());
  expect(screen.getByRole('alert')).toHaveTextContent('Start status unconfirmed');
  const first = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  instance.unmount();
  fetchGcsResource.mockImplementation((url) => Promise.resolve({ data: url === '/api/v1/commands/lookup'
    ? { accepted_for_tracking: true, command_id: 'recovered' } : preview }));
  await mounted();
  fireEvent.click(screen.getByRole('button', { name: 'Check Start command' }));
  fireEvent.click(screen.getByRole('button', { name: 'Check command' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledWith(first,
    expect.objectContaining({ command_id: 'recovered' }), expect.anything()));
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test('lookup not found requires fresh confirmation and retains the original identity', async () => {
  await mounted(); openStart();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce(Object.assign(new Error('Network Error'), { request: {} }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Check command' })).toBeEnabled());
  const first = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  fetchGcsResource.mockImplementation((url) => url === '/api/v1/commands/lookup'
    ? Promise.reject({ response: { status: 404 } }) : Promise.resolve({ data: preview }));
  fireEvent.click(screen.getByRole('button', { name: 'Check command' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  expect(submitCommandWithLifecycleFeedback.mock.calls[1][0]).toEqual(first);
});

test('a slow Start can be dismissed to access recovery without cancelling or duplicating it', async () => {
  let finish;
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  await mounted(); openStart();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  fireEvent.click(screen.getByRole('button', { name: 'Land here' }));
  act(() => submitCommandWithLifecycleFeedback.mock.calls[0][1].onReceiptChecking());
  expect(screen.getByRole('button', { name: 'Confirm Land here' })).toBeEnabled();
  await act(async () => { finish({ command_id: 'started' }); });
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Confirm Land here' })).toBeEnabled();
});

test('an ambiguous proxy error retains the Start identity and cannot leak across runtime modes', async () => {
  jest.useFakeTimers();
  try {
    await mounted(); openStart();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
    submitCommandWithLifecycleFeedback.mockRejectedValueOnce({ response: { status: 502 } });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Check command' })).toBeEnabled());
    fetchGcsResource.mockResolvedValue({ data: { ...preview, runtime_mode: 'REAL' } });
    await act(async () => { jest.advanceTimersByTime(2100); });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Check Start command' })).not.toBeInTheDocument();
    expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  } finally { jest.useRealTimers(); }
});
test('disappeared explicit cluster does not silently become another cluster', async () => {
  jest.useFakeTimers();
  try {
    await mounted();
    fetchGcsResource.mockResolvedValue({ data: { ...preview, clusters: [{ cluster_id: '3', members: [{ hw_id: '3', follow: '0' }] }] } });
    await act(async () => { jest.advanceTimersByTime(2100); });
    expect(screen.getByRole('combobox', { name: 'Swarm formation' })).toHaveValue('');
    expect(screen.queryByRole('button', { name: 'Start Swarm' })).not.toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});
test('takeoff never silently removes the airborne member of a reviewed cluster', async () => {
  mockAirspace['2'] = { is_armed: true, landed_state: 2 };
  const mixedPreview = { ...preview, clusters: [{ ...preview.clusters[0], members: [
    preview.clusters[0].members[0], { ...preview.clusters[0].members[1], armed: true, landed_state: 2, relative_altitude_m: -5 },
  ] }] };
  fetchGcsResource.mockImplementation((path) => Promise.resolve({ data: path.startsWith('/api/v1/commands/takeoff-readiness')
    ? { ...takeoffReadiness, targets: [takeoffReadiness.targets[0], { hw_id: '2', status: 'blocked', reason: 'Aircraft already airborne' }] }
    : mixedPreview }));
  await mounted(); fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  expect(within(screen.getByRole('dialog')).getByText('H1')).toBeInTheDocument();
  expect(within(screen.getByRole('dialog')).getByText('H2')).toBeInTheDocument();
  await screen.findByText('Aircraft must be disarmed and on the ground');
  expect(screen.getByRole('button', { name: /^Arm & take off/ })).toBeDisabled();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});
test('individual recovery uses To rather than a second legacy selector', async () => {
  await mounted();
  expect(screen.queryByRole('combobox', { name: 'Recovery targets' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  chooseRecipients(['2']);
  fireEvent.click(screen.getByRole('button', { name: 'Land here' }));
  expect(within(screen.getByRole('dialog')).getByText('H2')).toBeInTheDocument();
});

test('partial engagement is never labelled full following and Hold remains cluster-scoped', async () => {
  mockMonitors.push({ missionType: 2, targetDrones: ['1'], isTerminal: false,
    updatedAtMs: Date.now(), swarmRuntime: { state: 'active', active_hw_ids: ['1'] } });
  await mounted();
  expect(screen.getByText('Partial · 1/2 engaged')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  chooseRecipients(['2']);
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledWith(
    expect.objectContaining({ mission_type: 102, target_drone_ids: ['1', '2'] }), expect.anything()));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

test('Hold is available without a remembered swarm session and bypasses a pending Start receipt', async () => {
  let finish;
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
  await mounted();
  openStart();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  expect(submitCommandWithLifecycleFeedback.mock.calls[1][0]).toEqual(expect.objectContaining({ mission_type: 102, target_drone_ids: ['1','2'] }));
  await act(async () => { finish({ command_id: 'late-start' }); });
  expect(screen.queryByRole('button', { name: 'Check Start command' })).not.toBeInTheDocument();
});

test('Hold fences a delayed readiness reply before Start can be posted', async () => {
  await mounted();
  openStart();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Confirm Start Swarm' })).toBeEnabled());
  let finishReview;
  fetchGcsResource.mockImplementationOnce(() => new Promise((resolve) => { finishReview = resolve; }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  await act(async () => { finishReview({ data: preview }); });
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].mission_type).toBe(102);
});

test('an uncertain Hold retry reuses identity and does not claim Held from the receipt', async () => {
  await mounted();
  let fail;
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise((resolve, reject) => { fail = reject; }));
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  const hold = screen.getByRole('button', { name: 'Sending Hold…' });
  act(() => submitCommandWithLifecycleFeedback.mock.calls[0][1].onReceiptChecking());
  expect(hold).toHaveAccessibleName('Checking receipt…');
  expect(hold).toBeDisabled();
  await act(async () => { fail({ request: {} }); });
  await screen.findByRole('alert');
  const first = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  expect(screen.getAllByText('Hold unconfirmed')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  expect(submitCommandWithLifecycleFeedback.mock.calls[1][0]).toEqual(first);
});

test('a terminal swarm cannot keep displaying Following after recovery', async () => {
  mockMonitors.push({ missionType: 2, targetDrones: ['1', '2'], isTerminal: true,
    updatedAtMs: Date.now(), swarmRuntime: { state: 'active', active_hw_ids: ['1', '2'] } });
  await mounted();
  expect(screen.queryByText('Following')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Takeoff' })).toBeEnabled();
});

test('Globe stays in overflow and setup links are not duplicated there', async () => {
  await mounted();
  expect(screen.queryByRole('link', { name: 'Globe' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  expect(screen.getByRole('link', { name: 'Globe' })).toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Design Swarm' })).not.toBeInTheDocument();
  expect(screen.getAllByRole('link', { name: 'Edit layout' })).toHaveLength(1);
});

test('a newer mission removes an old Hold receipt presentation', async () => {
  const { rerender } = await mounted();
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalled());
  expect(screen.getAllByText('Hold unconfirmed')).toHaveLength(2);
  mockMonitors.push({ commandId: 'later-start', missionType: 2, targetDrones: ['1', '2'],
    updatedAtMs: Date.now() + 1000, isTerminal: false, swarmRuntime: { state: 'active', active_hw_ids: ['1', '2'] } });
  rerender(<SwarmOperations />);
  expect(screen.queryByText('Hold unconfirmed')).not.toBeInTheDocument();
  expect(screen.getByText('Following')).toBeInTheDocument();
});

test('native returning telemetry takes precedence over a Hold receipt', async () => {
  jest.useFakeTimers();
  try {
    await mounted();
    fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
    await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
    fetchGcsResource.mockResolvedValue({ data: { ...preview, clusters: [{ ...preview.clusters[0], members:
      preview.clusters[0].members.map((m) => ({ ...m, armed: true, landed_state: 2, flight_mode: 0x05040000 })) }] } });
    await act(async () => { jest.advanceTimersByTime(3000); });
    expect(screen.queryByText('Hold unconfirmed')).not.toBeInTheDocument();
    expect(screen.getAllByText(/Returning/).length).toBeGreaterThan(0);
  } finally { jest.useRealTimers(); }
});

test('failed preview keeps formation but does not present cached flight or preflight facts as current', async () => {
  jest.useFakeTimers();
  try {
    const cached = { ...preview, clusters: [{ ...preview.clusters[0], members:
      preview.clusters[0].members.map((m) => ({ ...m, landed_state: 1,
        readiness_status: 'blocked', readiness_summary: 'Heading estimate unstable' })) }] };
    fetchGcsResource.mockResolvedValue({ data: cached });
    await mounted();
    expect(within(screen.getByRole('list', { name: 'Cluster aircraft' })).getAllByText(/Grounded/)).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'H1' }));
    expect(screen.getAllByText(/Heading estimate unstable/).length).toBeGreaterThan(0);
    fetchGcsResource.mockRejectedValue(new Error('Telemetry request timed out'));
    await act(async () => { jest.advanceTimersByTime(2500); });
    expect(screen.queryByText('Telemetry delayed')).not.toBeInTheDocument();
    expect(screen.getByText('Flight · Last seen · Grounded')).toBeVisible();
    expect(within(screen.getByRole('list', { name: 'Cluster aircraft' })).getAllByText(/Grounded/)).toHaveLength(2);
    await act(async () => { jest.advanceTimersByTime(3000); });
    expect(screen.getAllByText("Telemetry delayed")).toHaveLength(3);
    expect(screen.queryByText(/Grounded|Disarmed|Airborne/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Heading estimate unstable/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count','2');
    expect(screen.getByRole('button', { name: 'H2' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
    expect(cached.clusters[0].members.every((m) => m.available)).toBe(true);
    fetchGcsResource.mockResolvedValue({ data: cached });
    await act(async () => { jest.advanceTimersByTime(2500); });
    expect(within(screen.getByRole('list', { name: 'Cluster aircraft' })).getAllByText(/Grounded/)).toHaveLength(2);
    expect(screen.getAllByText(/Heading estimate unstable/).length).toBeGreaterThan(0);
  } finally { jest.useRealTimers(); }
});


test('immediate RTL retains reviewed targets when the formation preview is unavailable', async () => {
  await mounted();
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  fireEvent.click(screen.getByRole('button', { name: 'RTL' }));
  const dialog = screen.getByRole('dialog');
  fetchGcsResource.mockRejectedValue(new Error('preview unavailable'));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm Immediate RTL' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledWith(
    expect.objectContaining({ mission_type: 104, target_drone_ids: ['1', '2'] }), expect.anything()));
});

test.each([
  ['Waiting for fresh leader position', 'Waiting for leader data', '1/2 engaged'],
  ['Leader data delayed; slowing smoothly', 'Data delayed', '1/2 engaged'],
])('reports acquisition and later delay independently of cached link counters', async (detail, label, count) => {
  const now = Date.now();
  const cluster = preview.clusters[0];
  const [leader, follower] = cluster.members;
  const link = { hw_id: '2', leader_hw_id: '1', session_id: 'run', state: 'missing', accepted: 0, valid_until_ms: now + 8000 };
  const node = (phase, reason) => ({ command_id: 'run', has_session: true, report: { phase, detail: reason, received_at_ms: now } });
  fetchGcsResource.mockResolvedValue({ data: {
    ...preview, observed_at_ms: now, runtime_nodes: { '1': node('active'), '2': node('tracking_degraded', detail) },
    clusters: [{ ...cluster, members: [
      { ...leader, armed: true, landed_state: 2 },
      { ...follower, armed: true, landed_state: 2, link_observation: link },
    ] }],
  } });
  await mounted();
  const row = screen.getByRole('button', { name: 'H2' });
  expect(row).toHaveTextContent(label);
  expect(row).toHaveAccessibleDescription(expect.stringContaining(label));
  expect(screen.getByText(count)).toBeVisible();
});

test('active Swarm Return replaces old following warnings until native Land and clears at terminal', async () => {
  jest.useFakeTimers();
  try {
    const cluster = preview.clusters[0];
    const inHold = cluster.members.map(member => ({ ...member, armed: true, landed_state: 2, flight_mode: 0x03040000 }));
    let flight = { ...preview, clusters: [{ ...cluster, members: inHold }],
      runtime_nodes: { '1': { has_session: true, stale: true }, '2': { has_session: true, stale: true } } };
    let job = { return_id: 'p10', cluster_id: '1', revision: 'revision',
      target_drone_ids: ['1', '2'], state: 'landing', aircraft_states: { '1': 'holding', '2': 'holding' } };
    fetchGcsResource.mockImplementation(path => Promise.resolve({ data:
      path.startsWith('/api/v1/swarm/runtime/swarm-return') ? job : flight }));
    await mounted();

    const drone = id => screen.getByRole('button', { name: `H${id}` });
    await waitFor(() => expect(drone('1')).toHaveAccessibleDescription(expect.stringContaining('Holding')));
    expect(screen.getByText('Swarm Return', { selector: '.operator-status-badge__label' })).toBeVisible();
    expect(screen.queryByText('0/2 engaged')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toBeDisabled();
    expect(drone('2')).toHaveAccessibleDescription(expect.stringContaining('Holding'));

    flight = { ...flight, clusters: [{ ...cluster, members: [
      { ...inHold[0], flight_mode: 0x06040000 }, inHold[1],
    ] }] };
    job = { ...job, aircraft_states: { '1': 'holding', '2': 'takeover' } };
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(drone('1')).toHaveAccessibleDescription(expect.stringContaining('Landing'));
    expect(drone('1')).not.toHaveTextContent('Holding');
    expect(drone('2')).toHaveAccessibleDescription(expect.stringContaining('Control changed'));

    job = { ...job, state: 'stopped', aircraft_states: { '1': 'holding', '2': 'holding' } };
    flight = { ...flight, clusters: [{ ...cluster, members: inHold }], runtime_nodes: {} };
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(drone('1')).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
    expect(drone('1')).not.toHaveTextContent('Holding');
    expect(screen.getByText('2/2 airborne')).toBeVisible();
  } finally { jest.useRealTimers(); }
});

test('Return progress follows only the returning pair in a saved four-aircraft formation and clears at terminal', async () => {
  jest.useFakeTimers();
  try {
    const cluster = preview.clusters[0];
    const members = ['1', '2', '3', '4'].map(hw_id => ({
      ...cluster.members[hw_id === '1' ? 0 : 1], hw_id, armed: true, landed_state: 2,
    }));
    const flight = { ...preview, clusters: [{ ...cluster, members }] };
    let job = { return_id: 'pair', cluster_id: '1', revision: 'revision', state: 'returning',
      target_drone_ids: ['1', '2'], aircraft_states: { '1': 'returning', '2': 'following', '3': 'holding' } };
    fetchGcsResource.mockImplementation(path => Promise.resolve({ data:
      path.startsWith('/api/v1/swarm/runtime/swarm-return') ? job : flight }));
    await mounted(4);
    const drone = id => screen.getByRole('button', { name: `H${id}` });
    await waitFor(() => expect(drone('1')).toHaveAccessibleDescription(expect.stringContaining('Returning')));
    expect(drone('2')).toHaveAccessibleDescription(expect.stringContaining('Following'));
    expect(drone('3')).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
    expect(drone('4')).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
    expect(screen.getByText('Swarm Return', { selector: '.operator-status-badge__label' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '4');

    job = { ...job, state: 'cancelled' };
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(screen.getByText('4/4 airborne')).toBeVisible();
    expect(drone('1')).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
    expect(drone('2')).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
    expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});

test('an active return does not replace stale telemetry or another cluster’s status', async () => {
  const cluster = preview.clusters[0];
  const flight = { ...preview, clusters: [
    { ...cluster, members: [
      { ...cluster.members[0], armed: true, landed_state: 2 },
      { ...cluster.members[1], available: false, armed: true, landed_state: 2 },
    ] },
    { cluster_id: '3', members: [{ hw_id: '3', follow: '0', available: true, armed: true, landed_state: 2 }] },
  ] };
  const job = { return_id: 'p10', cluster_id: '1', revision: 'revision',
    target_drone_ids: ['1', '2'], state: 'landing', aircraft_states: { '1': 'holding', '2': 'holding' } };
  fetchGcsResource.mockImplementation(path => Promise.resolve({ data:
    path.startsWith('/api/v1/swarm/runtime/swarm-return') ? job : flight }));
  await mounted();
  await waitFor(() => expect(screen.getByRole('button', { name: 'H1' }))
    .toHaveAccessibleDescription(expect.stringContaining('Holding')));
  expect(screen.getByRole('button', { name: 'H2' }))
    .toHaveAccessibleDescription(expect.stringContaining('Telemetry delayed'));

  fireEvent.change(screen.getByRole('combobox', { name: 'Swarm formation' }), { target: { value: '3' } });
  expect(screen.getByRole('button', { name: 'H3' })).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
  expect(screen.getByText('1/1 airborne')).toBeVisible();
  expect(screen.queryByText('Swarm Return', { selector: '.operator-status-badge__label' })).not.toBeInTheDocument();
});

test('leaving Operate invalidates an unsent Start during the final readiness check', async () => {
  const { unmount } = await mounted();
  openStart();
  const confirm = screen.getByRole('button', { name: 'Confirm Start Swarm' });
  await waitFor(() => expect(confirm).toBeEnabled());
  let finish;
  fetchGcsResource.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  fireEvent.click(confirm);
  unmount();
  await act(async () => finish({ data: preview }));
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('a later command retires an unconfirmed Hold identity', async () => {
  const view = await mounted();
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce({ request: {} });
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await screen.findByRole('alert');
  mockMonitors.push({ commandId: 'later-move', targetDrones: ['1'], missionType: 112, updatedAtMs: Date.now() + 1 });
  view.rerender(<SwarmOperations />);
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  const [first, second] = submitCommandWithLifecycleFeedback.mock.calls;
  expect(second[0].idempotency_key).not.toEqual(first[0].idempotency_key);
});

test('a lost optional preview uses reviewed targets and sends Start exactly once', async () => {
  await mounted();
  openStart();
  const confirm = screen.getByRole('button', { name: 'Confirm Start Swarm' });
  fetchGcsResource.mockRejectedValueOnce({ code: 'ERR_NETWORK', request: {} });
  expect(screen.queryByRole('checkbox', { name: /Skip station refresh/ })).not.toBeInTheDocument();
  fireEvent.click(confirm);
  await screen.findByText('Using last preview');
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].smart_swarm_start).toMatchObject({
    target_hw_ids: ['1', '2'], revision: 'revision', accept_swarm_readiness_advisories: true,
  });
});

test('a station refusal cannot become a cached Start', async () => {
  await mounted();
  openStart();
  fetchGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Aircraft changed' } } });
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Start Swarm' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Aircraft changed');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('Takeoff can skip a dashboard refresh without skipping command preparation', async () => {
  await mounted();
  fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  fetchGcsResource.mockImplementation(path => path === '/api/v1/swarm/runtime/preview'
    ? Promise.reject({ code: 'ERR_NETWORK', request: {} }) : Promise.resolve({ data: takeoffReadiness }));
  fireEvent.click(await screen.findByRole('checkbox', { name: /Skip station refresh/ }, { timeout: 3500 }));
  fetchGcsResource.mockClear();
  fireEvent.click(screen.getByRole('button', { name: /^Arm & take off/ }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(fetchGcsResource).not.toHaveBeenCalled();
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({
    mission_type: 10, target_drone_ids: ['1', '2'], takeoff_mode: 'coordinated',
  });
});


test('nested aircraft retain an accessible parent without repeating it visually', async () => {
  await mounted();
  const row = screen.getByRole('button', { name: 'H2' });
  expect(row).toHaveAttribute('title', 'Follows H1');
  expect(row).toHaveAccessibleDescription(/Follows H1/);
  expect(within(row).queryByText('↳ H1')).not.toBeInTheDocument();
});

test('retry evidence does not replace a fresh physical flight state', async () => {
  const members = preview.clusters[0].members.map(member => ({
    ...member, armed: true, landed_state: 2, landed_state_age_ms: 0,
  }));
  fetchGcsResource.mockResolvedValue({ data: { ...preview, clusters: [{ ...preview.clusters[0], members }],
    runtime_nodes: { '2': { retry_available: true, command_id: 'old' } } } });
  await mounted();
  expect(screen.getByRole('button', { name: 'H2' })).toHaveAccessibleDescription(/Airborne/);
  expect(screen.queryByText('Retry available')).not.toBeInTheDocument();
});

test('changing Takeoff recipients clears consent to skip the station refresh', async () => {
  await mounted();
  fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  fetchGcsResource.mockImplementation(path => path === '/api/v1/swarm/runtime/preview'
    ? Promise.reject({ code: 'ERR_NETWORK', request: {} }) : Promise.resolve({ data: takeoffReadiness }));
  const skip = await screen.findByRole('checkbox', { name: /Skip station refresh/ }, { timeout: 3500 });
  fireEvent.click(skip);
  expect(skip).toBeChecked();
  fireEvent.click(screen.getByRole('checkbox', { name: /Include H2/ }));
  expect(skip).not.toBeChecked();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('swarm row shows reported emergency and preserves zero charge', async () => {
  const members = preview.clusters[0].members.map(member => member.hw_id === '2' ? {
    ...member, battery_remaining: 0, battery_voltage: 13.2, battery_charge_state: 4, battery_age_ms: 1000,
  } : member);
  fetchGcsResource.mockResolvedValue({ data: { ...preview, clusters: [{ ...preview.clusters[0], members }] } });
  await mounted();
  const row = screen.getByRole('button', { name: 'H2' });
  expect(within(row).getByText('Battery Emergency')).toBeVisible();
  expect(row.querySelector('.fleet-battery-gauge')).toHaveAttribute('data-charge', '0');
  expect(row).toHaveAccessibleDescription(/13.2V/);
});

test('station refresh choice appears only during transport loss and clears on recovery', async () => {
  await mounted();
  fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  expect(screen.queryByRole('checkbox', { name: /Skip station refresh/ })).not.toBeInTheDocument();
  fetchGcsResource.mockImplementation(path => path === '/api/v1/swarm/runtime/preview'
    ? Promise.reject({ code: 'ERR_NETWORK', request: {} }) : Promise.resolve({ data: takeoffReadiness }));
  const skip = await screen.findByRole('checkbox', { name: /Skip station refresh/ }, { timeout: 3500 });
  fireEvent.click(skip);
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fetchGcsResource.mockResolvedValue({ data: preview });
  await waitFor(() => expect(screen.queryByRole('checkbox', { name: /Skip station refresh/ })).not.toBeInTheDocument(), { timeout: 3500 });
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});
