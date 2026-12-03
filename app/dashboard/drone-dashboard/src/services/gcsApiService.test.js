import axios from 'axios';
import {
  buildGitStatusWebSocketUrl,
  buildGcsUrl,
  buildGcsWebSocketUrl,
  buildHeartbeatWebSocketUrl,
  buildLogsUrl,
  buildShowDownloadUrl,
  buildShowPlotUrl,
  buildStaticPlotUrl,
  buildSarUrl,
  buildTelemetryWebSocketUrl,
  GCS_ROUTE_KEYS,
  GCS_WS_ROUTES,
  applyGcsConfigResponse,
  applyGcsEnvResponse,
  applyFleetGitSyncResponse,
  applyRuntimeUpdateResponse,
  changeOwnPasswordResponse,
  controlSimurghActionRunResponse,
  createSimurghAssistantTurnResponse,
  getSimurghActionRunEventsResponse,
  getSimurghActionRunResponse,
  getSimurghActionRunsResponse,
  streamSimurghAssistantTurnResponse,
  streamSimurghActionRunEventsResponse,
  getEnvRegistryResponse,
  getFleetNodeEnvResponse,
  listProjectParameterProfiles,
  getProjectParameterProfile,
  saveProjectParameterProfile,
  getProjectSettingsPreset,
  getReceiverSettingsPreset,
  stageReceiverSettingsPreset,
  saveProjectSettingsPreset,
  getGcsConfigResponse,
  getGcsEnvResponse,
  getConnectivityProfileResponse,
  getFleetGitSyncResponse,
  getFleetGitOperationResponse,
  getFleetSidecarResponse,
  getFleetSidecarBaselineResponse,
  promoteFleetSidecarDraftResponse,
  dryRunFleetSidecarReconcileResponse,
  applyFleetSidecarReconcileResponse,
  dryRunFleetGitSyncResponse,
  getNetworkInfoResponse,
  getCommandStatusResponse,
  getPrecisionMovePolicyResponse,
  getTrajectoryFirstRowResponse,
  listProjectTrajectoriesResponse,
  getProjectTrajectoryResponse,
  saveProjectTrajectoryResponse,
  saveProjectTrajectorySourceResponse,
  getProjectTrajectorySourceResponse,
  getFleetTelemetryResponse,
  getRecentCommandsResponse,
  getRuntimeStatusResponse,
  getSimurghAssistantTurnsResponse,
  getSimurghAuditResponse,
  getSimurghContextResponse,
  getSimurghPolicyResponse,
  getSimurghSessionsResponse,
  getSimurghStatusResponse,
  getSimurghToolsResponse,
  importCustomShowResponse,
  importShowResponse,
  planFleetEnvResponse,
  saveGcsConfigResponse,
  saveFleetConfigResponse,
  submitCommandResponse,
  setOriginResponse,
  updateGcsEnvResponse,
  updateFleetNodeEnvResponse,
  patchFleetNodeEnvResponse,
  updateConnectivityProfileResponse,
  resolveGcsRoute,
  resolveGcsRouteKey,
  saveSwarmConfigResponse,
  previewSwarmCaptureResponse,
  unwrapFleetTelemetryPayload,
  unwrapSwarmConfigPayload,
} from './gcsApiService';

const mockGetBackendURL = jest.fn(() => 'http://gcs.test:5030');

jest.mock('axios');
jest.mock('../config/apiConfig', () => ({
  __esModule: true,
  getBackendURL: (...args) => mockGetBackendURL(...args),
  default: {
    getBackendURL: (...args) => mockGetBackendURL(...args),
  },
}));

const authConfig = (config = {}) => ({
  ...config,
  withCredentials: true,
});

if (typeof global.TextDecoder === 'undefined') {
  // Jest on older Node runtimes may not expose TextDecoder globally.
  // eslint-disable-next-line global-require
  global.TextDecoder = require('util').TextDecoder;
}

describe('gcsApiService', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.sessionStorage.clear();
    window.localStorage.clear();
    mockGetBackendURL.mockReturnValue('http://gcs.test:5030');
  });

  it('resolves semantic route keys to canonical URLs', () => {
    expect(resolveGcsRoute(GCS_ROUTE_KEYS.fleetTelemetry)).toBe('/api/v1/fleet/telemetry');
    expect(buildGcsUrl(GCS_ROUTE_KEYS.fleetTelemetry)).toBe('http://gcs.test:5030/api/v1/fleet/telemetry');
    expect(buildLogsUrl('/sources')).toBe('http://gcs.test:5030/api/logs/sources');
    expect(buildSarUrl('/mission/plan')).toBe('http://gcs.test:5030/api/sar/mission/plan');
  });

  it('preserves absolute URLs instead of prefixing them twice', () => {
    expect(buildGcsUrl('https://example.test/api/v1/health')).toBe('https://example.test/api/v1/health');
  });

  it('builds canonical websocket URLs from the backend base URL', () => {
    expect(buildGcsWebSocketUrl(GCS_WS_ROUTES.telemetry)).toBe('ws://gcs.test:5030/ws/telemetry');
    expect(buildTelemetryWebSocketUrl()).toBe('ws://gcs.test:5030/ws/telemetry');
    expect(buildHeartbeatWebSocketUrl()).toBe('ws://gcs.test:5030/ws/heartbeats');
    expect(buildGitStatusWebSocketUrl()).toBe('ws://gcs.test:5030/ws/git-status');
  });

  it('upgrades websocket URLs to wss when the backend base uses https', () => {
    mockGetBackendURL.mockReturnValue('https://gcs.example.test');

    expect(buildGcsWebSocketUrl(GCS_WS_ROUTES.gitStatus)).toBe('wss://gcs.example.test/ws/git-status');
  });

  it('preserves absolute websocket URLs instead of rebuilding them', () => {
    expect(buildGcsWebSocketUrl('wss://stream.example.test/ws/telemetry')).toBe('wss://stream.example.test/ws/telemetry');
  });

  it('reads and saves the project archive through the guarded saved-project API', async () => {
    const url = 'http://gcs.test:5030/api/v1/system/projects/current/parameter-profiles';
    const body = { project_id: 'p', expected_generation: 1, expected_revision: 0, profile: { profile_id: 'kit.v1' } };
    await listProjectParameterProfiles();
    await getProjectParameterProfile('kit.v1');
    await saveProjectParameterProfile('kit.v1', body);
    expect(axios.get).toHaveBeenCalledWith(url, authConfig({ timeout: 8000 }));
    expect(axios.get).toHaveBeenCalledWith(`${url}/kit.v1`, authConfig({ timeout: 8000 }));
    expect(axios.put).toHaveBeenCalledWith(`${url}/kit.v1`, body, authConfig({ timeout: 12000 }));
  });

  it('lists project routes, reads a selected route, and saves its reviewed revision', async () => {
    const path = '/api/v1/swarm-trajectories/project';
    const url = `http://gcs.test:5030${path}`;
    const id = 'a885ab02-7d56-4bcf-b4f3-aada011c8ae7';
    const signal = new AbortController().signal;
    expect(resolveGcsRouteKey(`${path}/routes`)).toBe(GCS_ROUTE_KEYS.swarmTrajectoryProjectRoutes);
    await listProjectTrajectoriesResponse({ signal });
    expect(axios.get).toHaveBeenCalledWith(`${url}/routes`, authConfig({ timeout: 8000, signal }));
    await getProjectTrajectoryResponse(id, { signal });
    expect(axios.get).toHaveBeenCalledWith(url, authConfig({ timeout: 12000, signal, params: { resource_id: id } }));
    const reviewed = { resource_id: id, project_id: 'p', workspace_generation: 2, expected_revision: 3 };
    await saveProjectTrajectoryResponse(reviewed, { signal });
    expect(axios.put).toHaveBeenCalledWith(url, reviewed, authConfig({ timeout: 30000, signal }));
  });

  it('posts the reviewed trajectory with the original file and downloads the exact referenced revision', async () => {
    const path = '/api/v1/swarm-trajectories/project/source';
    const url = `http://gcs.test:5030${path}`;
    const signal = new AbortController().signal;
    expect(resolveGcsRouteKey(path)).toBe(GCS_ROUTE_KEYS.swarmTrajectoryProjectSource);
    const ref = { project_id: 'p', workspace_generation: 2, resource_id: 'default' };
    const review = { ...ref, expected_revision: 0, trajectory: { name: 'Survey' } };
    const file = new File(['Name,Latitude\r\n'], 'Survey.csv', { type: 'text/csv' });
    await saveProjectTrajectorySourceResponse(review, file, { signal });
    const [postUrl, form, config] = axios.post.mock.calls.at(-1);
    expect(postUrl).toBe(url);
    expect(config).toEqual(authConfig({ timeout: 120000, signal }));
    expect(JSON.parse(form.get('review'))).toEqual(review);
    expect(form.get('file')).toBe(file);
    const revision = { ...ref, revision: 1 };
    await getProjectTrajectorySourceResponse(revision, { signal });
    expect(axios.get).toHaveBeenCalledWith(url, authConfig({ params: revision, timeout: 120000, responseType: 'blob', signal }));
  });

  it('maps active canonical and retained compatibility paths back to route keys', () => {
    expect(resolveGcsRouteKey('/api/v1/fleet/telemetry')).toBe(GCS_ROUTE_KEYS.fleetTelemetry);
    expect(resolveGcsRouteKey('/api/v1/fleet/heartbeats')).toBe(GCS_ROUTE_KEYS.fleetHeartbeats);
    expect(resolveGcsRouteKey('/api/v1/fleet/candidates')).toBe(GCS_ROUTE_KEYS.fleetCandidates);
    expect(resolveGcsRouteKey('/api/v1/config/fleet')).toBe(GCS_ROUTE_KEYS.fleetConfig);
    expect(resolveGcsRouteKey('/api/v1/config/swarm')).toBe(GCS_ROUTE_KEYS.swarmConfig);
    expect(resolveGcsRouteKey('/api/v1/git/status')).toBe(GCS_ROUTE_KEYS.gitStatus);
    expect(resolveGcsRouteKey('/api/v1/origin')).toBe(GCS_ROUTE_KEYS.origin);
    expect(resolveGcsRouteKey('/api/v1/fleet/sidecars/connectivity/profile')).toBe(GCS_ROUTE_KEYS.connectivityProfile);
    expect(resolveGcsRouteKey('/api/v1/navigation/global-origin')).toBe(GCS_ROUTE_KEYS.globalOrigin);
    expect(resolveGcsRouteKey('/api/v1/origin/bootstrap')).toBe(GCS_ROUTE_KEYS.originForDrone);
    expect(resolveGcsRouteKey('/api/v1/origin/deviations')).toBe(GCS_ROUTE_KEYS.positionDeviations);
    expect(resolveGcsRouteKey('/api/v1/origin/compute')).toBe(GCS_ROUTE_KEYS.computeOrigin);
    expect(resolveGcsRouteKey('/api/v1/origin/launch-positions')).toBe(GCS_ROUTE_KEYS.desiredLaunchPositions);
    expect(resolveGcsRouteKey('/api/v1/commands')).toBe(GCS_ROUTE_KEYS.commandSubmit);
    expect(resolveGcsRouteKey('/api/v1/commands/policy/precision-move')).toBe(GCS_ROUTE_KEYS.precisionMovePolicy);
    expect(resolveGcsRouteKey('/api/v1/commands/recent')).toBe(GCS_ROUTE_KEYS.recentCommands);
    expect(resolveGcsRouteKey('/api/v1/system/env/registry')).toBe(GCS_ROUTE_KEYS.envRegistry);
    expect(resolveGcsRouteKey('/api/v1/system/env/gcs')).toBe(GCS_ROUTE_KEYS.gcsEnv);
    expect(resolveGcsRouteKey('/api/v1/system/env/gcs/apply')).toBe(GCS_ROUTE_KEYS.gcsEnvApply);
    expect(resolveGcsRouteKey('/api/v1/system/env/fleet/plan')).toBe(GCS_ROUTE_KEYS.fleetEnvPlan);
    expect(resolveGcsRouteKey('/api/v1/system/env/fleet/nodes')).toBe(GCS_ROUTE_KEYS.fleetNodeEnv);
    expect(resolveGcsRouteKey('/api/v1/system/runtime-status')).toBe(GCS_ROUTE_KEYS.systemRuntimeStatus);
    expect(resolveGcsRouteKey('/api/v1/system/runtime-update')).toBe(GCS_ROUTE_KEYS.systemRuntimeUpdate);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/leaders')).toBe(GCS_ROUTE_KEYS.swarmLeaders);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryBase);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/project')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryProject);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/status')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryStatus);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/validate')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryValidation);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/preview')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryPreview);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/elevation/batch')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryElevationBatch);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/policy')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryPolicy);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/process')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryProcess);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/process/jobs')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryProcessJobs);
    expect(resolveGcsRouteKey('/api/v1/swarm-trajectories/clear-processed')).toBe(GCS_ROUTE_KEYS.swarmTrajectoryClearProcessed);
    expect(resolveGcsRouteKey('/api/v1/simurgh/status')).toBe(GCS_ROUTE_KEYS.simurghStatus);
    expect(resolveGcsRouteKey('/api/v1/simurgh/policy')).toBe(GCS_ROUTE_KEYS.simurghPolicy);
    expect(resolveGcsRouteKey('/api/v1/simurgh/tools')).toBe(GCS_ROUTE_KEYS.simurghTools);
    expect(resolveGcsRouteKey('/api/v1/simurgh/context')).toBe(GCS_ROUTE_KEYS.simurghContext);
    expect(resolveGcsRouteKey('/api/v1/simurgh/sessions')).toBe(GCS_ROUTE_KEYS.simurghSessions);
    expect(resolveGcsRouteKey('/api/v1/simurgh/audit')).toBe(GCS_ROUTE_KEYS.simurghAudit);
    expect(resolveGcsRouteKey('/api/v1/simurgh/assistant/turns')).toBe(GCS_ROUTE_KEYS.simurghAssistantTurns);
    expect(resolveGcsRouteKey('/api/v1/simurgh/assistant/turns/stream')).toBe(GCS_ROUTE_KEYS.simurghAssistantTurnsStream);
    expect(resolveGcsRouteKey(GCS_ROUTE_KEYS.gitStatus)).toBe(GCS_ROUTE_KEYS.gitStatus);
  });

  it('does not keep retired management/static/config/swarm/show/command/origin legacy paths alive in the shared route resolver', () => {
    expect(resolveGcsRouteKey('/telemetry')).toBeNull();
    expect(resolveGcsRouteKey('/api/telemetry')).toBeNull();
    expect(resolveGcsRouteKey('/heartbeat')).toBeNull();
    expect(resolveGcsRouteKey('/drone-heartbeat')).toBeNull();
    expect(resolveGcsRouteKey('/get-heartbeats')).toBeNull();
    expect(resolveGcsRouteKey('/get-network-status')).toBeNull();
    expect(resolveGcsRouteKey('/git-status')).toBeNull();
    expect(resolveGcsRouteKey('/sync-repos')).toBeNull();
    expect(resolveGcsRouteKey('/get-gcs-config')).toBeNull();
    expect(resolveGcsRouteKey('/save-gcs-config')).toBeNull();
    expect(resolveGcsRouteKey('/get-network-info')).toBeNull();
    expect(resolveGcsRouteKey('/static/plots')).toBeNull();
    expect(resolveGcsRouteKey('/get-config-data')).toBeNull();
    expect(resolveGcsRouteKey('/save-config-data')).toBeNull();
    expect(resolveGcsRouteKey('/validate-config')).toBeNull();
    expect(resolveGcsRouteKey('/get-drone-positions')).toBeNull();
    expect(resolveGcsRouteKey('/get-trajectory-first-row')).toBeNull();
    expect(resolveGcsRouteKey('/get-swarm-data')).toBeNull();
    expect(resolveGcsRouteKey('/save-swarm-data')).toBeNull();
    expect(resolveGcsRouteKey('/request-new-leader')).toBeNull();
    expect(resolveGcsRouteKey('/import-show')).toBeNull();
    expect(resolveGcsRouteKey('/download-raw-show')).toBeNull();
    expect(resolveGcsRouteKey('/download-processed-show')).toBeNull();
    expect(resolveGcsRouteKey('/get-show-info')).toBeNull();
    expect(resolveGcsRouteKey('/get-custom-show-info')).toBeNull();
    expect(resolveGcsRouteKey('/import-custom-show')).toBeNull();
    expect(resolveGcsRouteKey('/get-comprehensive-metrics')).toBeNull();
    expect(resolveGcsRouteKey('/get-safety-report')).toBeNull();
    expect(resolveGcsRouteKey('/validate-trajectory')).toBeNull();
    expect(resolveGcsRouteKey('/deploy-show')).toBeNull();
    expect(resolveGcsRouteKey('/get-show-plots')).toBeNull();
    expect(resolveGcsRouteKey('/get-custom-show-image')).toBeNull();
    expect(resolveGcsRouteKey('/submit_command')).toBeNull();
    expect(resolveGcsRouteKey('/command')).toBeNull();
    expect(resolveGcsRouteKey('/commands/recent')).toBeNull();
    expect(resolveGcsRouteKey('/commands/active')).toBeNull();
    expect(resolveGcsRouteKey('/commands/statistics')).toBeNull();
    expect(resolveGcsRouteKey('/get-origin')).toBeNull();
    expect(resolveGcsRouteKey('/set-origin')).toBeNull();
    expect(resolveGcsRouteKey('/get-gps-global-origin')).toBeNull();
    expect(resolveGcsRouteKey('/elevation')).toBeNull();
    expect(resolveGcsRouteKey('/get-origin-for-drone')).toBeNull();
    expect(resolveGcsRouteKey('/get-position-deviations')).toBeNull();
    expect(resolveGcsRouteKey('/compute-origin')).toBeNull();
    expect(resolveGcsRouteKey('/get-desired-launch-positions')).toBeNull();
    expect(resolveGcsRouteKey('/api/swarm/leaders')).toBeNull();
    expect(resolveGcsRouteKey('/api/swarm/trajectory')).toBeNull();
    expect(resolveGcsRouteKey('/api/swarm/trajectory/status')).toBeNull();
    expect(resolveGcsRouteKey('/api/swarm/trajectory/policy')).toBeNull();
    expect(resolveGcsRouteKey('/api/swarm/trajectory/process')).toBeNull();
    expect(resolveGcsRouteKey('/api/swarm/trajectory/clear-processed')).toBeNull();
  });

  it('resolves keyed routes that include query strings', () => {
    expect(resolveGcsRoute(`${GCS_ROUTE_KEYS.customShowInfo}?refresh=7`)).toBe('/api/v1/shows/custom?refresh=7');
    expect(resolveGcsRoute(GCS_ROUTE_KEYS.customShowInstallation)).toBe('/api/v1/shows/custom/installation');
    expect(resolveGcsRouteKey('/api/v1/shows/custom/installation')).toBe(GCS_ROUTE_KEYS.customShowInstallation);
    expect(resolveGcsRoute(GCS_ROUTE_KEYS.skybrushShowInstallation)).toBe('/api/v1/shows/skybrush/installation');
    expect(resolveGcsRouteKey('/api/v1/shows/skybrush/installation')).toBe(GCS_ROUTE_KEYS.skybrushShowInstallation);
  });

  it('builds encoded plot and download URLs from shared route helpers', () => {
    expect(buildShowPlotUrl('Drone 1.jpg')).toBe('http://gcs.test:5030/api/v1/shows/skybrush/plots/Drone%201.jpg');
    expect(buildShowDownloadUrl('processed')).toBe('http://gcs.test:5030/api/v1/shows/skybrush/archives/processed');
    expect(buildStaticPlotUrl('cluster leader 1.jpg')).toBe('http://gcs.test:5030/api/v1/swarm-trajectories/plots/cluster%20leader%201.jpg');
  });

  it('unwraps typed telemetry envelopes without changing plain telemetry payloads', () => {
    const envelope = { telemetry: { 1: { position_lat: 1 } }, total_drones: 1 };
    expect(unwrapFleetTelemetryPayload(envelope)).toEqual({ 1: { position_lat: 1 } });
    expect(unwrapFleetTelemetryPayload({ 2: { position_lat: 2 } })).toEqual({ 2: { position_lat: 2 } });
  });

  it('unwraps swarm config envelopes while preserving legacy list payloads', () => {
    expect(unwrapSwarmConfigPayload({ version: 1, assignments: [{ hw_id: 1 }] })).toEqual([{ hw_id: 1 }]);
    expect(unwrapSwarmConfigPayload([{ hw_id: 2 }])).toEqual([{ hw_id: 2 }]);
    expect(unwrapSwarmConfigPayload({ invalid: true })).toEqual([]);
  });

  it('fetches fleet telemetry from the canonical v1 endpoint', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getFleetTelemetryResponse({ timeout: 2000 });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/telemetry',
      authConfig({ timeout: 2000 })
    );
  });

  it('builds dynamic command status requests with URL-safe command ids', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getCommandStatusResponse('cmd/leader 1');

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/commands/cmd%2Fleader%201',
      authConfig()
    );
  });

  it('fetches precision move policy from the canonical command policy route', async () => {
    axios.get.mockResolvedValue({ data: { action: 'precision_move' } });

    await getPrecisionMovePolicyResponse();

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/commands/policy/precision-move',
      authConfig()
    );
  });

  it('uses Fleet Ops dry-run/apply routes for drone git sync mutations', async () => {
    axios.get.mockResolvedValue({ data: {} });
    axios.post.mockResolvedValue({ data: { job_id: 'git-sync-1' } });

    await getFleetGitSyncResponse({ timeout: 1000 });
    await dryRunFleetGitSyncResponse({ pos_ids: [2] }, { timeout: 3000 });
    await applyFleetGitSyncResponse({ dry_run_id: 'git-sync-1' }, { timeout: 4000 });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/git-sync',
      authConfig({ timeout: 1000 })
    );
    expect(axios.post).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/fleet/git-sync/dry-run',
      { pos_ids: [2] },
      authConfig({ timeout: 3000 })
    );
    expect(axios.post).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/fleet/git-sync/apply',
      { dry_run_id: 'git-sync-1' },
      authConfig({ timeout: 4000 })
    );
  });

  it('reads the server receipt and submits a background update against the reviewed preview', async () => {
    await getFleetGitOperationResponse('git-sync-1');
    await applyFleetGitSyncResponse({dry_run_id: 'git-sync-1'}, {params: {background: true}});
    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/git-sync/operations/git-sync-1', authConfig());
    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/git-sync/apply', {dry_run_id: 'git-sync-1'}, authConfig({params: {background: true}}));
  });

  it('uses canonical Fleet Ops sidecar routes and mutation token headers', async () => {
    axios.get.mockResolvedValue({ data: {} });
    axios.post.mockResolvedValue({ data: { job_id: 'dryrun-1' } });
    window.sessionStorage.setItem('fleetOpsMutationToken', 'operator-token');

    await getFleetSidecarResponse('smart-wifi-manager', { timeout: 1000 });
    await getFleetSidecarBaselineResponse('smart-wifi-manager', { timeout: 1100 });
    await promoteFleetSidecarDraftResponse('smart-wifi-manager', { node_id: '1' }, { timeout: 1200 });
    await dryRunFleetSidecarReconcileResponse('smart-wifi-manager', { node_ids: ['1'], mode: 'fleet-merge' }, { timeout: 1300 });
    await applyFleetSidecarReconcileResponse('smart-wifi-manager', { dry_run_id: 'dryrun-1' }, { timeout: 1400 });

    expect(axios.get).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/fleet/sidecars/smart-wifi-manager',
      authConfig({ timeout: 1000 })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/fleet/sidecars/smart-wifi-manager/baseline',
      authConfig({ timeout: 1100 })
    );
    expect(axios.post).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/fleet/sidecars/smart-wifi-manager/promote-draft',
      { node_id: '1' },
      authConfig({ timeout: 1200, headers: { 'x-fleet-ops-token': 'operator-token' } })
    );
    expect(axios.post).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run',
      { node_ids: ['1'], mode: 'fleet-merge' },
      authConfig({ timeout: 1300, headers: { 'x-fleet-ops-token': 'operator-token' } })
    );
    expect(axios.post).toHaveBeenNthCalledWith(
      3,
      'http://gcs.test:5030/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/apply',
      { dry_run_id: 'dryrun-1' },
      authConfig({ timeout: 1400, headers: { 'x-fleet-ops-token': 'operator-token' } })
    );
  });

  it('does not use persistent localStorage for Fleet Ops mutation tokens', async () => {
    axios.post.mockResolvedValue({ data: { job_id: 'dryrun-1' } });
    window.localStorage.setItem('fleetOpsMutationToken', 'stale-token');

    await dryRunFleetSidecarReconcileResponse('smart-wifi-manager', { node_ids: ['1'], mode: 'fleet-merge' }, { timeout: 1300 });

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/sidecars/smart-wifi-manager/reconcile/dry-run',
      { node_ids: ['1'], mode: 'fleet-merge' },
      authConfig({ timeout: 1300 })
    );
  });

  it('manages the Smart Wi-Fi fleet profile through the canonical sidecar profile route', async () => {
    axios.get.mockResolvedValue({ data: {} });
    axios.put.mockResolvedValue({ data: { profile_hash: 'abc' } });

    await getConnectivityProfileResponse({ timeout: 1500 });
    await updateConnectivityProfileResponse({ profile: { profiles: [] } }, { timeout: 2500 });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/sidecars/connectivity/profile',
      authConfig({ timeout: 1500 })
    );
    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/sidecars/connectivity/profile',
      { profile: { profiles: [] } },
      authConfig({ timeout: 2500 })
    );
  });

  it('dispatches constrained runtime update through the canonical runtime update route', async () => {
    axios.post.mockResolvedValue({ data: { success: true } });

    await applyRuntimeUpdateResponse();

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/runtime-update',
      {},
      authConfig()
    );
  });

  it('posts an already canonical command payload without transport-layer rewriting', async () => {
    axios.post.mockResolvedValue({ data: { success: true } });

    await submitCommandResponse({
      mission_type: 10,
      trigger_time: 0,
      target_drone_ids: ['1', '2'],
      operator_label: 'launch-now',
      takeoff_altitude: 15,
    });

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/commands',
      {
        mission_type: 10,
        trigger_time: 0,
        target_drone_ids: ['1', '2'],
        operator_label: 'launch-now',
        takeoff_altitude: 15,
      },
      authConfig()
    );
  });

  it('preserves nested precision_move payloads while normalizing the command envelope', async () => {
    axios.post.mockResolvedValue({ data: { success: true } });

    await submitCommandResponse({
      mission_type: 112,
      trigger_time: 0,
      operator_label: 'Precision Move',
      target_drone_ids: ['1'],
      precision_move: {
        frame: 'body',
        translation_m: {
          forward: 1,
          right: 0,
          up: 0.5,
        },
        yaw: {
          mode: 'hold_current',
        },
      },
    });

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/commands',
      {
        mission_type: 112,
        trigger_time: 0,
        operator_label: 'Precision Move',
        target_drone_ids: ['1'],
        precision_move: {
          frame: 'body',
          translation_m: {
            forward: 1,
            right: 0,
            up: 0.5,
          },
          yaw: {
            mode: 'hold_current',
          },
        },
      },
      authConfig()
    );
  });

  it('uploads SkyBrush archives through the canonical show import route', async () => {
    const formData = { append: jest.fn() };
    axios.post.mockResolvedValue({ data: { success: true } });

    await importShowResponse(formData, { timeout: 4000 });

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/shows/skybrush/import',
      formData,
      authConfig({ timeout: 4000 })
    );
  });

  it('uploads custom show CSV files through the canonical custom-show import route', async () => {
    const formData = { append: jest.fn() };
    axios.post.mockResolvedValue({ data: { success: true } });

    await importCustomShowResponse(formData, { timeout: 4000 });

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/shows/custom/import',
      formData,
      authConfig({ timeout: 4000 })
    );
  });

  it('preserves query params for recent command lookups', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getRecentCommandsResponse({
      limit: 12,
      status: 'running',
      missionType: 4,
    });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/commands/recent',
      authConfig({
        params: {
          limit: 12,
          status: 'running',
          mission_type: 4,
        },
      })
    );
  });

  it('saves fleet config through the canonical config resource with PUT', async () => {
    axios.put.mockResolvedValue({ data: { success: true } });

    await saveFleetConfigResponse([{ hw_id: '1' }], { timeout: 2500 });

    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/config/fleet',
      [{ hw_id: '1' }],
      authConfig({ timeout: 2500 })
    );
  });

  it('builds per-position trajectory-start requests with the canonical path parameter form', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getTrajectoryFirstRowResponse('7');

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/config/fleet/trajectory-start-positions/7',
      authConfig()
    );
  });

  it('saves origin through the canonical origin resource with PUT', async () => {
    axios.put.mockResolvedValue({ data: { success: true } });

    await setOriginResponse({ method: 'manual', lat: 35, lon: -120, alt: 12 }, { timeout: 2500 });

    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/origin',
      { method: 'manual', lat: 35, lon: -120, alt: 12 },
      authConfig({ timeout: 2500 })
    );
  });

  it('fetches GCS config from the canonical system resource', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getGcsConfigResponse({ timeout: 1200 });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/gcs-config',
      authConfig({ timeout: 1200 })
    );
  });

  it('changes the current user password through the self-service auth route', async () => {
    axios.patch.mockResolvedValue({ data: { message: 'Password updated' } });

    await changeOwnPasswordResponse({
      current_password: 'old',
      new_password: 'new',
    });

    expect(axios.patch).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/auth/me/password',
      {
        current_password: 'old',
        new_password: 'new',
      },
      authConfig()
    );
  });

  it('persists GCS config through the canonical system resource with PUT', async () => {
    axios.put.mockResolvedValue({ data: { success: true } });

    await saveGcsConfigResponse({ mode: 'real', git_auto_push: false }, { timeout: 1100 });

    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/gcs-config',
      { mode: 'real', git_auto_push: false },
      authConfig({ timeout: 1100 })
    );
  });

  it('applies persisted GCS config through the canonical apply route', async () => {
    axios.post.mockResolvedValue({ data: { success: true } });

    await applyGcsConfigResponse({ timeout: 900 });

    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/gcs-config/apply',
      {},
      authConfig({ timeout: 900 })
    );
  });

  it('uses registry-backed env routes for GCS changes and fleet dry-run planning', async () => {
    axios.get.mockResolvedValue({ data: {} });
    axios.put.mockResolvedValue({ data: { changed_keys: ['MDS_MODE'] } });
    axios.post.mockResolvedValue({ data: { status: 'scheduled' } });

    const signal = new AbortController().signal;
    const preset = { project_id: 'p-a', expected_generation: 3, expected_revision: 0,
      profile: { version: 1, kind: 'mds-env-profile', scope: 'node', entries: { MDS_LOG_LEVEL: 'INFO' } } };
    await getProjectSettingsPreset(signal);
    await saveProjectSettingsPreset(preset, signal);
    const presetUrl = 'http://gcs.test:5030/api/v1/system/projects/current/settings-preset';
    expect(axios.get).toHaveBeenCalledWith(presetUrl, authConfig({ signal, timeout: 8000 }));
    expect(axios.put).toHaveBeenCalledWith(presetUrl, preset, authConfig({ signal, timeout: 12000 }));
    const gcsPreset = { ...preset, profile: { version: 2, kind: 'mds-env-profile', scope: 'gcs', entries: {} } };
    await getProjectSettingsPreset(signal, 'gcs');
    await saveProjectSettingsPreset(gcsPreset, signal, 'gcs');
    expect(axios.get).toHaveBeenCalledWith(`${presetUrl}?scope=gcs`, authConfig({ signal, timeout: 8000 }));
    expect(axios.put).toHaveBeenCalledWith(`${presetUrl}?scope=gcs`, gcsPreset, authConfig({ signal, timeout: 12000 }));
    const stage = { receiver: { hw_id: '2', node_uuid: 'uuid-2', candidate_id: 'c-2', runtime_mode: 'sitl' },
      project_id: 'p-a', expected_generation: 3, expected_revision: 1, expected_stage_id: null };
    await getReceiverSettingsPreset('2', signal);
    await stageReceiverSettingsPreset('2', stage, signal);
    expect(axios.get).toHaveBeenCalledWith(`${presetUrl}/receiver/2`, authConfig({ signal, timeout: 8000 }));
    expect(axios.put).toHaveBeenCalledWith(`${presetUrl}/receiver/2`, stage, authConfig({ signal, timeout: 12000 }));
    await getEnvRegistryResponse({ timeout: 700 });
    await getGcsEnvResponse({ timeout: 800 });
    await updateGcsEnvResponse({ dry_run: true, updates: { MDS_MODE: 'real' } }, { timeout: 900 });
    await applyGcsEnvResponse({ timeout: 1000 });
    await planFleetEnvResponse(
      { updates: { MDS_GCS_API_TOKEN_FILE: '/etc/mds/secrets/gcs-api.token' }, target_hw_ids: [1] },
      { timeout: 1100 }
    );
    await getFleetNodeEnvResponse('2', { timeout: 1200 });
    await updateFleetNodeEnvResponse('2', { updates: { MDS_CONNECTIVITY_BACKEND: 'none' } }, { timeout: 1300 });
    const reviewed = { expected_hw_id: '2', expected_revision: 'reviewed', dry_run: true, updates: { MDS_LOG_LEVEL: 'INFO' } };
    await patchFleetNodeEnvResponse('2', reviewed);
    expect(axios.patch).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/fleet/nodes/2', reviewed, authConfig({ timeout: 12000 })
    );

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/registry',
      authConfig({ timeout: 700 })
    );
    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/gcs',
      authConfig({ timeout: 800 })
    );
    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/gcs',
      { dry_run: true, updates: { MDS_MODE: 'real' } },
      authConfig({ timeout: 900 })
    );
    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/gcs/apply',
      {},
      authConfig({ timeout: 1000 })
    );
    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/fleet/plan',
      { updates: { MDS_GCS_API_TOKEN_FILE: '/etc/mds/secrets/gcs-api.token' }, target_hw_ids: [1] },
      authConfig({ timeout: 1100 })
    );
    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/fleet/nodes/2',
      authConfig({ timeout: 1200 })
    );
    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/env/fleet/nodes/2',
      { updates: { MDS_CONNECTIVITY_BACKEND: 'none' } },
      authConfig({ timeout: 1300 })
    );
  });

  it('fetches GCS Runtime status from the canonical system runtime resource', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getRuntimeStatusResponse({ timeout: 900 });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/system/runtime-status',
      authConfig({ timeout: 900 })
    );
  });

  it('uses canonical routes for Simurgh metadata and assistant turns', async () => {
    axios.get.mockResolvedValue({ data: {} });

    await getSimurghStatusResponse({ timeout: 700 });
    await getSimurghPolicyResponse({ timeout: 710 });
    await getSimurghToolsResponse({ includeExcluded: false }, { timeout: 720 });
    await getSimurghContextResponse({ timeout: 730 });
    await getSimurghSessionsResponse({ includeClosed: false }, { timeout: 740 });
    await getSimurghAuditResponse({ sessionId: 'sess/1' }, { timeout: 750 });
    await getSimurghAssistantTurnsResponse({ sessionId: 'sess/1', actor: 'dashboard', limit: 12 }, { timeout: 755 });
    await createSimurghAssistantTurnResponse({ message: 'status?' }, { timeout: 760 });

    expect(axios.get).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/simurgh/status',
      authConfig({ timeout: 700 })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/simurgh/policy',
      authConfig({ timeout: 710 })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      3,
      'http://gcs.test:5030/api/v1/simurgh/tools',
      authConfig({ timeout: 720, params: { include_excluded: 'false' } })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      4,
      'http://gcs.test:5030/api/v1/simurgh/context',
      authConfig({ timeout: 730 })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      5,
      'http://gcs.test:5030/api/v1/simurgh/sessions',
      authConfig({ timeout: 740, params: { include_closed: 'false' } })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      6,
      'http://gcs.test:5030/api/v1/simurgh/audit',
      authConfig({ timeout: 750, params: { session_id: 'sess/1' } })
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      7,
      'http://gcs.test:5030/api/v1/simurgh/assistant/turns',
      authConfig({ timeout: 755, params: { session_id: 'sess/1', actor: 'dashboard', limit: 12 } })
    );
    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/simurgh/assistant/turns',
      { message: 'status?' },
      authConfig({ timeout: 760 })
    );
  });

  it('streams Simurgh assistant turn events from the canonical SSE route', async () => {
    const chunks = [
      'event: progress\ndata: {"label":"Understanding request"}\n\n',
      'event: delta\ndata: {"text":"Done"}\n\n',
      'event: final\ndata: {"id":"turn_stream","content":"Done","session":{"id":"sess_stream"}}\n\n',
      'event: done\ndata: {"id":"turn_stream","session_id":"sess_stream"}\n\n',
    ];
    const reader = {
      read: jest.fn()
        .mockResolvedValueOnce({ value: Buffer.from(chunks[0]), done: false })
        .mockResolvedValueOnce({ value: Buffer.from(chunks[1]), done: false })
        .mockResolvedValueOnce({ value: Buffer.from(chunks[2]), done: false })
        .mockResolvedValueOnce({ value: Buffer.from(chunks[3]), done: false })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    const fetchImpl = jest.fn().mockResolvedValue({
      ok: true,
      body: { getReader: () => reader },
    });
    const events = [];

    const response = await streamSimurghAssistantTurnResponse(
      { message: 'status?' },
      { fetchImpl, signal: 'test-signal', onEvent: (event) => events.push(event) }
    );

    expect(fetchImpl).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/simurgh/assistant/turns/stream',
      expect.objectContaining({
        method: 'POST',
        credentials: 'include',
        signal: 'test-signal',
        body: JSON.stringify({ message: 'status?' }),
      })
    );
    expect(fetchImpl.mock.calls[0][1].headers).toEqual(expect.objectContaining({
      Accept: 'text/event-stream',
      'Content-Type': 'application/json',
    }));
    expect(events.map((event) => event.event)).toEqual(['progress', 'delta', 'final', 'done']);
    expect(response.data).toEqual(expect.objectContaining({
      id: 'turn_stream',
      content: 'Done',
      session: { id: 'sess_stream' },
    }));
  });

  it('uses canonical durable action-run snapshot, replay, and control routes', async () => {
    axios.get.mockResolvedValue({ data: {} });
    axios.post.mockResolvedValue({ data: {} });

    await getSimurghActionRunsResponse(
      { actor: 'dashboard', sessionId: 'sess/1', activeOnly: true, limit: 7 },
      { timeout: 800 },
    );
    await getSimurghActionRunResponse('run/1', { timeout: 810 });
    await getSimurghActionRunEventsResponse('run/1', { after: 4, limit: 25 }, { timeout: 820 });
    await controlSimurghActionRunResponse(
      'run/1',
      { actor: 'dashboard', action: 'cancel_remaining' },
      { timeout: 830 },
    );

    expect(axios.get).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/simurgh/action-runs',
      authConfig({
        timeout: 800,
        params: { actor: 'dashboard', session_id: 'sess/1', active_only: 'true', limit: 7 },
      }),
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/simurgh/action-runs/run%2F1',
      authConfig({ timeout: 810 }),
    );
    expect(axios.get).toHaveBeenNthCalledWith(
      3,
      'http://gcs.test:5030/api/v1/simurgh/action-runs/run%2F1/events',
      authConfig({ timeout: 820, params: { after: 4, limit: 25 } }),
    );
    expect(axios.post).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/simurgh/action-runs/run%2F1/controls',
      { actor: 'dashboard', action: 'cancel_remaining' },
      authConfig({ timeout: 830 }),
    );
  });

  it('streams durable action-run events with replay cursor', async () => {
    const chunks = [
      'id: 5\nevent: progress\ndata: {"id":5,"run_id":"run-1","event_type":"progress","payload":{"state":"running","step_index":2,"label":"Step 2/3: wait"}}\n\n',
      'id: 6\nevent: run_snapshot\ndata: {"run":{"run_id":"run-1","state":"succeeded","terminal":true},"replay_complete":true}\n\n',
    ];
    const reader = {
      read: jest.fn()
        .mockResolvedValueOnce({ value: Buffer.from(chunks[0]), done: false })
        .mockResolvedValueOnce({ value: Buffer.from(chunks[1]), done: false })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    const fetchImpl = jest.fn().mockResolvedValue({
      ok: true,
      body: { getReader: () => reader },
    });
    const events = [];

    const response = await streamSimurghActionRunEventsResponse(
      'run-1',
      { after: 4 },
      { fetchImpl, signal: 'run-signal', onEvent: (event) => events.push(event) },
    );

    expect(fetchImpl).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/simurgh/action-runs/run-1/events/stream?after=4',
      expect.objectContaining({ method: 'GET', signal: 'run-signal', credentials: 'include' }),
    );
    expect(events.map((event) => event.event)).toEqual(['progress', 'run_snapshot']);
    expect(response.data).toEqual(expect.objectContaining({ replay_complete: true }));
  });

  it('preserves HTTP status for Simurgh stream recovery decisions', async () => {
    const fetchImpl = jest.fn().mockResolvedValue({
      ok: false,
      status: 404,
      json: jest.fn().mockResolvedValue({ detail: 'unknown Simurgh session: expired' }),
    });

    await expect(streamSimurghAssistantTurnResponse(
      { message: 'status?', session_id: 'expired' },
      { fetchImpl },
    )).rejects.toMatchObject({
      message: 'unknown Simurgh session: expired',
      statusCode: 404,
    });
  });

  it('preserves plain-text SSE error details for Simurgh stream recovery decisions', async () => {
    const reader = {
      read: jest.fn()
        .mockResolvedValueOnce({
          value: Buffer.from('event: error\ndata: unknown Simurgh session: expired\n\n'),
          done: false,
        })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    const fetchImpl = jest.fn().mockResolvedValue({
      ok: true,
      body: { getReader: () => reader },
    });

    await expect(streamSimurghAssistantTurnResponse(
      { message: 'status?', session_id: 'expired' },
      { fetchImpl },
    )).rejects.toThrow('unknown Simurgh session: expired');
  });

  it('rejects Simurgh streams that end before a final answer', async () => {
    const reader = {
      read: jest.fn()
        .mockResolvedValueOnce({ value: Buffer.from('event: progress\ndata: {"label":"Working"}\n\n'), done: false })
        .mockResolvedValueOnce({ value: undefined, done: true }),
    };
    const fetchImpl = jest.fn().mockResolvedValue({
      ok: true,
      body: { getReader: () => reader },
    });

    await expect(streamSimurghAssistantTurnResponse(
      { message: 'status?' },
      { fetchImpl },
    )).rejects.toThrow('Simurgh stream ended before a final answer was received.');
  });

  it('fetches detailed fleet network metadata from the canonical network-details route', async () => {
    axios.get.mockResolvedValue({ data: [] });

    await getNetworkInfoResponse({ timeout: 1800 });

    expect(axios.get).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/fleet/network-details',
      authConfig({ timeout: 1800 })
    );
  });

  it('preserves commit intent when saving swarm config', async () => {
    axios.put.mockResolvedValue({ data: { success: true } });

    await saveSwarmConfigResponse([{ hw_id: '1' }], { commit: true, timeout: 3000 });

    expect(axios.put).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/config/swarm',
      {
        version: 1,
        assignments: [{ hw_id: '1' }],
      },
      authConfig({
        timeout: 3000,
        params: {
          commit: 'true',
        },
      })
    );
  });

  it('sends capture as a read-only preview with inactive scope only in the Apply body', async () => {
    axios.post.mockResolvedValue({ data: { saved: false, commands_sent: false } });
    const request = { revision: 'r1', assignments: [], cluster_id: '1', frame: 'body', height_mode: 'keep' };
    await previewSwarmCaptureResponse(request);
    expect(axios.post).toHaveBeenCalledWith('http://gcs.test:5030/api/v1/config/swarm/capture-preview', request,
      authConfig({ timeout: 15000 }));
    await saveSwarmConfigResponse([], { revision: 'r1', requireInactiveHwIds: ['1', '2'] });
    expect(axios.put).toHaveBeenCalledWith('http://gcs.test:5030/api/v1/config/swarm',
      { version: 1, assignments: [], revision: 'r1', require_inactive_hw_ids: ['1', '2'] },
      authConfig({ params: { commit: 'false' } }));
  });
});
