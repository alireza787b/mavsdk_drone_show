import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import FleetOpsPage from './FleetOpsPage';
import useFetch from '../hooks/useFetch';
import { findCurrentEnrolledCandidate, readAircraftConnections } from '../services/fleetEnrollmentApiService';
import { applyFleetGitSyncResponse, dryRunFleetGitSyncResponse, getFleetGitOperationResponse, GCS_ROUTE_KEYS } from '../services/gcsApiService';

jest.mock('../hooks/useFetch');
jest.mock('../contexts/AuthContext', () => ({ useAuth: () => ({
  dashboardAuthEnabled: true, authenticated: true, user: { account_id: 'pilot' }, role: 'operator',
}) }));
jest.mock('../services/fleetEnrollmentApiService');
jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'),
  applyFleetGitSyncResponse: jest.fn(), dryRunFleetGitSyncResponse: jest.fn(), getFleetGitOperationResponse: jest.fn(),
}));

const gcs = { branch: 'main', commit: 'abcde123456', remote_url: 'https://github.com/demo/demo' };
function props() {
  const nodes = [
    { pos_id: 1, hw_id: '21', branch: 'field', commit: gcs.commit, status: 'synced', in_sync_with_gcs: true },
    { pos_id: 2, hw_id: '22', branch: 'main', commit: '111111111', status: 'synced', in_sync_with_gcs: false },
    { pos_id: 3, hw_id: '23', status: 'unknown', commit: 'unknown', in_sync_with_gcs: false },
    { pos_id: 4, hw_id: '24', status: 'synced', commit: gcs.commit, in_sync_with_gcs: true },
  ];
  return { gitStatusOverride: { gcs_status: gcs, git_status: Object.fromEntries(nodes.map(n => [n.hw_id, n])) },
    heartbeatOverride: { timestamp: Date.now(), heartbeats: nodes.map(n => ({ ...n, last_heartbeat: Date.now(), online: n.pos_id < 4, runtime_mode: 'real' })) },
    nodeBootStatusOverride: { nodes: {} }, operatorId: 'pilot' };
}
function status(phase = 'review', eligible = ['21','22'], blocked = []) {
  const byState = { review: 'ready', applying: 'applying', verifying: 'verifying', completed: 'verified', failed: 'unconfirmed' };
  return { operation_id: 'git-sync-1', preview_id: 'git-sync-1', target_branch: 'main', target_commit: gcs.commit, phase,
    started_at: 1000, updated_at: 2000, completed_at: phase === 'completed' ? 2000 : null,
    target_counts: { total: eligible.length + blocked.length, ready: eligible.length, blocked: blocked.length,
      verified: phase === 'completed' ? eligible.length : 0, unconfirmed: phase === 'failed' ? eligible.length : 0 },
    per_aircraft_state: Object.fromEntries([...eligible, ...blocked].map(id => [id, { hw_id: id, pos_id: Number(id) - 20,
      state: blocked.includes(id) ? 'blocked' : byState[phase], error_code: blocked.includes(id) ? 'offline' : null }])) };
}
function view(route = '/fleet-ops', override = props()) {
  return render(<MemoryRouter initialEntries={[route]} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <FleetOpsPage {...override} /></MemoryRouter>);
}
function eligiblePreview(eligible = ['21','22'], blocked = []) {
  dryRunFleetGitSyncResponse.mockResolvedValue({ data: { ...status('review',eligible,blocked), job_id: 'git-sync-1', confirmation_token: 'one-use-proof' } });
}
const btn = name => screen.getByRole('button', {name});
const click = name => fireEvent.click(btn(name));
const checkedStorage = () => Object.values(window.sessionStorage);
beforeEach(() => {
  jest.resetAllMocks();
  window.sessionStorage.clear();
  useFetch.mockReturnValue({ loading:false, data:null, error:null });
  dryRunFleetGitSyncResponse.mockImplementation(async ({hw_ids}) => ({data: {
    ...status('review', hw_ids), confirmation_token:'one-use-proof', job_id:'git-sync-1',
  }}));
});

test('inspects one aircraft, explains the branch difference on request and restores focus', () => {
  view();
  expect(screen.getByRole('link', {name:'Maintenance'})).toHaveAttribute('href', '/maintenance');
  expect(screen.getByRole('link', {name:/fleet ops guide/i})).toHaveAttribute('href', 'https://github.com/demo/demo/blob/main/docs/guides/fleet-ops.md');
  expect(screen.queryByText('field')).not.toBeInTheDocument();
  const opener = btn('Inspect aircraft 1');
  opener.focus();
  fireEvent.click(opener);
  const details = screen.getByRole('complementary', {name:'Details for aircraft 1'});
  expect(within(details).getByText('field')).toBeVisible();
  expect(within(details).queryByText(/Same revision as GCS/)).not.toBeInTheDocument();
  expect(btn('Close aircraft details')).toHaveFocus();
  const hint = btn('About update branch');
  act(() => hint.focus());
  expect(within(details).getByRole('tooltip')).toHaveTextContent('Same revision as GCS');
  fireEvent.keyDown(hint, { key: 'Escape' });
  expect(within(details).queryByRole('tooltip')).not.toBeInTheDocument();
  expect(details).toBeVisible();
  fireEvent.keyDown(hint, { key: 'Escape' });
  expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
  expect(opener).toHaveFocus();
});

test('shows an observed telemetry path only in the inspected aircraft detail', () => {
  const receipt = { service: 'telemetry', address: '192.0.2.61', path: 'backup',
    observed_at_ms: Date.now(), revision: '1'.repeat(64) };
  useFetch.mockImplementation(key => key === GCS_ROUTE_KEYS.fleetTelemetry
    ? { data: { telemetry: { 21: { telemetry_available: true, connection: receipt } } } }
    : { data: null });
  view();
  expect(screen.queryByText('Using backup')).not.toBeInTheDocument();
  click('Inspect aircraft 1');
  expect(within(screen.getByRole('complementary', { name: 'Details for aircraft 1' })).getByText('Using backup')).toBeVisible();
  click('Close aircraft details');
  click('Inspect aircraft 2');
  expect(screen.queryByText('Using backup')).not.toBeInTheDocument();
});

test('reports roster connection and software states alongside each aircraft identity', () => {
  view();
  const roster = screen.getByRole('region', {name:'Aircraft roster'});
  expect(within(roster).getByRole('list', {name:'Aircraft'})).toBeVisible();
  expect(btn('Inspect aircraft 1')).toHaveAccessibleDescription(/^H21\. Connection: Live\. Software: Up to date\./);
  expect(btn('Inspect aircraft 3')).toHaveAccessibleDescription('H23. Connection: Live. Software: Unknown. Data and settings: Unknown.');
  expect(btn('Inspect aircraft 4')).toHaveAccessibleDescription('H24. Connection: Recent loss. Software: Up to date. Data and settings: Unknown.');
});

test('software review follows ground-station reviewability and all aircraft retains stale reports', () => {
  const override = props();
  override.gitStatusOverride.git_status['21'].maintenance_drift = true;
  override.gitStatusOverride.git_status['22'].reviewable = true;
  Object.assign(override.gitStatusOverride.git_status['24'], {
    commit: '222222222', in_sync_with_gcs: false, reviewable: false,
  });
  override.heartbeatOverride.heartbeats[3].last_heartbeat -= 90_000;
  view('/fleet-ops?filter=drift', override);
  expect(btn('Inspect aircraft 2')).toBeVisible();
  expect(screen.queryByRole('button', {name:'Inspect aircraft 1'})).not.toBeInTheDocument();
  expect(screen.queryByRole('button', {name:'Inspect aircraft 3'})).not.toBeInTheDocument();
  expect(screen.queryByRole('button', {name:'Inspect aircraft 4'})).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole('combobox'), {target:{value:'all'}});
  expect(btn('Inspect aircraft 4')).toBeVisible();
});

test('attention review includes confirmed maintenance and unconfirmed revisions during recent loss', () => {
  const override = props();
  Object.assign(override.gitStatusOverride.git_status['21'], {
    git_auth_health_status: 'healthy',
    maintenance_drift: false,
    mavlink_runtime: {
      management_mode: 'local', drift_state: 'unmanaged', config_hash_match: false, router_service_status: 'active',
    },
  });
  Object.assign(override.gitStatusOverride.git_status['24'], {
    reviewable: true,
    maintenance_drift: true,
    mavlink_runtime: {
      management_mode: 'fleet-merge', drift_state: 'outdated', config_hash_match: false, router_service_status: 'active',
    },
  });
  view('/fleet-ops?filter=attention', override);
  expect(btn('Inspect aircraft 2')).toBeVisible();
  expect(btn('Inspect aircraft 3')).toBeVisible();
  expect(btn('Inspect aircraft 4')).toBeVisible();
  expect(screen.queryByRole('button', {name:'Inspect aircraft 1'})).not.toBeInTheDocument();
  click('Inspect aircraft 4');
  const details = screen.getByRole('complementary', {name:'Details for aircraft 4'});
  expect(within(details).getByText('Drift')).toBeVisible();
  expect(within(details).getByRole('link', {name:'Maintenance'}))
    .toHaveAttribute('href', '/maintenance?section=sidecars&hw_id=24');
  fireEvent.change(screen.getByRole('combobox'), {target:{value:'all'}});
  click('Inspect aircraft 1');
  expect(within(screen.getByRole('complementary', {name:'Details for aircraft 1'}))
    .getByText('Locally managed')).toBeVisible();
});

test('Sync online previews all eligible hardware identities even with a search or filter active', async () => {
  view();
  fireEvent.change(screen.getByRole('searchbox'), {target:{value:'H22'}});
  expect(screen.queryByRole('button', {name:'Inspect aircraft 1'})).not.toBeInTheDocument();
  click('Sync online');
  await screen.findByText('Review sync');
  expect(dryRunFleetGitSyncResponse).toHaveBeenCalledWith({hw_ids:['21','22']});
  expect(screen.getByText('2 ready · 0 excluded')).toBeVisible();
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
  click('Cancel');
  expect(checkedStorage()).toEqual([]);
});

test('aircraft address management is inspect-only and preserves the explicit sync scope', async () => {
  const row = { candidate_id: 'fixture-22', node_uuid: 'uuid-22', hw_id: '22', runtime_mode: 'real', registration_state: 'accepted' };
  findCurrentEnrolledCandidate.mockResolvedValueOnce(row);
  readAircraftConnections.mockResolvedValueOnce({ data: { ...row, incarnation: 'binding', revision: 'revision',
    primary_ip: '192.0.2.22', backup_ip: null, enabled: false, suggestions: [] } });
  view('/fleet-ops', { ...props(), runtimeMode: 'real', canManageConnections: true });
  click('Select aircraft');
  fireEvent.click(screen.getByRole('checkbox', { name: 'Select aircraft 1' }));
  click('Inspect aircraft 2');
  btn('Manage addresses').focus();
  click('Manage addresses');
  expect(screen.queryByText('Backup off')).not.toBeInTheDocument();
  expect(screen.getByRole('dialog', { name: 'Aircraft H22 connection' })).toBeVisible();
  click('Cancel');
  expect(btn('Manage addresses')).toHaveFocus();
  expect(screen.getByRole('checkbox', { name: 'Select aircraft 1' })).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Select aircraft 2' })).not.toBeChecked();
  expect(dryRunFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('configured versions come from recent specific heartbeat evidence, independently of software status', () => {
  const data = props();
  const [present, offline] = data.heartbeatOverride.heartbeats;
  for (const [heartbeat, recent] of [[present, true], [offline, false]]) {
    heartbeat.presence = { heartbeat_recent: recent };
    const version = { revision: 9, digest: 'b'.repeat(64),
      scope: { deployment_id: 'station', project_id: 'fixture-project', incarnation: 'fixture' } };
    heartbeat.native_lifecycle = { node_uuid: 'fixture-' + heartbeat.hw_id, hw_id: heartbeat.hw_id,
      runtime_mode: 'real', state: 'active', desired: version,
      selected: version, running: { ...version, boot_id: 'boot' } };
  }
  view('/fleet-ops', data);
  click('Inspect aircraft 1');
  const current = within(screen.getByRole('complementary', { name: 'Details for aircraft 1' }));
  expect(current.getAllByText('Running')).toHaveLength(2);
  expect(current.getAllByText('Revision 9')).toHaveLength(3);
  click('Inspect aircraft 2');
  const stale = within(screen.getByRole('complementary', { name: 'Details for aircraft 2' }));
  expect(stale.getByText('Last observed')).toBeVisible();
});

test('the pre-preview count describes reported versions while Review sync owns image-managed eligibility', async () => {
  const result = status('review', ['21'], ['22']);
  result.per_aircraft_state['22'].error_code = 'simulator_image_managed';
  dryRunFleetGitSyncResponse.mockResolvedValueOnce({ data: {
    ...result, confirmation_token: 'one-use-proof', job_id: 'git-sync-1',
  } });
  view();
  expect(screen.getByText('2 online with known revisions')).toBeVisible();
  expect(screen.queryByText(/eligible online/)).not.toBeInTheDocument();
  click('Sync online');
  expect(await screen.findByText('1 ready · 1 excluded')).toBeVisible();
  expect(screen.getByRole('link', { name: 'SITL Control' })).toHaveAttribute('href', '/sitl-control');
  expect(dryRunFleetGitSyncResponse).toHaveBeenCalledWith({ hw_ids: ['21', '22'] });
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('explicit empty selection cannot broaden, and offline or unknown aircraft cannot be selected', async () => {
  view();
  click('Select aircraft');
  expect(btn('Sync selected')).toBeDisabled();
  expect(screen.getByRole('checkbox',{name:'Select aircraft 3'})).toBeDisabled();
  expect(screen.getByRole('checkbox',{name:'Select aircraft 4'})).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox',{name:'Select aircraft 2'}));
  fireEvent.change(screen.getByRole('combobox'),{target:{value:'offline'}});
  click('Sync selected');
  await screen.findByText('Review sync');
  expect(dryRunFleetGitSyncResponse).toHaveBeenCalledWith({hw_ids:['22']});
});

test('the aircraft menu offers Camera only on a reporting aircraft and preserves selection', () => {
  const values = props();
  values.heartbeatOverride.heartbeats[1].camera_pairing_available = true;
  view('/fleet-ops', values);
  click('Select aircraft');
  const first = screen.getByRole('checkbox', { name: 'Select aircraft 1' });
  fireEvent.click(first);
  fireEvent.contextMenu(btn('Inspect aircraft 1'));
  expect(screen.queryByRole('menuitem', { name: 'Camera' })).toBeNull();
  fireEvent.keyDown(screen.getByRole('menu'), { key: 'Escape' });
  fireEvent.contextMenu(btn('Inspect aircraft 2'));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Camera' }));
  expect(screen.getByRole('complementary', { name: 'Details for aircraft 2' })).toBeVisible();
  expect(screen.getByText('An administrator manages camera access.')).toBeVisible();
  expect(first).toBeChecked();
  expect(screen.getByRole('checkbox', { name: 'Select aircraft 2' })).not.toBeChecked();
  expect(dryRunFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('camera inspection neither selects software targets nor starts a bookmarked sync review', () => {
  view('/fleet-ops?camera=22&scope=needs-sync&autoplan=1');
  expect(screen.getByRole('complementary', { name: 'Details for aircraft 2' })).toBeVisible();
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  click('Select aircraft');
  expect(btn('Sync selected')).toBeDisabled();
  expect(dryRunFleetGitSyncResponse).not.toHaveBeenCalled();
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('a missing explicitly named maintenance target stays scoped', () => {
  view('/fleet-ops?hw_id=absent');
  expect(btn('Sync selected')).toBeDisabled();
  expect(dryRunFleetGitSyncResponse).not.toHaveBeenCalled();
});
test('legacy drift bookmark only previews the online drifted subset once', async () => {
  view('/fleet-ops?tab=sync&filter=drift&scope=needs-sync&autoplan=1');
  await screen.findByText('Review sync');
  expect(dryRunFleetGitSyncResponse.mock.calls).toEqual([[{hw_ids:['22']}]]);
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('apply sends the reviewed proof once, shows real verification progress and restores by lookup after reload', async () => {
  eligiblePreview(['21'], ['22']);
  const updateReceipt = {};
  applyFleetGitSyncResponse.mockImplementation(() => new Promise(resolve => { updateReceipt.resolve = resolve; }));
  getFleetGitOperationResponse.mockResolvedValue({data:status('verifying',['21'],['22'])});
  const { unmount } = view();
  click('Sync online');
  await screen.findByText('Review sync');
  expect(screen.getByText('1 ready · 1 excluded')).toBeVisible();
  expect(screen.getByText(/Excluded/)).toBeVisible();
  click('Apply sync');
  expect(btn('Sending…')).toBeDisabled();
  expect(applyFleetGitSyncResponse.mock.calls).toEqual([[{
    dry_run_id: 'git-sync-1', confirmation: { acknowledged_risks: true, confirmation_token:'one-use-proof' },
  }, { params:{background:true} }]]);
  await act(async () => updateReceipt.resolve({data:status('applying',['21'],['22'])}));
  await screen.findByText('Verifying software');
  expect(checkedStorage()).toEqual(['git-sync-1']);
  unmount();
  getFleetGitOperationResponse.mockResolvedValue({data:status('completed',['21'],['22'])});
  view();
  await screen.findByText('Sync verified');
  expect(screen.getByText('1 of 1 verified')).toBeVisible();
  expect(applyFleetGitSyncResponse).toHaveBeenCalledTimes(1);
  expect(dryRunFleetGitSyncResponse).toHaveBeenCalledTimes(1);
});

test('reopening an unsubmitted preview requires a fresh review scoped to its original identities including exclusions', async () => {
  const { unmount } = view();
  click('Sync online');
  await screen.findByText('Review sync');
  unmount();
  getFleetGitOperationResponse.mockResolvedValue({ data: status('review',['22'],['21']) });
  view();
  await screen.findByRole('button', {name:'Refresh preview'});
  expect(screen.queryByRole('button', {name:'Apply sync'})).not.toBeInTheDocument();
  click('Refresh preview');
  await screen.findByRole('button', {name:'Apply sync'});
  expect(dryRunFleetGitSyncResponse).toHaveBeenLastCalledWith({hw_ids:['21','22']});
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('an uncertain apply reconciles by GET without replay, including after a temporarily lost response', async () => {
  applyFleetGitSyncResponse.mockRejectedValue(new Error('connection lost'));
  getFleetGitOperationResponse.mockRejectedValueOnce(new Error('ground station offline'))
    .mockResolvedValue({data:status('completed')});
  view();
  click('Sync online');
  await screen.findByText('Review sync');
  click('Apply sync');
  await screen.findByText(/Waiting for the ground station/i);
  expect(btn('Checking…')).toBeDisabled();
  click('Refresh sync status');
  await screen.findByText('Sync verified');
  expect(applyFleetGitSyncResponse).toHaveBeenCalledTimes(1);
});

test('preview auth failure is visible and allows a new preview', async () => {
  dryRunFleetGitSyncResponse.mockRejectedValueOnce({response:{data:{message:'Login required.'}}});
  view();
  click('Sync online');
  expect(await screen.findByRole('alert')).toHaveTextContent('Login required.');
  expect(btn('Sync online')).toBeEnabled();
  click('Sync online');
  await screen.findByText('Review sync');
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('technical bookmarks open maintenance and preserve the aircraft identity', async () => {
  function Destination() { return <p>{useLocation().search}</p>; }
  render(<MemoryRouter initialEntries={['/fleet-ops?tab=access&hw_id=22']} future={{v7_startTransition:true,v7_relativeSplatPath:true}}>
    <Routes><Route path="/fleet-ops" element={<FleetOpsPage />} /><Route path="/maintenance" element={<Destination />} /></Routes></MemoryRouter>);
  await waitFor(() => expect(screen.getByText('?section=access&hw_id=22')).toBeVisible());
});

test('a server preview with a substituted hardware identity never offers Apply', async () => {
  eligiblePreview(['21','24']);
  view();
  click('Sync online');
  expect(await screen.findByRole('alert')).toHaveTextContent('Aircraft changed during preview');
  expect(screen.queryByRole('button',{name:'Apply sync'})).not.toBeInTheDocument();
  expect(checkedStorage()).toEqual([]);
});

test('different operators on the same browser have independent operation pointers', async () => {
  const { unmount } = view();
  click('Sync online');
  await screen.findByText('Review sync');
  unmount();
  view('/fleet-ops', {...props(), operatorId:'instructor'});
  expect(screen.queryByText('Retrieving sync status')).not.toBeInTheDocument();
  expect(getFleetGitOperationResponse).not.toHaveBeenCalled();
});

test('partial verification shows each unconfirmed aircraft and re-previews just those identities', async () => {
  const result = status('completed');
  result.phase = 'partial';
  result.target_counts.verified = 1;
  result.target_counts.unconfirmed = 1;
  result.per_aircraft_state['22'].state = 'unconfirmed';
  result.per_aircraft_state['22'].error_code = 'verification_timeout';
  result.message = 'Verified 1 of 2 aircraft';
  applyFleetGitSyncResponse.mockResolvedValue({data:result});
  view();
  click('Sync online');
  await screen.findByText('Review sync');
  click('Apply sync');
  await screen.findByText('Partially verified');
  const progress = screen.getByRole('region', {name:'Software sync progress'});
  expect(within(progress).getByText('1 of 2 verified')).toBeVisible();
  expect(within(progress).queryByText(result.message)).not.toBeInTheDocument();
  const issues = within(progress).getByRole('list', {name:'Aircraft needing review'});
  expect(within(issues).getByText('Aircraft 2')).toBeVisible();
  expect(within(issues).getByText(/Verification timed out/)).toBeVisible();
  click(/Review unconfirmed/);
  await screen.findByText('Review sync');
  expect(dryRunFleetGitSyncResponse).toHaveBeenLastCalledWith({hw_ids:['22']});
  expect(applyFleetGitSyncResponse).toHaveBeenCalledTimes(1);
});

test('two synced image-managed simulators need no Git authentication or attention', () => {
  const ids = ['1', '2'];
  const nodes = ids.map(hw_id => ({
    hw_id, pos_id: Number(hw_id), branch: gcs.branch, commit: gcs.commit, status: 'synced',
    in_sync_with_gcs: true, reviewable: true, maintenance_drift: false,
    git_auth_health_status: 'not_required', git_auth_health_summary: 'Software comes from the simulator image.',
    git_sync_runtime: { status: 'unknown' }, mavlink_runtime: { mode: 'local', config_hash_match: false },
    connectivity_runtime: { backend: 'none', service_status: 'unknown', profile_present: false },
  }));
  view('/fleet-ops', {
    ...props(),
    gitStatusOverride: { gcs_status: gcs, git_status: Object.fromEntries(nodes.map(n => [n.hw_id, n])) },
    heartbeatOverride: { heartbeats: ids.map(hw_id => ({
      hw_id, online: true, runtime_mode: 'sitl', presence: { state: 'live' },
    })) },
  });
  const status = screen.getByRole('region', { name: 'Fleet status' });
  expect(status).toHaveTextContent('Software up to date2 / 2');
  expect(status).toHaveTextContent('Need attention0');
  expect(screen.queryByLabelText('Needs attention')).not.toBeInTheDocument();
});

test('row software review uses one hardware ID and leaves the explicit selection untouched', async () => {
  useFetch.mockImplementation(key => key === GCS_ROUTE_KEYS.fleetConfig
    ? { data: [{ hw_id: 22, callsign: 'Survey' }] } : { data: null });
  view();
  click('Select aircraft');
  const first = screen.getByRole('checkbox', { name: 'Select aircraft 1' });
  fireEvent.click(first);
  fireEvent.contextMenu(btn('Inspect Survey'));
  const menu = within(screen.getByRole('menu', { name: 'Actions for Survey' }));
  expect(menu.getByRole('menuitem', { name: 'Smart Swarm flight controls' }))
    .toHaveAttribute('href', '/swarm-design?operate_hw_id=22');
  expect(menu.queryByRole('menuitem', { name: 'Manage addresses' })).toBeNull();
  expect(menu.queryByRole('menuitem', { name: 'Review data resync' })).toBeNull();
  fireEvent.click(menu.getByRole('menuitem', { name: 'Review software sync' }));
  await screen.findByText('Review sync');
  expect(dryRunFleetGitSyncResponse).toHaveBeenCalledWith({ hw_ids: ['22'] });
  expect(applyFleetGitSyncResponse).not.toHaveBeenCalled();
  expect(first).toBeChecked();
  expect(first).toBeDisabled();
  click('Cancel');
  expect(first).toBeChecked();
  click('Sync selected');
  await screen.findByText('Review sync');
  expect(dryRunFleetGitSyncResponse).toHaveBeenLastCalledWith({ hw_ids: ['21'] });
});

test('the menu opens data assignment review before a resync and preserves unavailable status', () => {
  view('/fleet-ops', { ...props(), canManageConnections: true, runtimeMode: 'real' });
  fireEvent.keyDown(btn('Inspect aircraft 4'), { key: 'F10', shiftKey: true });
  expect(screen.getByRole('menuitem', { name: 'Review software sync' })).toHaveAttribute('aria-disabled', 'true');
  fireEvent.click(screen.getByRole('menuitem', { name: 'Review data resync' }));
  const detail = screen.getByRole('complementary', { name: 'Details for aircraft 4' });
  expect(within(detail).getByRole('button', { name: 'Resync data' })).toBeVisible();
  expect(dryRunFleetGitSyncResponse).not.toHaveBeenCalled();
});

test('revoking receiver support while the menu is open cannot move another action into its place', () => {
  const params = { ...props(), canManageConnections: true, runtimeMode: 'real' };
  const page = override => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <FleetOpsPage {...override} /></MemoryRouter>;
  const { rerender } = render(page(params));
  click('Actions for P1 · H21');
  const item = screen.getByRole('menuitem', { name: 'Review data resync' });
  expect(item).not.toHaveAttribute('aria-disabled');
  const heartbeats = params.heartbeatOverride.heartbeats.map(row => ({ ...row, data_settings: { can_resync: false } }));
  rerender(page({ ...params, heartbeatOverride: { ...params.heartbeatOverride, heartbeats } }));
  expect(item).toHaveAttribute('aria-disabled', 'true');
  fireEvent.click(item);
  expect(screen.getByRole('menu')).toBeVisible();
  expect(dryRunFleetGitSyncResponse).not.toHaveBeenCalled();
});
