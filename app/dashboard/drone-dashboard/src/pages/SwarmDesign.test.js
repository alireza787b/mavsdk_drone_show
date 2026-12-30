import React from 'react';
import { getBackendURL } from '../config/apiConfig';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';

jest.mock('react-toastify', () => ({ toast: { error: jest.fn(), info: jest.fn(), success: jest.fn(), warning: jest.fn() } }));
let mockUseRuntimeControls = false;
jest.mock('../components/SwarmRuntimeControls', () => () => {
  const Runtime = jest.requireActual('../components/SwarmRuntimeControls').default;
  return mockUseRuntimeControls ? <Runtime /> : <div data-testid="operate-controls" />;
});
jest.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ loading: false, user: { username: 'operator' } }) }));
jest.mock('../contexts/CommandActivityContext', () => ({ useCommandActivity: () => ({ commandLifecycleCallbacks: {} }) }));
jest.mock('../hooks/useSwarmCaptureLiveView', () => () => ({ positions: [], freshCount: 0, loading: false }));
jest.mock('../components/SwarmFormation3D', () => ({ selectedId, onSelect }) => <div data-testid="3d-view"><span>Selected {selectedId}</span><button onClick={() => onSelect('2')}>Select follower in 3D</button></div>);
jest.mock('../components/DroneGraph', () => ({ selectedDroneId, onSelectDrone }) => <div data-testid="graph-view"><span>Selected {selectedDroneId}</span><button onClick={() => onSelectDrone('2')}>Select follower in graph</button></div>);
jest.mock('../services/gcsApiService', () => ({
  getFleetConfigResponse: jest.fn(), getCurrentProject: jest.fn(), getSavedConfiguration: jest.fn(), getSwarmConfigResponse: jest.fn(),
  saveSwarmConfigResponse: jest.fn(), getSwarmDesignStatusResponse: jest.fn(), saveProjectConfiguration: jest.fn(),
  previewSwarmCaptureResponse: jest.fn(), fetchGcsResource: jest.fn(), postGcsResource: jest.fn(),
  unwrapFleetTelemetryPayload: (payload) => payload?.telemetry || payload,
  unwrapSwarmConfigPayload: (payload) => Array.isArray(payload) ? payload : payload?.assignments || [],
}));

const { default: SwarmDesign } = require('./SwarmDesign');
const { getFleetConfigResponse, getCurrentProject, getSavedConfiguration, getSwarmConfigResponse,
  saveSwarmConfigResponse, getSwarmDesignStatusResponse, saveProjectConfiguration,
  previewSwarmCaptureResponse, fetchGcsResource, postGcsResource } = require('../services/gcsApiService');
const { toast } = require('react-toastify');
const { GIT_BRANCH, GIT_REPO } = require('../version');
const initialAssignments = [
  { hw_id: 1, follow: 0, offset_x: 0, offset_y: 0, offset_z: 0, frame: 'ned' },
  { hw_id: 2, follow: 1, offset_x: 6, offset_y: 0, offset_z: 0, frame: 'ned' },
];
let server;
const renderPage = (route = '/swarm-design?tab=design') => render(<MemoryRouter initialEntries={[route]}
  future={{ v7_startTransition: true, v7_relativeSplatPath: true }}><SwarmDesign /></MemoryRouter>);
const applyButton = () => screen.getByRole('button', { name: 'Apply to station' });
const saveButton = () => screen.getByRole('button', { name: 'Save to project' });
async function selectFollower() {
  fireEvent.click((await screen.findAllByRole('button', { name: 'NET-LEADER, formation position' }))[0]);
  return screen.getByRole('spinbutton', { name: 'offset_x metres' });
}
async function editNorth(value = '8') { fireEvent.change(await selectFollower(), { target: { value } }); }
async function confirmApply() {
  fireEvent.click(applyButton());
  const dialog = await screen.findByRole('dialog', { name: 'Apply formation to station?' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Apply' }));
}

const projectConfig = (fleet, swarm, tag = '"project-rev"') => ({
  headers: { etag: tag }, data: {
    metadata: { project_id: 'station', desired_revision: 1, desired_digest: 'a'.repeat(64) },
    operational_adoption: false, configuration: { payload: { schema_version: 1, data: { fleet, swarm, origin: null } } },
  },
});

beforeEach(() => {
  jest.clearAllMocks(); window.localStorage.clear(); window.sessionStorage.clear();
  mockUseRuntimeControls = false;
  server = { version: 1, revision: 'revision-1', assignments: initialAssignments.map((entry) => ({ ...entry })) };
  getFleetConfigResponse.mockResolvedValue({ data: [
    { hw_id: 1, pos_id: 1, callsign: 'SCOUT' }, { hw_id: 2, pos_id: 2, callsign: 'NET-LEADER' },
  ] });
  getSwarmConfigResponse.mockImplementation(async () => ({ data: server }));
  const fleet = [{hw_id:1,pos_id:1},{hw_id:2,pos_id:2}];
  const configResponse = swarm => projectConfig(fleet, swarm);
  getCurrentProject.mockResolvedValue({data:{project:{project_id:'station'}}});
  getSavedConfiguration.mockResolvedValue(configResponse(initialAssignments));
  saveProjectConfiguration.mockImplementation(async (id, data) => configResponse(data.swarm));
  fetchGcsResource.mockResolvedValue({ data: { runtime_mode: 'sitl' } });
  getSwarmDesignStatusResponse.mockResolvedValue({ data: { revision: 'revision-1', nodes: [] } });
  saveSwarmConfigResponse.mockImplementation(async (assignments) => {
    server = { version: 1, revision: 'revision-2', assignments };
    return { data: { status: 'success', config: server, application: { revision: 'revision-2', nodes: [] } } };
  });
  previewSwarmCaptureResponse.mockResolvedValue({ data: {
    capture_id: 'capture-1', captured_at_ms: 1794052800000, revision: 'revision-1', cluster_id: '1',
    flight_state: 'grounded', recommended_height_mode: 'level',
    saved: false, commands_sent: false, height_mode: 'keep',
    captured_hw_ids: ['1', '2'], reference_hw_ids: [], unchanged_hw_ids: [], headings: { 1: 90, 2: 0 },
    assignments: initialAssignments,
    observations: { 1: { north_m: 0, east_m: 0, planned_up_m: 0, heading_deg: 90 },
      2: { north_m: 9, east_m: 2, planned_up_m: 0, heading_deg: 0 } },
  } });
});

test('returning to Operate after Capture keeps flight controls visible on reload', async () => {
  function Route() {
    return <span data-testid="route">{useLocation().search}</span>;
  }
  const route = '/swarm-design?tab=formation&capture=1&drone=1&capture_targets=1&target_hw_ids=1&target_hw_ids=2&keep=yes';
  const { unmount } = render(<MemoryRouter initialEntries={[route]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <SwarmDesign /><Route />
  </MemoryRouter>);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Use capture' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Use capture' }));
  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  await waitFor(() => expect(screen.getByTestId('route').textContent).toBe('?keep=yes'));
  const search = screen.getByTestId('route').textContent;
  unmount();
  previewSwarmCaptureResponse.mockClear();
  renderPage('/swarm-design' + search);
  expect(await screen.findByTestId('operate-controls')).toBeInTheDocument();
  expect(previewSwarmCaptureResponse).not.toHaveBeenCalled();
});

test('renders real linked canvas and inspector with Operate separate', async () => {
  renderPage();
  expect((await screen.findAllByRole('button', { name: 'SCOUT, leader origin' }))[0]).toBeInTheDocument();
  expect(screen.getByRole('link', { name: /smart swarm guide/i })).toHaveAttribute(
    'href', `https://github.com/${GIT_REPO}/blob/${GIT_BRANCH}/docs/features/smart-swarm.md`,
  );
  expect(screen.getByRole('group', { name: 'Editable swarm top view' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Links' }));
  fireEvent.click(screen.getByText('Select follower in graph'));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(6);
  fireEvent.click(screen.getByRole('tab', { name: '3D' }));
  expect(await screen.findByTestId('3d-view')).toHaveTextContent('Selected 2');
  expect(screen.queryByTestId('operate-controls')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  expect(screen.getByTestId('operate-controls')).toBeInTheDocument();
});

test('Top view and linked viewport controls are the default', async () => {
  renderPage();
  await screen.findAllByRole('button', { name: 'SCOUT, leader origin' });
  expect(screen.getByRole('tab', { name: 'Top' })).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('checkbox', { name: /Linked views/i })).toBeChecked();
  expect(screen.getByRole('button', { name: 'Fit all' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Focus all' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Zoom all views in' })).toBeInTheDocument();
  expect(screen.getByLabelText('Top panel')).toBeVisible();
  expect(screen.queryByLabelText('Front panel')).not.toBeInTheDocument();
});

test('independent views toggle stops linked viewport broadcasts', async () => {
  renderPage();
  await screen.findAllByRole('button', { name: 'SCOUT, leader origin' });
  fireEvent.click(screen.getByRole('checkbox', { name: /Linked views/i }));
  expect(screen.getByRole('checkbox', { name: /Linked views/i })).not.toBeChecked();
  fireEvent.click(screen.getByRole('button', { name: 'Fit all' }));
  expect(screen.getByRole('button', { name: 'Fit all' })).toBeInTheDocument();
});

test('undo treats a signed offset as one edit and never restores the partial minus sign', async () => {
  renderPage();
  const field = await selectFollower();
  fireEvent.focus(field);
  for (const value of ['', '-4', '-4.5']) fireEvent.change(field, { target: { value } });
  fireEvent.blur(field);
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(field).toHaveValue(6);
  fireEvent.focus(field);
  expect(screen.getByRole('button', { name: 'Redo formation edit' })).toBeEnabled();
  fireEvent.blur(field);
  expect(screen.queryByText('Save blocked')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Redo formation edit' }));
  expect(field).toHaveValue(-4.5);
});

test('numeric edits remain browser-local and undo/redo restore exact offsets', async () => {
  renderPage(); await editNorth('9');
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
  expect(applyButton()).toBeEnabled(); expect(saveButton()).toBeEnabled();
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled(); expect(saveProjectConfiguration).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(6);
  fireEvent.click(screen.getByRole('button', { name: 'Redo formation edit' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
});

test('frame conversion preserves preview placement at explicit parent heading', async () => {
  renderPage(); await selectFollower();
  fireEvent.change(screen.getByLabelText(/Preview heading/), { target: { value: '90' } });
  fireEvent.change(screen.getByLabelText('Reference'), { target: { value: 'body' } });
  expect(Number(screen.getByRole('spinbutton', { name: 'offset_x metres' }).value)).toBeCloseTo(0);
  expect(screen.getByRole('spinbutton', { name: 'offset_y metres' })).toHaveValue(-6);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('Apply waits for confirmation and carries the loaded revision', async () => {
  renderPage(); await editNorth();
  fireEvent.click(applyButton());
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  const dialog = await screen.findByRole('dialog', { name: 'Apply formation to station?' });
  expect(within(dialog).getByText(/Tracking aircraft may move immediately/i)).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Apply' }));
  await waitFor(() => expect(saveSwarmConfigResponse).toHaveBeenCalledTimes(1));
  expect(saveSwarmConfigResponse).toHaveBeenCalledWith(expect.arrayContaining([expect.objectContaining({ hw_id: 2, follow: 1, offset_x: 8 })]),
    { commit: false, revision: 'revision-1' });
  await waitFor(() => expect(saveButton()).toBeEnabled());
});

test('the formation workspace does not offer repository publishing', async () => {
  renderPage(); await selectFollower();
  expect(screen.queryByRole('button', {name:/repo|publish/i})).not.toBeInTheDocument();
  expect(saveButton()).toBeDisabled();
});

test('unknown reachability needs just one deliberate publication and separate adoption readback', async () => {
  renderPage(); await editNorth(); await confirmApply();
  await waitFor(() => expect(saveSwarmConfigResponse).toHaveBeenCalledTimes(1));
  expect(saveSwarmConfigResponse.mock.calls[0][1]).toEqual({ commit: false, revision: 'revision-1' });
  expect(screen.queryByRole('button', { name: 'Apply anyway' })).toBeNull();
});

test('revision conflicts retain the draft and do not report success', async () => {
  const consoleError = jest.spyOn(console, 'error').mockImplementation(() => {});
  saveSwarmConfigResponse.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Formation changed; refresh and review.' } } });
  renderPage(); await editNorth(); await confirmApply();
  await screen.findAllByText('Formation changed; refresh and review.');
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(8);
  expect(toast.success).not.toHaveBeenCalled(); expect(saveProjectConfiguration).not.toHaveBeenCalled();
  consoleError.mockRestore();
});

test('a matching browser draft survives remount without operational writes', async () => {
  const view = renderPage(); await editNorth('11'); view.unmount();
  renderPage(); await selectFollower();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(11);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('Saved plan entry keeps the browser draft optional and restores it without changing roles', async () => {
  const view = renderPage(); await editNorth('11'); view.unmount();
  renderPage('/swarm-design?tab=formation&plan=saved');
  await selectFollower();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(6);
  const recovery = screen.getByRole('group', { name: 'Unsaved draft' });
  expect(recovery).not.toHaveAttribute('open');
  fireEvent.click(screen.getByText('Unsaved draft'));
  fireEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(11);
  expect(screen.getByLabelText('Follows')).toHaveValue('1');
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(6);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('an already-applied old draft does not show a conflict', async () => {
  const view = renderPage(); await editNorth('11'); view.unmount();
  server = { ...server, revision: 'applied-revision', assignments: initialAssignments.map(row => ({ ...row, offset_x: row.hw_id === 2 ? 11 : 0 })) };
  renderPage('/swarm-design?tab=formation&plan=saved'); await selectFollower();
  expect(screen.queryByText('Unsaved draft')).not.toBeInTheDocument();
  expect(screen.queryByText(/previous draft differs/)).not.toBeInTheDocument();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(11);
});

test('discarding recovery keeps the saved plan on the next visit', async () => {
  const view = renderPage(); await editNorth('11'); view.unmount();
  const utils = renderPage('/swarm-design?tab=formation&plan=saved'); await selectFollower();
  fireEvent.click(screen.getByText('Unsaved draft'));
  fireEvent.click(screen.getByRole('button', { name: 'Discard draft' }));
  expect(screen.queryByText('Unsaved draft')).not.toBeInTheDocument();
  utils.unmount(); renderPage(); await selectFollower();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(6);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('legacy browser arrays restore as drafts rather than default independent leaders', async () => {
  const view = renderPage(); await editNorth('11'); view.unmount();
  const key = Object.keys(window.localStorage).find(item => item.startsWith('mds.swarmDesign.draft.'));
  window.localStorage.setItem(key, JSON.stringify(JSON.parse(window.localStorage.getItem(key)).assignments));
  renderPage(); await selectFollower();
  fireEvent.click(screen.getByText('Unsaved draft'));
  fireEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(11);
  expect(screen.getByLabelText('Follows')).toHaveValue('1');
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('cluster overview and view changes do not change flight scope or save', async () => {
  renderPage(); await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: /All clusters/ }));
  expect(screen.getByText(/Open formation/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Side' }));
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled(); expect(saveProjectConfiguration).not.toHaveBeenCalled();
});

test('inactive aircraft adopt the plan at Swarm start and do not look out of sync', async () => {
  getSwarmDesignStatusResponse.mockResolvedValue({ data: { revision: 'revision-1', nodes: [
    { hw_id: '1', status: 'inactive' }, { hw_id: '2', status: 'inactive' },
  ] } });
  renderPage();
  const summary = await screen.findByText('Load on Swarm start · 2 aircraft');
  fireEvent.click(summary);
  expect(screen.getByText('SCOUT · Next start')).toBeVisible();
  expect(screen.queryByText(/Live formation/)).toBeNull();
});

test('aircraft acknowledgements distinguish unreachable from applied', async () => {
  getSwarmDesignStatusResponse.mockResolvedValue({ data: { revision: 'revision-1', nodes: [
    { hw_id: '1', status: 'applied', applied_revision: 'revision-1' }, { hw_id: '2', status: 'not_reachable' },
  ] } });
  renderPage();
  const status = await screen.findByLabelText('Aircraft formation acknowledgement');
  expect(status).toHaveTextContent('SCOUT · Synced');
  expect(status).toHaveTextContent('NET-LEADER · Runtime unknown');
  expect(status).not.toHaveTextContent('NET-LEADER · Synced');
});

test('saving a formation updates only its project and leaves Apply available', async () => {
  saveProjectConfiguration.mockImplementationOnce(async (_id, data) =>
    projectConfig(data.fleet, data.swarm.map(row => ({ ...row, hw_id: String(row.hw_id), follow: String(row.follow) }))));
  renderPage(); await editNorth('9'); fireEvent.click(saveButton());
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith('station',
    expect.objectContaining({origin:null, fleet:expect.any(Array),swarm:expect.arrayContaining([
      expect.objectContaining({hw_id:2,offset_x:9})])}), '"project-rev"'));
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(screen.getByText('Project saved',{exact:true})).toBeVisible();
  expect(screen.getByText('Not applied to station')).toBeVisible();
  expect(applyButton()).toBeEnabled();
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('a project with different members cannot silently replace the saved formation', async () => {
  const response = await getSavedConfiguration();
  response.data.configuration.payload.data.fleet = [{ hw_id: 1, pos_id: 1 }];
  response.data.configuration.payload.data.swarm = [initialAssignments[0]];
  renderPage(); await editNorth();
  expect(await screen.findByText(/project and station aircraft differ/i)).toBeInTheDocument();
  expect(saveButton()).toBeDisabled();
});

async function openProjectPlan(label = 'Open saved project formation') {
  const files = within(screen.getByLabelText('Secondary page actions'));
  fireEvent.click(await files.findByRole('button', { name: label }));
  const dialog = await screen.findByRole('dialog', { name: 'Open project formation?' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Open formation' }));
}

async function selectProjectAircraft(name) {
  const row = await screen.findByRole('group', { name: `${name} formation controls` });
  fireEvent.click(within(row).getByRole('button', { name: new RegExp(`^(?!Actions for|.*station settings).*${name}`) }));
}

test('project-only offline aircraft can start a formation before any station membership exists', async () => {
  const fleet = [{ hw_id: 4, pos_id: 4, callsign: 'Surveyor' }, { hw_id: 5, pos_id: 5, callsign: 'Rover' }];
  getFleetConfigResponse.mockResolvedValue({ data: [] });
  server = { ...server, assignments: [] };
  getSavedConfiguration.mockResolvedValue(projectConfig(fleet, []));
  saveProjectConfiguration.mockImplementationOnce(async (_id, data) => projectConfig(fleet, data.swarm, '"saved-rev"'));

  renderPage();
  await openProjectPlan('Open project formation');
  await selectProjectAircraft('Rover');
  expect(screen.getByRole('navigation', { name: 'Formation aircraft' })).toHaveTextContent('Surveyor');
  expect(applyButton()).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Capture positions' })).toBeDisabled();
  await waitFor(() => expect(saveButton()).toBeEnabled());
  fireEvent.click(saveButton());
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith('station',
    expect.objectContaining({ fleet, swarm: [
      expect.objectContaining({ hw_id: 4, follow: 0 }), expect.objectContaining({ hw_id: 5, follow: 0 }),
    ] }), '"project-rev"'));
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  expect(previewSwarmCaptureResponse).not.toHaveBeenCalled();
});

test('a different saved formation round trips without replacing the live roster or its explicit To', async () => {
  const fleet = [
    { hw_id: 1, pos_id: 1, callsign: 'SCOUT' },
    { hw_id: 7, pos_id: 7, callsign: 'MAPPER' },
    { hw_id: 8, pos_id: 8, callsign: 'SPARE' },
  ];
  const saved = [initialAssignments[0],
    { hw_id: 7, follow: 1, offset_x: 15, offset_y: 1, offset_z: 0, frame: 'body' }];
  getSavedConfiguration.mockResolvedValue(projectConfig(fleet, saved));
  saveProjectConfiguration.mockImplementationOnce(async (_id, data) => {
    const response = projectConfig(fleet, data.swarm, '"saved-rev"');
    getSavedConfiguration.mockResolvedValue(response);
    return response;
  });
  mockUseRuntimeControls = true;
  fetchGcsResource.mockImplementation(async route => ({ data: route === '/api/v1/swarm/runtime/preview' ? {
    runtime_mode: 'SITL', revision: 'revision-1', clusters: [{ cluster_id: '1', members: initialAssignments.map(row => ({
      ...row, hw_id: String(row.hw_id), callsign: row.hw_id === 1 ? 'SCOUT' : 'NET-LEADER',
      follow: String(row.follow), available: true, armed: false, landed_state: 1,
    })) }],
  } : null }));

  const view = renderPage('/swarm-design');
  const scope = await screen.findByRole('button', { name: 'Choose command aircraft' });
  await waitFor(() => expect(scope).toHaveAttribute('data-recipient-count', '2'));
  fireEvent.click(scope);
  const targetDialog = within(screen.getByRole('dialog', { name: 'Command aircraft' }));
  fireEvent.click(targetDialog.getByRole('checkbox', { name: 'Include SCOUT (H1)' }));
  fireEvent.click(targetDialog.getByRole('button', { name: 'Use 1 aircraft' }));
  expect(scope).toHaveAttribute('title', 'Command recipients: NET-LEADER');
  const storedTargets = { ...window.sessionStorage };

  fireEvent.click(screen.getByRole('tab', { name: 'Design Swarm' }));
  await selectFollower();
  await openProjectPlan();
  await selectProjectAircraft('MAPPER');
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(15);
  expect(screen.queryByRole('button', { name: 'NET-LEADER, formation position' })).not.toBeInTheDocument();
  expect(screen.getByRole('navigation', { name: 'Formation aircraft' })).not.toHaveTextContent('SPARE');
  expect(applyButton()).toBeDisabled();
  fireEvent.change(screen.getByRole('spinbutton', { name: 'offset_x metres' }), { target: { value: '18' } });
  view.unmount();

  const utils = renderPage();
  await selectFollower();
  fireEvent.click(await screen.findByText('Unsaved draft'));
  fireEvent.click(screen.getByRole('button', { name: 'Restore draft' }));
  await selectProjectAircraft('MAPPER');
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(18);
  expect(applyButton()).toBeDisabled();
  fireEvent.click(saveButton());
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith('station',
    expect.objectContaining({ fleet, swarm: [initialAssignments[0],
      { hw_id: 7, follow: 1, offset_x: 18, offset_y: 1, offset_z: 0, frame: 'body' }] }), '"project-rev"'));
  await waitFor(() => expect(saveButton()).toBeDisabled());

  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Choose command aircraft' }))
    .toHaveAttribute('title', 'Command recipients: NET-LEADER'));
  expect({ ...window.sessionStorage }).toEqual(storedTargets);
  expect(server.assignments).toEqual(initialAssignments);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  expect(postGcsResource).not.toHaveBeenCalled();
  utils.unmount();

  renderPage();
  await selectFollower();
  await openProjectPlan();
  await selectProjectAircraft('MAPPER');
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(18);
  expect(applyButton()).toBeDisabled();
});

test('separate Revert icon is confirmed, local-only and undoable', async () => {
  renderPage(); await editNorth('9'); fireEvent.click(screen.getByRole('button', { name: 'Revert to saved plan' }));
  const dialog = await screen.findByRole('dialog', { name: 'Revert to saved plan?' });
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Revert draft' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(6);
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('planning and capture do not implicitly revert the current draft', async () => {
  renderPage(); await editNorth('9');
  const source = screen.getByRole('group', { name: 'Formation starting point' });
  expect(within(source).queryByRole('button', { name: /Revert/ })).not.toBeInTheDocument();
  fireEvent.click(within(source).getByRole('button', { name: 'Edit layout' }));
  expect(screen.getByRole('region', { name: 'Formation editor' })).toHaveFocus();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  fireEvent.click(within(source).getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalled());
  const dialog = screen.getByRole('dialog', { name: 'Capture current spacing' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('Revert remains visible but disabled when the plan has no edits', async () => {
  renderPage(); await selectFollower();
  expect(screen.getByRole('button', { name: 'Revert to saved plan' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Revert to saved plan' })).toBeDisabled();
});

test('Four views share the selected draft without dispatching or publishing', async () => {
  renderPage(); await editNorth('7');
  fireEvent.click(screen.getByText('View options'));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Four views' }));
  for (const title of ['Top', 'Front', 'Side', '3D']) expect(screen.getByLabelText(`${title} panel`)).toBeVisible();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(7);
  fireEvent.click(screen.getByRole('button', { name: 'Expand Top view' }));
  expect(screen.getByLabelText('Front panel')).not.toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Restore four views' }));
  expect(screen.getByLabelText('Front panel')).toBeVisible();
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('a stale project save keeps the draft for review and makes no operational writes', async () => {
  saveProjectConfiguration.mockRejectedValueOnce({response:{status:409}});
  renderPage(); await editNorth('9'); fireEvent.click(saveButton());
  expect(await screen.findByText(/Project changed/)).toBeInTheDocument();
  expect(screen.getByRole('spinbutton',{name:'offset_x metres'})).toHaveValue(9);
  expect(saveButton()).toBeDisabled();
  fireEvent.click(screen.getByRole('button',{name:'Reload project'}));
  await waitFor(() => expect(saveButton()).toBeEnabled());
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('missing names use hardware IDs and never invent a position ID', async () => {
  getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: 1 }, { hw_id: 2, pos_id: 9 }] });
  renderPage();
  expect((await screen.findAllByRole('button', { name: 'H1, leader origin' }))[0]).toBeInTheDocument();
  expect(screen.getAllByRole('button', { name: 'P9 · H2, formation position' })[0]).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole('button', { name: 'P9 · H2, formation position' })[0]);
  expect(screen.getByLabelText('Aircraft spacing')).toHaveTextContent('H2 · P9');
  fireEvent.click(screen.getAllByRole('button', { name: 'H1, leader origin' })[0]);
  expect(screen.getByLabelText('Aircraft spacing')).not.toHaveTextContent('P1');
});

test.each(['SITL', 'REAL', 'sitl'])('Design Capture respects the Operate subset in %s', async mode => {
  fetchGcsResource.mockResolvedValue({ data: { runtime_mode: mode } });
  const context = JSON.stringify([`mds-swarm:${getBackendURL()}:${mode.toUpperCase()}`, '1', 'operator']);
  window.sessionStorage.setItem(`mds:swarm-targets:v1:${context}`, JSON.stringify({ version: 1, ids: ['2'] }));
  renderPage(); await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalledWith(
    expect.objectContaining({ target_hw_ids: ['2'] }), expect.anything()));
});

test('Design can capture with the station mode already loaded and no second preview', async () => {
  render(<MemoryRouter><SwarmDesign runtimeMode="sitl" /></MemoryRouter>);
  fireEvent.click(screen.getByRole('tab', { name: 'Design Swarm' }));
  await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1));
  expect(fetchGcsResource).not.toHaveBeenCalled();
});

test('a lost mode read retries once and an unknown station offers a real Retry control', async () => {
  fetchGcsResource.mockRejectedValueOnce({ code: 'ECONNABORTED' }).mockResolvedValueOnce({ data: {} });
  renderPage(); await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  const retry = await screen.findByRole('button', { name: 'Retry' });
  expect(fetchGcsResource).toHaveBeenCalledTimes(2);
  expect(previewSwarmCaptureResponse).not.toHaveBeenCalled();
  fireEvent.click(retry);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Use capture' })).toBeEnabled());
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('Capture is frozen, local, undoable and guards the later explicit Apply', async () => {
  renderPage(); await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalled());
  const dialog = screen.getByRole('dialog', { name: 'Capture current spacing' });
  await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeEnabled());
  expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1);
  fireEvent.click(within(dialog).getByText('Adjust formation'));
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Leader-relative' }));
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Same height' }));
  fireEvent.change(within(dialog).getByRole('combobox', { name: /Leader/ }), { target: { value: '2' } });
  expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Use capture' }));
  expect(screen.getByText(/Draft capture/)).toBeInTheDocument();
  expect(screen.getByLabelText('Aircraft spacing')).toHaveTextContent('NET-LEADER');
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(screen.queryByText(/Draft capture/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Redo formation edit' }));
  expect(screen.getByText(/Draft capture/)).toBeInTheDocument();
  await confirmApply();
  expect(saveSwarmConfigResponse).toHaveBeenCalledWith(expect.arrayContaining([
    expect.objectContaining({ hw_id: 2, follow: 0 }), expect.objectContaining({ hw_id: 1, follow: 2, offset_x: -9, offset_y: -2 }),
  ]), { commit: false, revision: 'revision-1', requireInactiveHwIds: ['1', '2'] });
});

test('Capture errors preserve the existing draft and Refresh is explicit', async () => {
  previewSwarmCaptureResponse.mockRejectedValueOnce({ response: { data: { detail: { code: 'position_stale', hw_id: '2', message: 'Position is stale.' } } } });
  renderPage(); await editNorth('8');
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalled());
  const dialog = screen.getByRole('dialog', { name: 'Capture current spacing' });
  await within(dialog).findByText('NET-LEADER · Position is stale.');
  expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeDisabled();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(8);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Refresh' }));
  await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeEnabled());
  expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(2);
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(8);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('captured draft recovery preserves the inactive guard and headings', async () => {
  const view = renderPage(); await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalled());
  const dialog = screen.getByRole('dialog', { name: 'Capture current spacing' });
  await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeEnabled());
  fireEvent.click(within(dialog).getByRole('button', { name: 'Use capture' }));
  view.unmount();
  renderPage(); await selectFollower();
  expect(screen.getByText(/Draft capture/)).toBeInTheDocument();
  expect(screen.getByLabelText(/Preview heading/)).toHaveValue(90);
  await confirmApply();
  expect(saveSwarmConfigResponse.mock.calls[0][1].requireInactiveHwIds).toEqual(['1', '2']);
});

test('changing frozen NED capture to Body rejects missing heading without resampling', async () => {
  const response = await previewSwarmCaptureResponse();
  previewSwarmCaptureResponse.mockClear();
  previewSwarmCaptureResponse.mockResolvedValueOnce({ data: { ...response.data,
    observations: { ...response.data.observations,
      1: { ...response.data.observations[1], heading_deg: null } },
  } });
  renderPage(); await selectFollower();
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalled());
  const dialog = screen.getByRole('dialog', { name: 'Capture current spacing' });
  await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeEnabled());
  fireEvent.click(within(dialog).getByText('Adjust formation'));
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Leader-relative' }));
  expect(within(dialog).getByText('SCOUT · heading unavailable. Refresh capture.')).toBeInTheDocument();
  expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeDisabled();
  expect(previewSwarmCaptureResponse).toHaveBeenCalledTimes(1);
  fireEvent.click(within(dialog).getByRole('radio', { name: 'Geographic' }));
  expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeEnabled();
});

test('a partial observation response cannot be used as a full cluster capture', async () => {
  const response = await previewSwarmCaptureResponse();
  previewSwarmCaptureResponse.mockClear();
  previewSwarmCaptureResponse.mockResolvedValueOnce({ data: { ...response.data,
    observations: { 1: response.data.observations[1] },
  } });
  renderPage(); await editNorth('8');
  fireEvent.click(screen.getByRole('button', { name: 'Capture positions' }));
  await waitFor(() => expect(previewSwarmCaptureResponse).toHaveBeenCalled());
  const dialog = screen.getByRole('dialog', { name: 'Capture current spacing' });
  await within(dialog).findByText('Selected aircraft and their references were not captured. Refresh before using it.');
  expect(within(dialog).getByRole('button', { name: 'Use capture' })).toBeDisabled();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(8);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('partial To Capture updates three rows, preserves the fourth and restores the same partial draft', async () => {
  const four = [...initialAssignments,
    { ...initialAssignments[1], hw_id: 3, offset_x: -6 },
    { ...initialAssignments[1], hw_id: 4, offset_x: -10, extension: { zero: 0, enabled: false, absent: null } }];
  const fleet = four.map(row => ({ hw_id: row.hw_id, pos_id: row.hw_id, callsign: `Aircraft ${row.hw_id}` }));
  server.assignments = four;
  getFleetConfigResponse.mockResolvedValue({ data: fleet });
  getSavedConfiguration.mockResolvedValue(projectConfig(fleet, four));
  previewSwarmCaptureResponse.mockResolvedValue({ data: {
    capture_id: 'partial-capture', captured_at_ms: Date.now(), revision: 'revision-1', cluster_id: '1',
    saved: false, commands_sent: false, recommended_height_mode: 'level', flight_state: 'grounded',
    captured_hw_ids: ['1', '2', '3'], reference_hw_ids: [], unchanged_hw_ids: ['4'],
    observations: Object.fromEntries(['1', '2', '3'].map((id, index) => [id, {
      north_m: index * 8, east_m: index * 3, planned_up_m: 0, heading_deg: 90,
    }])),
  } });
  const view = renderPage('/swarm-design?capture=1&drone=1&capture_targets=1&target_hw_ids=1&target_hw_ids=2&target_hw_ids=3');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Use capture' })).toBeEnabled());
  expect(previewSwarmCaptureResponse.mock.calls[0][0].target_hw_ids).toEqual(['1', '2', '3']);
  expect(screen.getByRole('button', { name: 'Aircraft 4 unchanged' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Use capture' }));
  const draft = JSON.parse(localStorage.getItem('mds-swarm-design-draft'));
  // Read the stored draft independently of the visible success feedback.
  const stored = draft || Object.keys(localStorage).map(key => JSON.parse(localStorage.getItem(key))).find(value => value.capture?.captureId === 'partial-capture');
  expect(stored.capture.hwIds).toEqual(['1', '2', '3']);
  expect(stored.assignments[3]).toMatchObject({ hw_id: '4', follow: '1', offset_x: -10, extension: four[3].extension });
  view.unmount();
  renderPage();
  await screen.findByText(/Draft capture/);
  await confirmApply();
  const [saved, options] = saveSwarmConfigResponse.mock.calls[0];
  expect(saved[3]).toEqual(four[3]);
  expect(saved[1]).toMatchObject({ hw_id: 2, offset_x: 8, offset_y: 3 });
  expect(options.requireInactiveHwIds).toEqual(['1', '2', '3']);
});

function useBranchedFormation() {
  const assignments = [
    { hw_id: 1, follow: 0, offset_x: 0, offset_y: 0, offset_z: 0, frame: 'ned' },
    { hw_id: 2, follow: 1, offset_x: 6, offset_y: 2, offset_z: 1, frame: 'body', extensions: { custom: false } },
    { hw_id: 3, follow: 2, offset_x: 3, offset_y: -2, offset_z: 2, frame: 'ned' },
    { hw_id: 4, follow: 0, offset_x: 0, offset_y: 0, offset_z: 0, frame: 'ned' },
  ];
  const fleet = assignments.map(({ hw_id }) => ({ hw_id, pos_id: hw_id }));
  server.assignments = assignments;
  getFleetConfigResponse.mockResolvedValue({ data: fleet });
  getSavedConfiguration.mockResolvedValue(projectConfig(fleet, assignments));
  return assignments;
}
const browserDraft = () => JSON.parse(window.localStorage.getItem(
  Object.keys(window.localStorage).find(key => key.startsWith('mds.swarmDesign.draft.v2:')),
)).assignments;

test('Make leader reverses a branch in one local undo step and keeps selection in the drawing', async () => {
  const original = useBranchedFormation();
  renderPage();
  fireEvent.click((await screen.findAllByRole('button', { name: 'P2 · H2, formation position' }))[0]);
  fireEvent.click(screen.getByRole('button', { name: 'Make leader' }));
  expect(screen.getByLabelText('Follows')).toHaveValue('0');
  expect(screen.getByRole('button', { name: 'P2 · H2, leader origin' })).toBeVisible();
  const changed = browserDraft();
  expect(changed.find(row => row.hw_id === '1').follow).toBe('2');
  expect(changed.find(row => row.hw_id === '3').follow).toBe('2');
  expect(changed.find(row => row.hw_id === '2').extensions).toEqual({ custom: false });
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(browserDraft().map(row => Number(row.follow))).toEqual(original.map(row => row.follow));
  expect(screen.getByLabelText('Follows')).toHaveValue('1');
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('aircraft menu selects the exact follower and focuses the existing Follows control', async () => {
  useBranchedFormation();
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: 'Actions for P2 · H2' }));
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Follow…' }));
  const follow = screen.getByLabelText('Follows');
  expect(follow).toHaveFocus();
  expect(follow).toHaveValue('1');
  fireEvent.change(follow, { target: { value: '4' } });
  expect(await screen.findByRole('dialog', { name: 'Join this formation?' })).toBeVisible();
  expect(browserDraft().find(row => row.hw_id === '2').follow).toBe('1');
});

test('an incoming Make leader action focuses the exact aircraft without changing the draft', async () => {
  const original = useBranchedFormation();
  renderPage({ pathname: '/swarm-design', state: { aircraftIntent: { id: '2', action: 'leader' } } });
  const button = await screen.findByRole('button', { name: 'Make leader' });
  expect(button).toHaveFocus();
  expect(screen.getByLabelText('Follows')).toHaveValue('1');
  expect(browserDraft().map(row => Number(row.follow))).toEqual(original.map(row => row.follow));
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('branch order and the draft relationship agree in the fleet roster and top view', async () => {
  useBranchedFormation();
  renderPage();
  const top = await screen.findByRole('group', { name: 'Editable swarm top view' });
  fireEvent.click(await within(top).findByRole('button', { name: 'P2 · H2, formation position' }));
  const roster = screen.getByRole('navigation', { name: 'Formation aircraft' });
  const rows = within(roster).getAllByRole('group', { name: /formation controls$/ });
  expect(rows.slice(0, 3).map(row => row.getAttribute('aria-label'))).toEqual([
    'P1 · H1 formation controls', 'P2 · H2 formation controls', 'P3 · H3 formation controls',
  ]);
  expect(rows[0]).toHaveClass('is-upstream');
  expect(rows[2]).toHaveClass('is-downstream');
  expect(within(top).getByRole('button', { name: 'P1 · H1, leader origin' })).toHaveClass('is-upstream');
  expect(within(top).getByRole('button', { name: 'P3 · H3, formation position' })).toHaveClass('is-downstream');
  const edges = within(top).getAllByRole('presentation');
  expect(edges.filter(edge => edge.classList.contains('is-upstream'))).toHaveLength(1);
  expect(edges.filter(edge => edge.classList.contains('is-downstream'))).toHaveLength(1);
});

test('Separate retains dependents and aligns the drawing with its new independent group', async () => {
  useBranchedFormation();
  renderPage();
  fireEvent.click((await screen.findAllByRole('button', { name: 'P2 · H2, formation position' }))[0]);
  fireEvent.click(screen.getByRole('button', { name: 'Separate formation' }));
  const canvas = screen.getByRole('group', { name: 'Editable swarm top view' });
  expect(within(canvas).getByRole('button', { name: 'P2 · H2, leader origin' })).toBeVisible();
  expect(within(canvas).getByRole('button', { name: 'P3 · H3, formation position' })).toBeVisible();
  expect(within(canvas).queryByRole('button', { name: 'P1 · H1, leader origin' })).not.toBeInTheDocument();
  expect(browserDraft().find(row => row.hw_id === '3').follow).toBe('2');
  expect(browserDraft().find(row => row.hw_id === '1').follow).toBe('0');
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(screen.getByLabelText('Follows')).toHaveValue('1');
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('Add aircraft requires explicit spacing and a preview, with cancel and one-step undo', async () => {
  useBranchedFormation();
  renderPage();
  await screen.findByRole('combobox', { name: 'Add aircraft to formation' });
  fireEvent.change(screen.getByRole('combobox', { name: 'Add aircraft to formation' }), { target: { value: '4' } });
  let dialog = await screen.findByRole('dialog', { name: 'Join this formation?' });
  expect(within(dialog).getByRole('button', { name: 'Use spacing' })).toBeDisabled();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
  expect(browserDraft().find(row => row.hw_id === '4').follow).toBe('0');
  fireEvent.change(screen.getByRole('combobox', { name: 'Add aircraft to formation' }), { target: { value: '4' } });
  dialog = await screen.findByRole('dialog', { name: 'Join this formation?' });
  for (const [label, value] of [['North, metres', '8'], ['East, metres', '-3'], ['Above, metres', '0']]) {
    fireEvent.change(within(dialog).getByRole('spinbutton', { name: label }), { target: { value } });
  }
  expect(within(dialog).getByRole('group', { name: 'Capture top view' })).toBeVisible();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Use spacing' }));
  expect(screen.getByLabelText('Follows')).toHaveValue('1');
  expect(browserDraft().find(row => row.hw_id === '4')).toEqual(expect.objectContaining({ follow: '1', offset_x: 8, offset_y: -3, offset_z: 0 }));
  fireEvent.click(screen.getByRole('button', { name: 'Undo formation edit' }));
  expect(browserDraft().find(row => row.hw_id === '4').follow).toBe('0');
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('station Apply never treats old formation acknowledgements as confirmation of the new plan', async () => {
  getSwarmDesignStatusResponse.mockResolvedValue({ data: { revision: 'revision-1', nodes: [{ hw_id: '1', status: 'applied' }] } });
  saveSwarmConfigResponse.mockImplementationOnce(async assignments => {
    server = { revision: 'revision-2', assignments };
    const application = { revision: server.revision, nodes: [{ hw_id: '1', status: 'pending' }, { hw_id: '2', status: 'not_reachable' }] };
    getSwarmDesignStatusResponse.mockResolvedValue({ data: application });
    return { data: { status: 'success', config: server, application } };
  });
  renderPage(); await editNorth('10'); await confirmApply();
  expect(await screen.findByText('Applied to station')).toBeVisible();
  expect(screen.queryByText('Running Swarm · 2/2 active')).not.toBeInTheDocument();
  expect(screen.getByText('Swarm reports')).toBeVisible();
  expect(toast.success).not.toHaveBeenCalled();
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
});

test('station read failure stays inline and retry does not publish or clear the draft', async () => {
  getSwarmConfigResponse.mockRejectedValueOnce(new Error('offline'));
  renderPage();
  const issue = await screen.findByText('Station formation unavailable');
  expect(toast.error).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(issue).not.toBeInTheDocument());
  expect(getSwarmConfigResponse).toHaveBeenCalledTimes(2);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
});

test('a different saved formation cannot confirm Save to project or erase the open draft', async () => {
  saveProjectConfiguration.mockImplementationOnce(async () => getSavedConfiguration());
  renderPage();
  await editNorth('12');
  fireEvent.click(saveButton());
  await screen.findByText(/Save unconfirmed/);
  expect(saveButton()).not.toHaveAttribute('data-action-state', 'success');
  expect(browserDraft()[1].offset_x).toBe('12');
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('station readback resolves a lost Apply reply without replaying the write or confirming stale members', async () => {
  saveSwarmConfigResponse.mockImplementationOnce(async assignments => {
    server = { revision: 'confirmed', assignments };
    getSwarmDesignStatusResponse.mockResolvedValue({ data: { revision: 'confirmed', nodes: [
      { hw_id: '1', status: 'applied', applied_revision: 'confirmed' },
      { hw_id: '2', status: 'applied', applied_revision: 'revision-1' },
      { hw_id: '99', status: 'applied', applied_revision: 'confirmed' },
    ] } });
    throw Object.assign(new Error('Network Error'), { code: 'ECONNABORTED' });
  });
  renderPage();
  await editNorth('11');
  await confirmApply();
  expect(await screen.findByText('Running Swarm · 1/2 active')).toBeVisible();
  expect(applyButton()).toHaveAttribute('data-action-state', 'success');
  expect(saveSwarmConfigResponse).toHaveBeenCalledTimes(1);
  expect(getSwarmConfigResponse).toHaveBeenCalledTimes(2);
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
});

test('different station readback retains the draft and keeps Apply unconfirmed', async () => {
  saveSwarmConfigResponse.mockImplementationOnce(async assignments => ({
    data: { status: 'success', config: { revision: 'revision-2', assignments } },
  }));
  renderPage();
  await editNorth('12');
  await confirmApply();
  expect(await screen.findByText('Apply unconfirmed')).toBeVisible();
  expect(applyButton()).toHaveAttribute('data-action-state', 'error');
  expect(screen.getByText('Not applied to station')).toBeVisible();
  expect(browserDraft()[1].offset_x).toBe('12');
  expect(saveSwarmConfigResponse).toHaveBeenCalledTimes(1);
});

test('adjusted capture stays local until Save to project and carries its inactive guard into Apply', async () => {
  renderPage('/swarm-design?capture=1');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Use capture' })).toBeEnabled());
  const dialog = within(screen.getByRole('dialog', { name: 'Capture current spacing' }));
  const use = dialog.getByRole('button', { name: 'Use capture' });
  fireEvent.click(dialog.getByText('Adjust formation'));
  fireEvent.change(await dialog.findByRole('spinbutton', { name: 'East, metres' }), { target: { value: '-3.75' } });
  fireEvent.click(use);
  expect(browserDraft()[1].offset_y).toBe(-3.75);
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  fireEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toHaveAttribute('data-action-state', 'success'));
  expect(saveProjectConfiguration.mock.calls[0][1].swarm[1].offset_y).toBe(-3.75);
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
  await confirmApply();
  await waitFor(() => expect(applyButton()).toHaveAttribute('data-action-state', 'success'));
  expect(saveSwarmConfigResponse.mock.calls[0][1].requireInactiveHwIds).toEqual(['1', '2']);
  expect(server.assignments[1].offset_y).toBe(-3.75);
});

test('a lost Save reply resolves from project readback without publishing or replaying the write', async () => {
  renderPage();
  await editNorth('9');
  saveProjectConfiguration.mockImplementationOnce(async (_id, data) => {
    getSavedConfiguration.mockResolvedValueOnce(projectConfig(data.fleet, data.swarm, '"written"'));
    throw Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' });
  });
  fireEvent.click(saveButton());
  expect(await screen.findByText('Project saved', { exact: true })).toBeVisible();
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
  expect(applyButton()).toBeEnabled();
  expect(saveSwarmConfigResponse).not.toHaveBeenCalled();
});

test('Check station verifies a delayed write without submitting it again', async () => {
  saveSwarmConfigResponse.mockResolvedValueOnce({ data: { status: 'success', config: { revision: 'later' } } });
  renderPage();
  await editNorth('12');
  await confirmApply();
  const check = await screen.findByRole('button', { name: 'Check station' });
  server = { revision: 'later', assignments: saveSwarmConfigResponse.mock.calls[0][0] };
  fireEvent.click(check);
  expect(await screen.findByText('Applied to station')).toBeVisible();
  expect(saveSwarmConfigResponse).toHaveBeenCalledTimes(1);
});

test.each(['Project', 'Station'])('%s validation refusal preserves the draft and explains capture incompatibility', async target => {
  const write = target === 'Project' ? saveProjectConfiguration : saveSwarmConfigResponse;
  write.mockRejectedValueOnce({ response: { status: 422, data: { detail: [{ loc: ['body', 'assignments', 1, 'ground_capture', 'proof'] }] } } });
  renderPage();
  await editNorth('9');
  if (target === 'Project') fireEvent.click(saveButton());
  else await confirmApply();
  expect(await screen.findByText(target + ' rejected the formation')).toBeVisible();
  expect(screen.getByText(/dashboard and station versions match/)).toBeVisible();
  expect(screen.queryByText(/unconfirmed/i)).toBeNull();
  expect(screen.getByRole('spinbutton', { name: 'offset_x metres' })).toHaveValue(9);
  expect(write).toHaveBeenCalledTimes(1);
});
