import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const mockConfigObservation = jest.fn();
jest.mock('../contexts/ObservationContext', () => ({
  useObservationResource: (name) => name === 'config' ? mockConfigObservation() : { response: null },
}));

const mockGetProjectSettingsPreset = jest.fn();
const mockGetReceiverSettingsPreset = jest.fn();
const mockStageReceiverSettingsPreset = jest.fn();
const mockRemoveReceiverSettingsPreset = jest.fn();
const mockListFleetCandidates = jest.fn();
jest.mock('../services/fleetEnrollmentApiService', () => ({
  listFleetCandidates: (...args) => mockListFleetCandidates(...args),
}));
const mockSaveProjectSettingsPreset = jest.fn();
const mockGetEnvRegistryResponse = jest.fn();
const mockGetGcsEnvResponse = jest.fn();
const mockGetUnifiedGitStatusResponse = jest.fn();
const mockGetFleetNodeEnvResponse = jest.fn();
const mockUpdateGcsEnvResponse = jest.fn();
const mockPatchFleetNodeEnvResponse = jest.fn();
const mockApplyGcsEnvResponse = jest.fn();

jest.mock('../services/gcsApiService', () => ({
  getProjectSettingsPreset: (...args) => mockGetProjectSettingsPreset(...args),
  getReceiverSettingsPreset: (...args) => mockGetReceiverSettingsPreset(...args),
  stageReceiverSettingsPreset: (...args) => mockStageReceiverSettingsPreset(...args),
  removeReceiverSettingsPreset: (...args) => mockRemoveReceiverSettingsPreset(...args),
  saveProjectSettingsPreset: (...args) => mockSaveProjectSettingsPreset(...args),
  getEnvRegistryResponse: (...args) => mockGetEnvRegistryResponse(...args),
  getGcsEnvResponse: (...args) => mockGetGcsEnvResponse(...args),
  getUnifiedGitStatusResponse: (...args) => mockGetUnifiedGitStatusResponse(...args),
  getFleetNodeEnvResponse: (...args) => mockGetFleetNodeEnvResponse(...args),
  updateGcsEnvResponse: (...args) => mockUpdateGcsEnvResponse(...args),
  patchFleetNodeEnvResponse: (...args) => mockPatchFleetNodeEnvResponse(...args),
  applyGcsEnvResponse: (...args) => mockApplyGcsEnvResponse(...args),
}));

const EnvironmentsPage = require('./EnvironmentsPage').default;

const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;
const originalAnchorClick = HTMLAnchorElement.prototype.click;

const registryPayload = {
  version: 1,
  registry_hash: 'abc123456789def',
  entries: [],
};

const timeoutEntry = {
  name: 'MDS_ULOG_PROXY_TIMEOUT_SEC',
  title: 'ULog proxy timeout seconds',
  docs: 'docs/guides/logging-system.md',
  scope: 'gcs',
  domain: 'logging',
  value_type: 'float',
  value: null,
  value_present: false,
  default: 30,
  effective_value: '40.0',
  effective_source: 'process',
  exclusive_minimum: 0,
  editable: true,
  ui_visibility: 'advanced',
  restart_required: 'gcs',
};

const envPayload = {
  revision: 'file-revision-1',
  config_path: '/etc/mds/gcs.env',
  config_present: true,
  registry_version: 1,
  registry_hash: 'abc123456789def',
  unknown_keys: ['OLD_PORT'],
  deprecated_keys: [],
  warnings: ['This GCS env file contains unregistered keys.'],
  values: [
    timeoutEntry,
    {
      name: 'MDS_MODE',
      title: 'Runtime mode',
      scope: 'gcs',
      domain: 'runtime',
      value_type: 'string',
      value: 'sitl',
      value_present: true,
      secret: false,
      secret_configured: false,
      default: 'sitl',
      editable: true,
      ui_visibility: 'operator',
      restart_required: 'gcs',
      apply_action: 'restart_gcs',
      allowed_values: ['real', 'sitl'],
      docs: 'docs/guides/runtime-config-sources.md',
      deprecated: false,
      replacement: null,
      notes: 'Host-local runtime mode.',
    },
    {
      name: 'MDS_AUTH_ENABLED',
      title: 'Dashboard auth',
      scope: 'gcs',
      domain: 'auth',
      value_type: 'boolean',
      value: 'false',
      value_present: true,
      secret: false,
      secret_configured: false,
      default: false,
      editable: true,
      ui_visibility: 'operator',
      restart_required: 'gcs',
      apply_action: 'restart_gcs',
      allowed_values: [true, false],
      docs: 'docs/guides/gcs-auth.md',
      deprecated: false,
      replacement: null,
      notes: '',
    },
    {
      name: 'MDS_AUTH_USERS_FILE',
      title: 'Auth users file',
      scope: 'gcs',
      domain: 'auth',
      value_type: 'path',
      value: '/etc/mds/auth/users.json',
      value_present: true,
      secret: false,
      secret_configured: false,
      default: '/etc/mds/auth/users.json',
      editable: true,
      ui_visibility: 'advanced',
      restart_required: 'gcs',
      apply_action: 'restart_gcs',
      allowed_values: [],
      docs: 'docs/guides/gcs-auth.md',
      deprecated: false,
      replacement: null,
      notes: '',
    },
    {
      name: 'MDS_AGENT_ACTION_CIRCUIT_BREAKER',
      title: 'Simurgh non-action circuit breaker',
      scope: 'agent',
      domain: 'agent',
      source_of_truth: '/etc/mds/gcs.env',
      value_type: 'boolean',
      value: 'true',
      value_present: true,
      secret: false,
      secret_configured: false,
      default: true,
      editable: true,
      ui_visibility: 'operator',
      restart_required: 'gcs',
      apply_action: 'restart_gcs',
      allowed_values: [true, false],
      docs: 'docs/guides/simurgh-operator.md',
      deprecated: false,
      replacement: null,
      notes: 'Primary field safety switch.',
    },
  ],
};

const fleetPayload = {
  git_status: {
    1: {
      pos_id: 1,
      hw_id: '1',
      ip: '192.0.2.10',
      env_runtime: {
        status_source: 'registry',
        registry_version: 1,
        registry_hash: 'abc123456789def',
        local_env_path: '/etc/mds/local.env',
        local_env_present: true,
        node_identity_path: '/etc/mds/node_identity.json',
        node_identity_present: true,
        runtime_mode: 'real',
        runtime_mode_source: 'env:MDS_MODE',
        hw_id: 1,
        hw_id_source: 'env:MDS_HW_ID',
        configured_key_count: 7,
        configured_node_key_count: 5,
        registered_node_key_count: 20,
        unknown_keys: [],
        deprecated_keys: [],
        warnings: [],
      },
    },
  },
};

const nodeEnvPayload = {
  revision: 'node-1-v1',
  hw_id: '1',
  endpoint: 'http://192.0.2.10:7070/api/v1/system/env',
  reachable: true,
  config_path: '/etc/mds/local.env',
  config_present: true,
  registry_version: 1,
  registry_hash: 'abc123456789def',
  unknown_keys: [],
  deprecated_keys: [],
  summary: fleetPayload.git_status[1].env_runtime,
  warnings: [],
  values: [
    {
      name: 'MDS_CONNECTIVITY_BACKEND',
      title: 'Connectivity backend',
      scope: 'node',
      domain: 'connectivity',
      source_of_truth: '/etc/mds/local.env',
      value_type: 'string',
      value: 'smart-wifi-manager',
      value_present: true,
      secret: false,
      secret_configured: false,
      default: 'none',
      editable: true,
      ui_visibility: 'operator',
      restart_required: 'node_service',
      apply_action: 'restart_node_service',
      allowed_values: ['none', 'smart-wifi-manager'],
      docs: 'docs/guides/connectivity-runtime.md',
      deprecated: false,
      replacement: null,
      notes: 'Optional connectivity sidecar.',
    },
  ],
};

const nodeLog = {
  ...nodeEnvPayload.values[0], name: 'MDS_LOG_LEVEL', title: 'Log level', domain: 'logging',
  value: 'INFO', default: 'INFO', allowed_values: ['INFO', 'DEBUG'],
};

function importNodeProfile(entries, overrides = {}) {
  const profile = { version: 1, kind: 'mds-env-profile', scope: 'node', hw_id: '99', entries, ...overrides };
  const file = new File([JSON.stringify(profile)], 'node.json');
  fireEvent.change(screen.getByLabelText('Import selected drone env profile file'), { target: { files: [file] } });
}

async function openNodes() {
  renderPage();
  fireEvent.click(await screen.findByRole('button', { name: /fleet nodes/i }));
  await screen.findByText('Connectivity backend');
}

function reportedNodes() {
  mockGetUnifiedGitStatusResponse.mockResolvedValueOnce({ data: { git_status: {
    ...fleetPayload.git_status,
    2: { ...fleetPayload.git_status[1], hw_id: '2', pos_id: 7 },
  } } });
}

function pickNode(id) {
  fireEvent.change(screen.getByRole('combobox', { name: 'Aircraft' }), { target: { value: id } });
}

async function importProfile(entries, overrides = {}) {
  const profile = { version: 1, kind: 'mds-env-profile', scope: 'gcs', entries, ...overrides };
  const file = new File([JSON.stringify(profile)], 'profile.json', { type: 'application/json' });
  await screen.findByText('Runtime mode');
  fireEvent.change(screen.getByLabelText('Import GCS env profile file'), { target: { files: [file] } });
}

function renderPage() {
  return render(
    <MemoryRouter future={{ v7_relativeSplatPath: true, v7_startTransition: true }}>
      <EnvironmentsPage />
    </MemoryRouter>
  );
}

describe('EnvironmentsPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockConfigObservation.mockReturnValue({ response: null });
    mockListFleetCandidates.mockResolvedValue({ data: { candidates: [] } });
    mockGetReceiverSettingsPreset.mockRejectedValue(new Error('Unavailable'));
    mockStageReceiverSettingsPreset.mockReset();
    mockRemoveReceiverSettingsPreset.mockReset();
    URL.createObjectURL = jest.fn(() => 'blob:env-profile');
    URL.revokeObjectURL = jest.fn();
    HTMLAnchorElement.prototype.click = jest.fn();
    mockGetEnvRegistryResponse.mockResolvedValue({ data: registryPayload });
    mockGetGcsEnvResponse.mockResolvedValue({ data: envPayload });
    mockGetUnifiedGitStatusResponse.mockResolvedValue({ data: fleetPayload });
    mockGetFleetNodeEnvResponse.mockImplementation(async (id) => ({ data: {
      ...nodeEnvPayload, hw_id: id, revision: `node-${id}-v1`, values: [...nodeEnvPayload.values, nodeLog],
    } }));
    mockUpdateGcsEnvResponse.mockImplementation(async ({ updates, dry_run }) => {
      const changes = Object.entries(updates).flatMap(([name, value]) => {
        const previous = envPayload.values.find((entry) => entry.name === name);
        const after = name === timeoutEntry.name ? Number(value).toFixed(1) : String(value);
        return previous?.value === after ? [] : [{
          name, before_present: Boolean(previous?.value_present), before: previous?.value ?? null, after,
        }];
      });
      return { data: {
        success: true,
        dry_run: Boolean(dry_run),
        revision: dry_run ? envPayload.revision : 'file-revision-2',
        changes,
        changed_keys: dry_run ? [] : changes.map(({ name }) => name),
        restart_required: true,
        config_path: envPayload.config_path,
      } };
    });
    mockPatchFleetNodeEnvResponse.mockImplementation(async (id, payload) => {
      const changes = Object.entries(payload.updates).map(([name, value]) => {
        const previous = [...nodeEnvPayload.values, nodeLog].find((entry) => entry.name === name);
        return { name, before_present: true, before: previous.value, after: String(value) };
      });
      return { data: {
        hw_id: id, success: true, dry_run: Boolean(payload.dry_run),
        revision: payload.dry_run ? payload.expected_revision : `node-${id}-v2`,
        changes, changed_keys: payload.dry_run ? [] : changes.map(({ name }) => name),
        restart_required: true, config_path: nodeEnvPayload.config_path,
      } };
    });
    mockApplyGcsEnvResponse.mockResolvedValue({
      data: {
        success: true,
        status: 'scheduled',
        message: 'GCS restart scheduled.',
        scheduled: true,
        restart_delay_ms: 2000,
      },
    });
  });

  afterEach(() => {
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    HTMLAnchorElement.prototype.click = originalAnchorClick;
  });

  describe('staged receiver preferences', () => {
    const key = 'MDS_PX4_PARAMETER_METADATA_CACHE_TTL_DAYS';
    const otherKey = 'MDS_PX4_PARAMETER_METADATA_CACHE_MAX_ENTRIES';
    const receiver = { hw_id: '2', candidate_id: 'candidate-2', node_uuid: 'uuid-2', runtime_mode: 'real' };
    const prefs = { project_id: 'p-a', project_name: 'Project A', workspace_generation: 3, revision: 1,
      profile: { kind: 'mds-env-profile', version: 1, scope: 'node', entries: { [key]: '10', [otherKey]: '25' } },
      settings: [
        { name: key, title: 'Description cache age (days)', value_type: 'float', allowed_values: [], default: '14' },
        { name: otherKey, title: 'Description cache count', value_type: 'integer', allowed_values: [], default: '50' },
      ] };
    const view = { receiver, project_id: prefs.project_id, workspace_generation: prefs.workspace_generation, revision: prefs.revision };
    const staged = { ...view, stage_id: 'stage-a' };
    const node = { ...nodeEnvPayload, hw_id: '2', node_uuid: receiver.node_uuid, revision: 'node-v1',
      values: prefs.settings.map((entry, i) => ({ ...entry, value_present: true, value: i ? '50' : '14',
        effective_value: i ? null : '14', editable: true, deprecated: false, secret: false, restart_required: 'node_service' })) };

    beforeEach(() => {
      mockGetUnifiedGitStatusResponse.mockResolvedValue({ data: { git_status: {} } });
      mockConfigObservation.mockReturnValue({ response: { data: [{ hw_id: '2', pos_id: 2, callsign: 'Receiver' }] } });
      mockListFleetCandidates.mockResolvedValue({ data: { candidates: [{ ...receiver, registration_state: 'accepted' }] } });
      mockGetProjectSettingsPreset.mockResolvedValue({ data: prefs });
      mockGetReceiverSettingsPreset.mockResolvedValue({ data: { ...view, staged: null } });
      mockGetFleetNodeEnvResponse.mockRejectedValue(new Error('Offline'));
      mockStageReceiverSettingsPreset.mockImplementation(async () => {
        const data = { ...view, staged };
        mockGetReceiverSettingsPreset.mockResolvedValue({ data });
        return { data };
      });
    });

    async function stageOffline() {
      const { unmount } = renderPage();
      fireEvent.click(await screen.findByRole('button', { name: 'Fleet nodes' }));
      await waitFor(() => expect(screen.getByRole('combobox', { name: 'Aircraft' })).toHaveValue('2'));
      const stageButton = await screen.findByRole('button', { name: 'Stage project preset' });
      expect(screen.queryByRole('button', { name: 'Review staged preset' })).not.toBeInTheDocument();
      fireEvent.click(stageButton);
      await screen.findByText(/Preset staged for this receiver/);
      expect(screen.queryByRole('button', { name: 'Stage project preset' })).not.toBeInTheDocument();
      return unmount;
    }

    test('removes a pending preset while the companion is offline', async () => {
      await stageOffline();
      mockRemoveReceiverSettingsPreset.mockResolvedValue({ data: { ...view, staged: null } });
      fireEvent.click(screen.getByRole('button', { name: 'Remove staged preset' }));
      expect(await screen.findByRole('button', { name: 'Stage project preset' })).toBeVisible();
      expect(mockRemoveReceiverSettingsPreset).toHaveBeenCalledWith('2', staged.stage_id, expect.any(AbortSignal));
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
    });

    async function openReviewWithLostSaveReply() {
      mockGetFleetNodeEnvResponse.mockResolvedValue({ data: node });
      mockPatchFleetNodeEnvResponse.mockImplementation(async (id, payload) => {
        if (!payload.dry_run) throw new Error('Save reply lost');
        return { data: { hw_id: id, node_uuid: receiver.node_uuid, runtime_mode: receiver.runtime_mode,
          dry_run: true, revision: payload.expected_revision,
          changes: Object.entries(payload.updates).map(([name, after]) => ({
            name, before_present: true, before: node.values.find(row => row.name === name).value, after,
          })) } };
      });
      fireEvent.click(screen.getByRole('button', { name: 'Review staged preset' }));
      return within(await screen.findByRole('dialog', { name: 'Review settings for Receiver' }));
    }

    test('stages offline, compares the verified receiver, and saves only checked changes', async () => {
      await stageOffline();
      expect(mockStageReceiverSettingsPreset).toHaveBeenCalledWith('2', {
        receiver, project_id: 'p-a', expected_generation: 3, expected_revision: 1, expected_stage_id: null,
      }, expect.any(AbortSignal));
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
      mockGetFleetNodeEnvResponse.mockResolvedValue({ data: node });
      mockPatchFleetNodeEnvResponse.mockImplementation(async (id, payload) => {
        const changes = Object.entries(payload.updates).map(([name, after]) => ({
          name, before_present: true, before: node.values.find(row => row.name === name).value, after,
        }));
        if (!payload.dry_run) mockGetFleetNodeEnvResponse.mockResolvedValue({ data: {
          ...node, revision: 'node-v2', values: node.values.map(row =>
            Object.hasOwn(payload.updates, row.name) ? { ...row, value: payload.updates[row.name] } : row),
        } });
        return { data: { hw_id: id, node_uuid: receiver.node_uuid, runtime_mode: receiver.runtime_mode, dry_run: !!payload.dry_run, revision: payload.dry_run ? 'node-v1' : 'node-v2',
          success: true, restart_required: true, changes, changed_keys: payload.dry_run ? [] : Object.keys(payload.updates) } };
      });
      fireEvent.click(screen.getByRole('button', { name: 'Review staged preset' }));
      const dialog = within(await screen.findByRole('dialog', { name: 'Review settings for Receiver' }));
      expect(dialog.getByText('Unavailable')).toBeVisible();
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenLastCalledWith('2', {
        expected_hw_id: '2', expected_revision: 'node-v1', staged_preset: staged, dry_run: true, updates: prefs.profile.entries,
      });
      fireEvent.click(dialog.getByRole('checkbox', { name: `Include ${key}` }));
      fireEvent.click(dialog.getByRole('button', { name: 'Save selected changes' }));
      const result = within(await screen.findByRole('region', { name: 'Preset save result' }));
      expect(result.getByRole('heading', { name: 'Readback from Receiver' })).toBeVisible();
      expect(result.getByText('25')).toBeVisible();
      expect(result.getByText('Unavailable')).toBeVisible();
      expect(result.queryByText('Description cache age (days)')).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenLastCalledWith('2', {
        expected_hw_id: '2', expected_revision: 'node-v1', staged_preset: staged, updates: { [otherKey]: '25' },
      });
    });

    test('refuses to review a newer revision or a different receiver without another explicit stage', async () => {
      await stageOffline();
      mockGetProjectSettingsPreset.mockResolvedValue({ data: { ...prefs, revision: 2 } });
      mockGetReceiverSettingsPreset.mockResolvedValue({ data: { ...view, revision: 2, staged } });
      fireEvent.click(screen.getByRole('button', { name: 'Review staged preset' }));
      expect(await screen.findByText(/Staged preset is out of date/)).toBeVisible();
      expect(screen.queryByRole('button', { name: 'Review staged preset' })).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Stage project preset' })).toBeEnabled();
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
    });

    test('discards late staged comparison when the student selects another receiver', async () => {
      mockConfigObservation.mockReturnValue({ response: { data: [
        { hw_id: '2', pos_id: 2, callsign: 'Receiver' }, { hw_id: '3', pos_id: 3, callsign: 'Another receiver' },
      ] } });
      mockListFleetCandidates.mockResolvedValue({ data: { candidates: [
        { ...receiver, registration_state: 'accepted' },
        { ...receiver, hw_id: '3', node_uuid: 'uuid-3', candidate_id: 'candidate-3', registration_state: 'accepted' },
      ] } });
      await stageOffline();
      let complete;
      mockGetReceiverSettingsPreset.mockImplementationOnce(() => new Promise(resolve => { complete = resolve; }));
      fireEvent.click(screen.getByRole('button', { name: 'Review staged preset' }));
      pickNode('3');
      await screen.findByRole('region', { name: 'Project preset for Another receiver' });
      await act(async () => complete({ data: { ...view, staged } }));
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
      expect(screen.getByRole('combobox', { name: 'Aircraft' })).toHaveValue('3');
    });

    test('requires a fresh review after a staged save conflict', async () => {
      await stageOffline();
      mockGetFleetNodeEnvResponse.mockResolvedValue({ data: node });
      mockPatchFleetNodeEnvResponse.mockImplementation(async (id, payload) => {
        if (!payload.dry_run) throw Object.assign(new Error('Revision changed'), { response: { status: 409 } });
        return { data: { hw_id: id, node_uuid: receiver.node_uuid, runtime_mode: receiver.runtime_mode,
          dry_run: true, revision: payload.expected_revision,
          changes: Object.entries(payload.updates).map(([name, after]) => ({
            name, before_present: true, before: node.values.find(row => row.name === name).value, after,
          })) } };
      });
      fireEvent.click(screen.getByRole('button', { name: 'Review staged preset' }));
      const dialog = within(await screen.findByRole('dialog', { name: 'Review settings for Receiver' }));
      fireEvent.click(dialog.getByRole('button', { name: 'Save selected changes' }));
      expect(await screen.findByText('Project preset or receiver settings changed')).toBeVisible();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
    });

    test.each([
      ['receiver replaced', 'other-uuid', 'Unavailable', 'Unavailable'],
      ['receiver unavailable', null, 'Unavailable', 'Unavailable'],
      ['same receiver changed', receiver.node_uuid, '20', '14'],
      ['same receiver matches', receiver.node_uuid, '10', '14'],
    ])('reads once and leaves the staged save unconfirmed when %s', async (scenario, uuid, saved, running) => {
      await stageOffline();
      const dialog = await openReviewWithLostSaveReply();
      fireEvent.click(dialog.getByRole('checkbox', { name: `Include ${otherKey}` }));
      const priorReads = mockGetFleetNodeEnvResponse.mock.calls.length;
      let settleReadback;
      mockGetFleetNodeEnvResponse.mockImplementationOnce(() => new Promise((resolve, reject) => {
        settleReadback = () => {
          if (!uuid) return reject(new Error('Receiver offline'));
          const values = node.values.map(row => row.name !== key ? row : {
            ...row, value: scenario === 'same receiver matches' ? '10' : '20',
            title: scenario === 'receiver replaced' ? 'Replacement settings' : row.title,
          });
          resolve({ data: { ...node, revision: 'node-v2', node_uuid: uuid, values } });
        };
      }));
      fireEvent.click(dialog.getByRole('button', { name: 'Save selected changes' }));
      await waitFor(() => expect(settleReadback).toBeDefined());
      const showedStaleComparison = !!screen.queryByRole('region', { name: 'Preset save result' });
      const couldToggleAdvanced = !screen.getByRole('button', { name: 'Advanced' }).disabled;
      await act(async () => settleReadback());
      expect(showedStaleComparison).toBe(false);
      expect(couldToggleAdvanced).toBe(false);

      const detail = saved === 'Unavailable' ? 'Current saved values could not be verified.'
        : scenario === 'same receiver matches' ? 'Saved values match the review.' : 'Saved values differ from the review.';
      expect(await screen.findByText('Save unconfirmed')).toBeVisible();
      expect(screen.getByText(detail)).toBeVisible();
      const result = within(screen.getByRole('region', { name: 'Preset save result' }));
      const readings = result.getAllByRole('definition');
      expect(readings.map(value => value.textContent)).toEqual([saved, running]);
      expect(screen.queryByText('Replacement settings')).not.toBeInTheDocument();
      expect(screen.queryByText('Settings saved for Receiver')).not.toBeInTheDocument();
      expect(mockGetFleetNodeEnvResponse).toHaveBeenCalledTimes(priorReads + 1);
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
      expect(mockStageReceiverSettingsPreset).toHaveBeenCalledTimes(1);
    });

    test('refresh reads the running preference again after restart without repeating the interrupted save', async () => {
      await stageOffline();
      const dialog = await openReviewWithLostSaveReply();
      fireEvent.click(dialog.getByRole('checkbox', { name: `Include ${otherKey}` }));
      const readback = running => ({ data: { ...node, revision: 'same-saved-file', values: node.values.map(row =>
        row.name === key ? { ...row, value: '10', effective_value: running } : row) } });
      mockGetFleetNodeEnvResponse.mockResolvedValue(readback('14'));
      fireEvent.click(dialog.getByRole('button', { name: 'Save selected changes' }));
      await screen.findByText('Save unconfirmed');
      const readings = () => within(screen.getByRole('region', { name: 'Preset save result' }))
        .getAllByRole('definition').map(item => item.textContent);
      expect(readings()).toEqual(['10', '14']);
      const before = mockGetFleetNodeEnvResponse.mock.calls.length;
      mockGetFleetNodeEnvResponse.mockResolvedValue(readback('10'));
      fireEvent.click(screen.getByRole('button', { name: 'Refresh environments' }));
      await waitFor(() => expect(readings()).toEqual(['10', '10']));
      expect(mockGetFleetNodeEnvResponse).toHaveBeenCalledTimes(before + 1);
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
      expect(mockStageReceiverSettingsPreset).toHaveBeenCalledTimes(1);
    });

    test('a manual reload after an identity mismatch still checks the staged receiver', async () => {
      await stageOffline();
      const dialog = await openReviewWithLostSaveReply();
      mockGetFleetNodeEnvResponse.mockResolvedValue({ data: { ...node, node_uuid: 'replacement-uuid' } });
      fireEvent.click(dialog.getByRole('button', { name: 'Save selected changes' }));
      await screen.findByText('Save unconfirmed');
      fireEvent.click(screen.getByRole('button', { name: 'Reload settings for Receiver' }));
      await screen.findByText('The enrolled receiver could not be verified.');
      expect(screen.getByRole('button', { name: 'Reload settings for Receiver' })).toBeVisible();
      expect(screen.queryByRole('button', { name: 'Edit ' + key })).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
    });

    test.each(['receiver', 'project'])('drops the staged readback after changing %s', async (target) => {
      if (target === 'receiver') {
        mockConfigObservation.mockReturnValue({ response: { data: [
          { hw_id: '2', pos_id: '2', callsign: 'Receiver' }, { hw_id: '3', pos_id: '3', callsign: 'Another receiver' },
        ] } });
        mockListFleetCandidates.mockResolvedValue({ data: { candidates: [
          { ...receiver, registration_state: 'accepted' },
          { ...receiver, hw_id: '3', node_uuid: 'uuid-3', candidate_id: 'candidate-3', registration_state: 'accepted' },
        ] } });
      }
      const unmount = await stageOffline();
      const dialog = await openReviewWithLostSaveReply();
      let finish;
      mockGetFleetNodeEnvResponse.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
      fireEvent.click(dialog.getByRole('button', { name: 'Save selected changes' }));
      await waitFor(() => expect(finish).toBeDefined());

      if (target === 'receiver') {
        pickNode('3');
        await screen.findByRole('region', { name: 'Project preset for Another receiver' });
      } else {
        unmount();
        mockGetProjectSettingsPreset.mockResolvedValue({ data: { ...prefs, project_id: 'p-b', project_name: 'Project B', workspace_generation: 4 } });
        mockGetReceiverSettingsPreset.mockResolvedValue({ data: { ...view, project_id: 'p-b', workspace_generation: 4, staged } });
        renderPage();
        fireEvent.click(screen.getByRole('button', { name: 'Fleet nodes' }));
        await screen.findByText(/Project B/);
      }

      await act(async () => finish({ data: { ...node, revision: 'node-v2' } }));
      expect(screen.queryByText('Save unconfirmed')).not.toBeInTheDocument();
      expect(screen.queryByRole('region', { name: 'Preset save result' })).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
    });

    test('refuses to review online values from a different bootstrap identity', async () => {
      await stageOffline();
      mockGetFleetNodeEnvResponse.mockResolvedValue({ data: { ...node, node_uuid: 'other',
        values: [{ ...node.values[0], title: 'Replacement settings' }] } });
      fireEvent.click(screen.getByRole('button', { name: 'Review staged preset' }));
      expect(await screen.findByText('Receiver not verified')).toBeVisible();
      expect(screen.queryByText('Replacement settings')).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
    });
  });

  describe('project settings preset', () => {
    const envelope = entries => ({ version: 1, kind: 'mds-env-profile', scope: 'node', entries });
    const docsKey = 'MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED';
    const baseline = {
      project_id: 'p-a', project_name: 'Project A', workspace_generation: 3, revision: 0,
      profile: envelope({}), settings: [{ name: 'MDS_LOG_LEVEL', title: 'Log level',
        domain: 'logging', value_type: 'string', default: 'INFO', allowed_values: ['INFO', 'DEBUG', 'WARNING'] },
        { name: docsKey, title: 'Online parameter descriptions', domain: 'px4', value_type: 'boolean',
          default: 'true', allowed_values: ['true', 'false'] }],
    };
    beforeEach(() => {
      mockGetProjectSettingsPreset.mockResolvedValue({ data: baseline });
      mockSaveProjectSettingsPreset.mockImplementation(async ({ profile, expected_revision }) => ({
        data: { ...baseline, revision: expected_revision + 1, profile },
      }));
    });

    test('retiring unverified fields requires a separate review of the exact names against the selected project', async () => {
      mockGetProjectSettingsPreset.mockResolvedValue({ data: { ...baseline, revision: 3, unverified_keys: ['MDS_FORMER_SETTING'] } });
      await openPreset();
      const retire = await screen.findByRole('button', { name: 'Review retirement' });
      expect(screen.getByRole('button', { name: 'Export saved project preset' })).toBeDisabled();
      fireEvent.click(retire);
      const dialog = screen.getByRole('dialog');
      expect(within(dialog).getByText(/Remove from the current preset/)).toHaveTextContent('MDS_FORMER_SETTING');
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
      fireEvent.click(within(dialog).getByRole('button', { name: 'Save preset' }));
      await waitFor(() => expect(mockSaveProjectSettingsPreset).toHaveBeenCalledWith(expect.objectContaining({
        project_id: 'p-a', expected_generation: 3, expected_revision: 3, retire_unverified: ['MDS_FORMER_SETTING'],
      }), expect.anything(), 'node'));
    });

    async function openPreset() {
      renderPage();
      await screen.findByText('Runtime mode');
      expect(mockGetProjectSettingsPreset).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: 'Project preset' }));
      await screen.findByRole('region', { name: 'Project settings preset' });
    }

    test('shows the fleet-wide LAN/VPN path control without a second per-aircraft switch', async () => {
      const name = 'MDS_SMART_SWARM_PEER_PATH_QUALITY_ENABLED';
      mockGetProjectSettingsPreset.mockResolvedValue({ data: { ...baseline, settings: [...baseline.settings,
        { name, title: 'LAN/VPN peer path', domain: 'smart_swarm', group_label: 'Smart Swarm',
          value_type: 'boolean', default: true, allowed_values: ['true', 'false'],
          ui_visibility: 'advanced', editable: true }] } });
      await openPreset();
      const policy = await screen.findByRole('region', { name: 'LAN and VPN peer path policy' });
      expect(policy).toBeVisible();
      expect(screen.getByText('Fleet-wide Smart Swarm setting')).toBeVisible();
      expect(within(policy).getByRole('radio', { name: 'Inherited (Enabled)' })).toBeChecked();
      expect(screen.queryByText('LAN/VPN peer path', { selector: 'h3' })).not.toBeInTheDocument();
      fireEvent.click(within(policy).getByRole('radio', { name: 'Disabled' }));
      expect(screen.getByRole('button', { name: 'Review changes' })).toBeVisible();
    });

    function importPreset(profile) {
      fireEvent.change(screen.getByLabelText('Import project preset file'), {
        target: { files: [new File([typeof profile === 'string' ? profile : JSON.stringify(profile)], 'sample.json')] },
      });
    }

    test('finds advanced preset fields by alias and retains hidden edits across filters', async () => {
      const name = 'MDS_SMART_SWARM_SOURCE_MAX_AGE_SEC';
      mockGetProjectSettingsPreset.mockResolvedValue({ data: { ...baseline, settings: [...baseline.settings,
        { name, title: 'Leader freshness age (s)', domain: 'smart_swarm', group_label: 'Smart Swarm',
          params_attribute: 'SMART_SWARM_SOURCE_MAX_AGE_SEC', ui_visibility: 'advanced',
          value_type: 'float', default: '1.5', exclusive_minimum: 0, allowed_values: [] }] } });
      await openPreset();
      await screen.findByRole('combobox', { name: 'Log level' });
      expect(screen.queryByRole('spinbutton', { name: 'Leader freshness age (s)' })).not.toBeInTheDocument();
      fireEvent.change(screen.getByRole('textbox', { name: 'Search project settings' }),
        { target: { value: 'Params.SMART_SWARM_SOURCE_MAX_AGE_SEC' } });
      fireEvent.click(await screen.findByRole('checkbox', { name: 'Inherit Leader freshness age (s)' }));
      fireEvent.change(screen.getByRole('spinbutton', { name: 'Leader freshness age (s)' }), { target: { value: '1.8' } });
      fireEvent.change(screen.getByRole('textbox', { name: 'Search project settings' }), { target: { value: 'no matches' } });
      expect(await screen.findByText('No matching settings')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      const dialog = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(dialog.getByText('Leader freshness age (s)')).toBeVisible();
      expect(dialog.getByText('1.8')).toBeVisible();
    });

    test('rejected related values preserve the draft and show the correction without an uncertain save', async () => {
      mockSaveProjectSettingsPreset.mockRejectedValue({ response: { status: 422,
        data: { detail: { settings_errors: ['Stable recovery time must be shorter than the election wait'] } } } });
      await openPreset();
      fireEvent.change(await screen.findByRole('combobox', { name: 'Log level' }), { target: { value: 'DEBUG' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Save preset' }));
      expect(await screen.findByText('Stable recovery time must be shorter than the election wait')).toBeVisible();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(screen.getByRole('combobox', { name: 'Log level' })).toHaveValue('DEBUG');
      expect(screen.queryByText('Preset save unconfirmed')).not.toBeInTheDocument();
      expect(mockGetProjectSettingsPreset).toHaveBeenCalledTimes(1);
    });

    test('reviews an inherited value, saves an explicit default, and clears back to inherited', async () => {
      await openPreset();
      const level = await screen.findByRole('combobox', { name: 'Log level' });
      expect(level).toHaveValue('');
      expect(within(level).getByRole('option', { name: 'Inherited (INFO)' })).toBeVisible();
      fireEvent.change(level, { target: { value: 'INFO' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      const dialog = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(dialog.getByText('Project A')).toBeVisible();
      fireEvent.click(dialog.getByText('Details'));
      expect(dialog.getByText('Saved with this project. Apply to a companion from Fleet nodes.')).toBeVisible();
      expect(dialog.getByText('Inherited (INFO)')).toBeVisible();
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
      const include = dialog.getByRole('checkbox', { name: 'Include MDS_LOG_LEVEL' });
      fireEvent.click(include);
      expect(dialog.getByRole('button', { name: 'Save preset' })).toBeDisabled();
      fireEvent.click(include);
      fireEvent.click(dialog.getByRole('button', { name: 'Save preset' }));
      expect(await screen.findByText('Project preset saved')).toBeVisible();
      expect(mockSaveProjectSettingsPreset).toHaveBeenLastCalledWith({
        project_id: 'p-a', expected_generation: 3, expected_revision: 0, profile: envelope({ MDS_LOG_LEVEL: 'INFO' }),
      }, expect.any(AbortSignal), 'node');
      fireEvent.change(level, { target: { value: '' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      expect(mockSaveProjectSettingsPreset).toHaveBeenLastCalledWith({
        project_id: 'p-a', expected_generation: 3, expected_revision: 1, profile: envelope({}),
      }, expect.any(AbortSignal), 'node');
      expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
      expect(mockGetFleetNodeEnvResponse).not.toHaveBeenCalled();
    });

    test('imports only supported canonical values and exports the saved native node envelope', async () => {
      await openPreset();
      await screen.findByRole('combobox', { name: 'Log level' });
      importPreset({ ...envelope({ MDS_LOG_LEVEL: 'debug', MDS_HW_ID: '99', PRIVATE_TOKEN: { secret: 'private-test-material' } }), hw_id: '99' });
      const dialog = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(dialog.getByText('DEBUG')).toBeVisible();
      expect(dialog.getByText('2 unsupported settings skipped.')).toBeVisible();
      expect(dialog.queryByText(/private-test-material|PRIVATE_TOKEN|MDS_HW_ID/)).not.toBeInTheDocument();
      fireEvent.click(dialog.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      const profile = envelope({ MDS_LOG_LEVEL: 'DEBUG' });
      expect(mockSaveProjectSettingsPreset.mock.calls[0][0].profile).toEqual(profile);
      fireEvent.click(screen.getByRole('button', { name: 'Export saved project preset' }));
      const raw = await new Promise(resolve => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.readAsText(URL.createObjectURL.mock.calls[0][0]);
      });
      expect(JSON.parse(raw)).toEqual(profile);
    });

    test('reviews, transfers and clears the local ground station preset with restart guidance from the running value', async () => {
      const key = 'MDS_GCS_GIT_STATUS_POLL_INTERVAL_SEC';
      const title = 'Git status poll interval (s)';
      const gcsProfile = entries => ({ version: 2, kind: 'mds-env-profile', scope: 'gcs', entries });
      let ground = {
        ...baseline, profile: gcsProfile({}), running_entries: { [key]: '10' },
        settings: [{ name: key, title, domain: 'git', value_type: 'integer',
          default: '10', exclusive_minimum: 0, maximum: 86400, allowed_values: [] }],
      };
      mockGetProjectSettingsPreset.mockImplementation(async (_signal, scope) => ({
        data: scope === 'gcs' ? ground : baseline,
      }));
      mockSaveProjectSettingsPreset.mockImplementation(async ({ profile, expected_revision }) => {
        ground = { ...ground, revision: expected_revision + 1, profile };
        return { data: ground };
      });

      await openPreset();
      await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.click(screen.getByRole('button', { name: 'Ground station preferences' }));
      const interval = await screen.findByRole('spinbutton', { name: title });
      expect(interval).toBeDisabled();
      expect(interval).toHaveAccessibleDescription('Greater than 0 · At most 86400');
      expect(interval).toHaveAttribute('max', '86400');
      expect(screen.getByText('Running value 10')).toBeVisible();
      expect(screen.queryByText('Restart GCS')).not.toBeInTheDocument();
      expect(screen.queryByRole('combobox', { name: 'Log level' })).not.toBeInTheDocument();

      importPreset(gcsProfile({ [key]: '86401' }));
      expect(await screen.findByText('Profile import rejected')).toBeVisible();
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();

      importPreset(gcsProfile({ [key]: '086400', MDS_LOG_LEVEL: 'DEBUG' }));
      const review = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(review.getByText('Ground station preferences')).toBeVisible();
      expect(review.getByText('86400')).toBeVisible();
      expect(review.getByText('Requires a ground station restart')).toBeVisible();
      expect(review.getByText('1 unsupported setting skipped.')).toBeVisible();
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
      fireEvent.click(review.getByRole('button', { name: 'Save preset' }));

      expect(await screen.findByText('Restart GCS')).toBeVisible();
      expect(mockSaveProjectSettingsPreset).toHaveBeenLastCalledWith({
        project_id: 'p-a', expected_generation: 3, expected_revision: 0, profile: gcsProfile({ [key]: '86400' }),
      }, expect.any(AbortSignal), 'gcs');
      fireEvent.click(screen.getByRole('button', { name: 'Export saved project preset' }));
      const raw = await new Promise(resolve => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.readAsText(URL.createObjectURL.mock.calls[0][0]);
      });
      expect(JSON.parse(raw)).toEqual(gcsProfile({ [key]: '86400' }));

      fireEvent.click(screen.getByRole('button', { name: 'Aircraft preferences' }));
      await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.click(screen.getByRole('button', { name: 'Ground station preferences' }));
      expect(await screen.findByText('Restart GCS')).toBeVisible();
      ground = { ...ground, running_entries: { [key]: '86400' } };
      fireEvent.click(screen.getByRole('button', { name: 'Refresh project preset' }));
      expect(await screen.findByText('Running value 86400')).toBeVisible();
      expect(screen.queryByText('Restart GCS')).not.toBeInTheDocument();

      fireEvent.click(screen.getByRole('checkbox', { name: `Inherit ${title}` }));
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      expect(await screen.findByText('Restart GCS')).toBeVisible();
      expect(mockSaveProjectSettingsPreset).toHaveBeenLastCalledWith({
        project_id: 'p-a', expected_generation: 3, expected_revision: 1, profile: gcsProfile({}),
      }, expect.any(AbortSignal), 'gcs');
      expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();

      ground = { ...ground, running_entries: {} };
      fireEvent.click(screen.getByRole('button', { name: 'Refresh project preset' }));
      expect(await screen.findByText('Running value unavailable')).toBeVisible();
      expect(screen.queryByText('Restart GCS')).not.toBeInTheDocument();
    });

    test('reviews an older GCS export as portable preferences without copying installation keys', async () => {
      const key = 'MDS_GCS_FLEET_RPC_CONCURRENCY';
      const profile = { version: 2, kind: 'mds-env-profile', scope: 'gcs', entries: {} };
      const ground = { ...baseline, profile, running_entries: { [key]: '48' },
        settings: [{ name: key, title: 'Routine fleet RPC concurrency', value_type: 'integer',
          domain: 'gcs_transport', minimum: 1, default: '48', allowed_values: [] }] };
      mockGetProjectSettingsPreset.mockImplementation(async (_signal, scope) => ({
        data: scope === 'gcs' ? ground : baseline,
      }));
      mockSaveProjectSettingsPreset.mockImplementation(async ({ profile: saved, expected_revision }) => ({
        data: { ...ground, revision: expected_revision + 1, profile: saved },
      }));
      await openPreset();
      await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.click(screen.getByRole('button', { name: 'Ground station preferences' }));
      await screen.findByRole('spinbutton', { name: 'Routine fleet RPC concurrency' });
      importPreset({ version: 1, kind: 'mds-env-profile', scope: 'gcs', entries: {
        [key]: 6, MDS_AUTH_ENABLED: false, MDS_AUTH_USERS_FILE: 'private-test-path',
      } });
      const review = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(review.getByText('2 unsupported settings skipped.')).toBeVisible();
      expect(review.queryByText(/private-test-path|MDS_AUTH_ENABLED|MDS_AUTH_USERS_FILE/)).not.toBeInTheDocument();
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
      fireEvent.click(review.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(mockSaveProjectSettingsPreset.mock.calls[0][0].profile).toEqual({ ...profile, entries: { [key]: '6' } });
      expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
    });

    test('GCS inherited values show the installation baseline and do not request a false restart', async () => {
      const key = 'MDS_GCS_FLEET_RPC_CONCURRENCY';
      const title = 'Routine fleet RPC concurrency';
      const gcsProfile = entries => ({ version: 2, kind: 'mds-env-profile', scope: 'gcs', entries });
      let ground = { ...baseline, profile: gcsProfile({}), running_entries: { [key]: '12' },
        settings: [{ name: key, title, domain: 'gcs_transport', group_label: 'Station links',
          value_type: 'integer', default: '48', inherited_value: '12', minimum: 1, allowed_values: [] }] };
      mockGetProjectSettingsPreset.mockImplementation(async (_signal, scope) => ({
        data: scope === 'gcs' ? ground : baseline,
      }));
      mockSaveProjectSettingsPreset.mockImplementation(async ({ profile, expected_revision }) => {
        ground = { ...ground, revision: expected_revision + 1, profile };
        return { data: ground };
      });
      await openPreset();
      await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.click(screen.getByRole('button', { name: 'Ground station preferences' }));
      const capacity = await screen.findByRole('spinbutton', { name: title });
      expect(capacity).toHaveValue(12);
      expect(screen.queryByText('Restart GCS')).not.toBeInTheDocument();
      expect(screen.getByText('Inherited (12)')).toBeVisible();
      fireEvent.click(screen.getByRole('checkbox', { name: `Inherit ${title}` }));
      expect(capacity).toHaveValue(12);
      fireEvent.change(capacity, { target: { value: '6' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      const review = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(review.getByText('Inherited (12)')).toBeVisible();
      expect(review.getByText('Requires a ground station restart')).toBeVisible();
      fireEvent.click(review.getByRole('button', { name: 'Save preset' }));
      expect(await screen.findByText('Restart GCS')).toBeVisible();
      fireEvent.click(screen.getByRole('checkbox', { name: `Inherit ${title}` }));
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      const restore = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(restore.queryByText('Requires a ground station restart')).not.toBeInTheDocument();
      fireEvent.click(restore.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(screen.queryByText('Restart GCS')).not.toBeInTheDocument();
      expect(capacity).toHaveValue(12);
      expect(mockSaveProjectSettingsPreset.mock.calls[1][0].profile.entries).toEqual({});
    });

    test('imports checked fields and preserves unchecked or omitted values across groups', async () => {
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: {
        ...baseline, revision: 1, profile: envelope({ MDS_LOG_LEVEL: 'WARNING' }),
      } });
      await openPreset();
      const docs = within(await screen.findByRole('radiogroup', { name: 'Online parameter descriptions' }));
      expect(docs.getByRole('radio', { name: 'Inherited (Enabled)' })).toBeChecked();
      importPreset(envelope({ MDS_LOG_LEVEL: 'debug', [docsKey]: false }));
      const dialog = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      const row = within(dialog.getByRole('region', { name: docsKey }));
      expect(row.getByText('Inherited (Enabled)')).toBeVisible();
      expect(row.getByText('Disabled')).toBeVisible();
      fireEvent.click(dialog.getByRole('checkbox', { name: 'Include MDS_LOG_LEVEL' }));
      fireEvent.click(dialog.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(mockSaveProjectSettingsPreset.mock.calls[0][0].profile.entries).toEqual({ MDS_LOG_LEVEL: 'WARNING', [docsKey]: 'false' });
      expect(docs.getByRole('radio', { name: 'Disabled' })).toBeChecked();

      importPreset(envelope({ MDS_LOG_LEVEL: 'INFO' }));
      const second = within(await screen.findByRole('dialog', { name: 'Review project preset' }));
      expect(second.queryByRole('region', { name: docsKey })).not.toBeInTheDocument();
      fireEvent.click(second.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(mockSaveProjectSettingsPreset.mock.calls[1][0].profile.entries).toEqual({ MDS_LOG_LEVEL: 'INFO', [docsKey]: 'false' });

      fireEvent.click(docs.getByRole('radio', { name: 'Inherited (Enabled)' }));
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(mockSaveProjectSettingsPreset.mock.calls[2][0].profile.entries).toEqual({ MDS_LOG_LEVEL: 'INFO' });
    });

    test('renders a new registry group and numeric setting, including explicit zero and numeric receipt formatting', async () => {
      const reading = { name: 'MDS_SAMPLE_OFFSET', title: 'Reading offset', domain: 'weather', group_label: 'Weather station',
        value_type: 'float', default: '1.0', minimum: 0, allowed_values: [] };
      const weather = { ...baseline, settings: [reading] };
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: weather });
      mockSaveProjectSettingsPreset.mockResolvedValueOnce({ data: {
        ...weather, revision: 1, profile: envelope({ MDS_SAMPLE_OFFSET: '0.0' }),
      } });
      await openPreset();
      const group = within(await screen.findByRole('region', { name: 'Weather station' }));
      const input = group.getByRole('spinbutton', { name: 'Reading offset' });
      expect(input).toBeDisabled();
      expect(input).toHaveAttribute('min', '0');
      expect(group.getByText('At least 0')).toBeVisible();
      fireEvent.click(group.getByRole('checkbox', { name: 'Inherit Reading offset' }));
      fireEvent.change(input, { target: { value: '-1' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      expect(screen.getByText('Check the proposed value')).toBeVisible();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      fireEvent.change(input, { target: { value: '0' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(mockSaveProjectSettingsPreset.mock.calls[0][0].profile.entries).toEqual({ MDS_SAMPLE_OFFSET: '0' });
      expect(input).toHaveValue(0);
    });

    test('preserves the saved preset when an import omits the supported setting', async () => {
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: { ...baseline, revision: 7, profile: envelope({ MDS_LOG_LEVEL: 'WARNING' }) } });
      await openPreset();
      const level = await screen.findByRole('combobox', { name: 'Log level' });
      importPreset(envelope({ UNSUPPORTED: 'never-echo' }));
      expect(await screen.findByText('No preset changes')).toBeVisible();
      expect(screen.getByText('1 unsupported setting skipped.')).toBeVisible();
      expect(screen.queryByText('never-echo')).not.toBeInTheDocument();
      expect(level).toHaveValue('WARNING');
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
    });

    test.each([
      ['{ "private-marker": invalid }', /valid JSON/i],
      [{ ...envelope({}), scope: 'gcs' }, /only NODE env profiles/i],
      [{ ...envelope({}), version: 2 }, /unsupported profile version/i],
      [envelope({ MDS_LOG_LEVEL: 'private-marker' }), /supported value for Log level/i],
    ])('rejects invalid imports without displaying supplied values', async (file, message) => {
      await openPreset();
      await screen.findByRole('combobox', { name: 'Log level' });
      importPreset(file);
      expect(await screen.findByText(message)).toBeVisible();
      expect(screen.queryByText(/private-marker/)).not.toBeInTheDocument();
      expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
    });

    test('preserves checked edits on the same workspace and requires a review against its new revision', async () => {
      await openPreset();
      const level = await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.change(level, { target: { value: 'INFO' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      mockSaveProjectSettingsPreset.mockRejectedValueOnce({ response: { status: 409 } });
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: {
        ...baseline, revision: 1, profile: envelope({ MDS_LOG_LEVEL: 'WARNING' }),
      } });
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      expect(await screen.findByText('Project or preset changed')).toBeVisible();
      expect(await screen.findByRole('combobox', { name: 'Log level' })).toHaveValue('INFO');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(mockSaveProjectSettingsPreset).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      const dialog = within(screen.getByRole('dialog', { name: 'Review project preset' }));
      expect(dialog.getByText('WARNING')).toBeVisible();
      expect(dialog.getAllByRole('definition')[1]).toHaveTextContent('INFO');
      fireEvent.click(dialog.getByRole('button', { name: 'Save preset' }));
      await screen.findByText('Project preset saved');
      expect(mockSaveProjectSettingsPreset.mock.calls[1][0]).toEqual({
        project_id: 'p-a', expected_generation: 3, expected_revision: 1, profile: envelope({ MDS_LOG_LEVEL: 'INFO' }),
      });
    });

    test.each(['new generation', 'invalidated choice', 'unconfirmed'])('clears unrecoverable checked edits after %s', async change => {
      await openPreset();
      const level = await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.change(level, { target: { value: 'DEBUG' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      mockSaveProjectSettingsPreset.mockRejectedValueOnce({ response: { status: change === 'unconfirmed' ? 503 : 409 } });
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: {
        ...baseline, revision: 2, workspace_generation: change === 'new generation' ? 4 : 3,
        profile: envelope({ MDS_LOG_LEVEL: 'WARNING' }),
        settings: change === 'invalidated choice' ? [{ ...baseline.settings[0], allowed_values: ['INFO', 'WARNING'] }] : baseline.settings,
      } });
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      await screen.findByText(change === 'unconfirmed' ? 'Preset save unconfirmed' : 'Project or preset changed');
      expect(await screen.findByRole('combobox', { name: 'Log level' })).toHaveValue('WARNING');
      expect(screen.queryByRole('button', { name: 'Review changes' })).not.toBeInTheDocument();
      expect(mockSaveProjectSettingsPreset).toHaveBeenCalledTimes(1);
    });

    test.each(['conflict', 'wrong receipt'])('reloads after %s and requires a fresh project review', async (failure) => {
      await openPreset();
      const level = await screen.findByRole('combobox', { name: 'Log level' });
      fireEvent.change(level, { target: { value: 'DEBUG' } });
      fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
      const current = { ...baseline, project_id: 'p-b', project_name: 'Project B', workspace_generation: 4 };
      if (failure === 'conflict') mockSaveProjectSettingsPreset.mockRejectedValueOnce({ response: { status: 409 } });
      else mockSaveProjectSettingsPreset.mockResolvedValueOnce({ data: { ...current, revision: 1, profile: envelope({ MDS_LOG_LEVEL: 'DEBUG' }) } });
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: current });
      fireEvent.click(screen.getByRole('button', { name: 'Save preset' }));
      expect(await screen.findByText('Project B')).toBeVisible();
      expect(screen.getByRole('combobox', { name: 'Log level' })).toHaveValue('');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      expect(mockSaveProjectSettingsPreset).toHaveBeenCalledTimes(1);
      expect(mockSaveProjectSettingsPreset.mock.calls[0][0].project_id).toBe('p-a');
    });

    test('drops old reads when leaving and reopening the project target', async () => {
      let finish;
      mockGetProjectSettingsPreset.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
      await openPreset();
      expect(screen.getByText('Loading project preset…')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Ground station' }));
      const current = { ...baseline, project_id: 'p-b', project_name: 'Project B', workspace_generation: 4 };
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: current });
      fireEvent.click(screen.getByRole('button', { name: 'Project preset' }));
      await screen.findByText('Project B');
      await act(async () => finish({ data: baseline }));
      expect(screen.queryByText('Project A')).not.toBeInTheDocument();
      expect(screen.getByText('Project B')).toBeVisible();
    });

    test('offers project selection without aircraft or an active project', async () => {
      mockGetProjectSettingsPreset.mockResolvedValueOnce({ data: { ...baseline, project_id: null, project_name: null } });
      await openPreset();
      expect(await screen.findByRole('link', { name: 'Mission Config' })).toHaveAttribute('href', '/mission-config');
      expect(screen.getByRole('button', { name: 'Import project preset' })).toBeDisabled();
      expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    });
  });

  test('renders registry-backed GCS environment posture', async () => {
    renderPage();

    expect(await screen.findByRole('heading', { level: 1, name: 'Settings' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ground station' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText('/etc/mds/gcs.env')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Settings information' }));
    const information = await screen.findByRole('dialog', { name: 'Settings information' });
    expect(within(information).getByText('/etc/mds/gcs.env')).toBeInTheDocument();
    expect(within(information).getByRole('link', { name: 'Find MDS parameters' })).toHaveAttribute('href');
    expect(within(information).getByRole('link', { name: 'PX4 firmware parameters' })).toHaveAttribute('href', '/px4-parameters');
    expect(within(information).getByRole('link', { name: 'Variable reference' })).toHaveAttribute('href');
    fireEvent.keyDown(information, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(await screen.findByText('Runtime mode')).toBeInTheDocument();
    expect(screen.getByText('Simurgh non-action circuit breaker')).toBeInTheDocument();
    expect(screen.getByText('Dashboard auth')).toBeInTheDocument();
    expect(screen.queryByText('Auth users file')).not.toBeInTheDocument();
    expect(screen.getByText(/unregistered keys/i)).toBeInTheDocument();
  });

  test('finds advanced titles and verified Params names only in the selected target with Advanced off', async () => {
    const port = { ...timeoutEntry, name: 'MDS_GCS_API_PORT', params_attribute: 'gcs_api_port', title: 'GCS API port', ui_visibility: 'operator' };
    const jobs = { ...nodeLog, name: 'MDS_ULOG_DOWNLOAD_MAX_JOBS', params_attribute: 'ULOG_DOWNLOAD_MAX_JOBS', title: 'Raw ULog staged-job limit', ui_visibility: 'advanced' };
    mockGetGcsEnvResponse.mockResolvedValueOnce({ data: { ...envPayload, values: [...envPayload.values, port] } });
    mockGetFleetNodeEnvResponse.mockResolvedValueOnce({ data: { ...nodeEnvPayload, values: [
      ...nodeEnvPayload.values, nodeLog, jobs,
      { ...jobs, name: 'MDS_OLD_JOBS', title: 'Retired ULog jobs', params_attribute: 'OLD_JOBS', deprecated: true },
      { ...jobs, name: 'MDS_HIDDEN_JOBS', title: 'Internal ULog jobs', params_attribute: 'HIDDEN_JOBS', ui_visibility: 'hidden' },
      { ...jobs, name: 'MDS_PRIVATE_JOBS', title: 'Private ULog credential', params_attribute: 'PRIVATE_JOBS', secret: true },
      { ...jobs, name: 'MDS_DIAGNOSTIC_JOBS', title: 'Diagnostic ULog samples', ui_visibility: 'diagnostic' },
    ] } });
    renderPage();
    await screen.findByText('Runtime mode');
    const search = (value) => fireEvent.change(screen.getByRole('textbox', { name: 'Search' }), { target: { value } });
    search('Params.GCS_API_PORT');
    expect(screen.getByRole('button', { name: 'Edit MDS_GCS_API_PORT' })).toBeVisible();
    search('Params.ULOG_DOWNLOAD_MAX_JOBS');
    expect(screen.queryByText(jobs.title)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Fleet nodes' }));
    expect(await screen.findByRole('button', { name: 'Edit MDS_ULOG_DOWNLOAD_MAX_JOBS' })).toBeVisible();
    search('');
    expect(screen.queryByText(jobs.title)).not.toBeInTheDocument();
    for (const key of ['ULOG_DOWNLOAD_MAX_JOBS', 'MDS_ULOG_DOWNLOAD_MAX_JOBS', 'params.ulog_download_max_jobs', 'staged-job', 'ULog']) {
      search(key);
      expect(screen.getByRole('button', { name: 'Edit MDS_ULOG_DOWNLOAD_MAX_JOBS' })).toBeVisible();
    }
    expect(screen.queryByText('Retired ULog jobs')).not.toBeInTheDocument();
    expect(screen.queryByText('Internal ULog jobs')).not.toBeInTheDocument();
    expect(screen.queryByText('Private ULog credential')).not.toBeInTheDocument();
    expect(screen.queryByText('Diagnostic ULog samples')).not.toBeInTheDocument();
    for (const query of ['ULOG_DOWNLOAD_MAX', 'Params.ulog_download_max', 'Params.LOG_LEVEL', 'Params.gcs_api_port', 'Params.OLD_JOBS', 'MDS_HIDDEN_JOBS', 'Params.PRIVATE_JOBS', 'DIAGNOSTIC_JOBS']) {
      search(query);
      expect(screen.getByText('No matching settings')).toBeVisible();
    }
    expect(screen.getByRole('button', { name: 'Advanced' })).toHaveAttribute('aria-pressed', 'false');
    expect(mockGetFleetNodeEnvResponse.mock.calls).toEqual([['1', { params: { include_hidden: false } }]]);
    expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
  });

  test('keeps target, group, saved value, and row action accessible when filtering', async () => {
    renderPage();
    await screen.findByText('Runtime mode');
    const advanced = screen.getByRole('button', { name: 'Advanced' });
    fireEvent.click(advanced);
    expect(advanced).toHaveAttribute('aria-pressed', 'true');
    fireEvent.change(screen.getByRole('textbox', { name: 'Search' }), { target: { value: 'proxy timeout' } });
    const group = screen.getByRole('region', { name: 'Logging environment variables' });
    const row = within(group).getByRole('button', { name: 'Edit MDS_ULOG_PROXY_TIMEOUT_SEC' });
    expect(row).toHaveAccessibleDescription('Absent from file');
    expect(within(group).getByText('Saved value')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Edit MDS_MODE' })).not.toBeInTheDocument();
    fireEvent.click(row);
    expect(screen.getByRole('dialog', { name: 'Edit MDS_ULOG_PROXY_TIMEOUT_SEC' })).toBeInTheDocument();
  });

  test('reviews an explicit default separately from an absent setting and its running value', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /advanced/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Edit MDS_ULOG_PROXY_TIMEOUT_SEC' }));
    const editor = screen.getByRole('dialog');
    expect(within(editor).getByRole('spinbutton', { name: 'Value' })).toHaveValue(30);
    expect(within(editor).getByRole('spinbutton', { name: 'Value' })).toHaveAccessibleDescription('Greater than 0');
    expect(within(editor).getByText('40.0 (process)')).toBeInTheDocument();
    expect(within(editor).getByText('Saved')).toBeVisible();
    expect(within(editor).getByText('Running')).toBeVisible();
    expect(within(editor).getByText(timeoutEntry.name)).not.toBeVisible();
    fireEvent.click(within(editor).getByText('Details'));
    expect(within(editor).getByText(timeoutEntry.name)).toBeVisible();
    expect(within(editor).getByRole('link', { name: 'Guide' })).toBeVisible();
    fireEvent.click(within(editor).getByRole('button', { name: 'Review changes' }));

    const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
    const terms = within(review).getAllByRole('term');
    const definitions = within(review).getAllByRole('definition');
    [
      ['Saved', 'Absent from file'], ['Proposed', '30.0'], ['Default', '30'], ['Running', '40.0 (process)'],
    ].forEach(([term, definition], index) => {
      expect(terms[index]).toHaveTextContent(term);
      expect(definitions[index]).toHaveTextContent(definition);
    });
    expect(within(review).getByText(envPayload.config_path)).not.toBeVisible();
    fireEvent.click(within(review).getByText('Details'));
    expect(within(review).getByText(envPayload.config_path)).toBeVisible();
    expect(mockUpdateGcsEnvResponse.mock.calls).toEqual([[{
      updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: '30' }, dry_run: true, expected_revision: envPayload.revision,
    }]]);
    fireEvent.click(within(review).getByRole('button', { name: 'Save selected changes' }));
    expect(await screen.findByText(/apply pending/i)).toBeInTheDocument();
    expect(mockUpdateGcsEnvResponse).toHaveBeenLastCalledWith({
      updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: '30.0' }, expected_revision: envPayload.revision,
    });
    expect(mockApplyGcsEnvResponse).not.toHaveBeenCalled();
  });

  test('identifies which environment metadata endpoint failed', async () => {
    mockGetEnvRegistryResponse.mockResolvedValueOnce({ data: registryPayload });
    mockGetGcsEnvResponse.mockRejectedValueOnce(new Error('server exploded'));

    renderPage();

    expect(await screen.findByText('Environment registry unavailable')).toBeInTheDocument();
    expect(screen.getByText(/GCS env: server exploded/i)).toBeInTheDocument();
  });

  test('schedules the GCS env apply restart', async () => {
    renderPage();

    await screen.findByText('Runtime mode');
    fireEvent.click(await screen.findByRole('button', { name: /apply gcs environment restart/i }));

    await waitFor(() => {
      expect(mockApplyGcsEnvResponse).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByText(/gcs restart scheduled/i)).toBeInTheDocument();
  });

  test('exports a registry-safe GCS env profile', async () => {
    renderPage();

    await screen.findByText('Runtime mode');
    const exportButtons = await screen.findAllByRole('button', { name: /export gcs env profile/i });
    fireEvent.click(exportButtons[0]);

    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/gcs env profile exported/i)).toBeInTheDocument();
  });

  test('imports only checked, changed profile entries and preserves omitted settings', async () => {
    renderPage();
    await importProfile({ MDS_ULOG_PROXY_TIMEOUT_SEC: 45, MDS_MODE: 'real', MDS_AUTH_ENABLED: 'false' });
    const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
    const boxes = within(review).getAllByRole('checkbox');
    expect(boxes).toHaveLength(2);
    expect(within(review).queryByText('MDS_AUTH_ENABLED')).not.toBeInTheDocument();
    const mode = within(review).getByRole('region', { name: 'MDS_MODE' });
    expect(within(mode).getAllByRole('definition')[0]).toHaveTextContent('sitl');
    expect(within(mode).queryByText('Running')).not.toBeInTheDocument();

    boxes.forEach((box) => fireEvent.click(box));
    const confirm = within(review).getByRole('button', { name: 'Save selected changes' });
    expect(confirm).toBeDisabled();
    fireEvent.click(within(review).getByRole('checkbox', { name: 'Include MDS_ULOG_PROXY_TIMEOUT_SEC' }));
    fireEvent.click(confirm);
    await screen.findByText(/apply pending/i);
    expect(mockUpdateGcsEnvResponse.mock.calls).toEqual([
      [{ updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: 45, MDS_MODE: 'real' },
        dry_run: true, expected_revision: envPayload.revision }],
      [{ updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: '45.0' }, expected_revision: envPayload.revision }],
    ]);
  });

  test('checks the station revision even when a profile only repeats an installed blank boolean', async () => {
    mockGetGcsEnvResponse.mockResolvedValue({ data: {
      ...envPayload, values: envPayload.values.map(entry =>
        entry.name === 'MDS_AUTH_ENABLED' ? { ...entry, value: '' } : entry),
    } });
    renderPage();
    await importProfile({ MDS_AUTH_ENABLED: '' });
    await screen.findByText('No changes to save');
    expect(mockUpdateGcsEnvResponse.mock.calls).toEqual([
      [{ updates: {}, dry_run: true, expected_revision: envPayload.revision }],
    ]);
  });

  describe('station credential paths in profile review', () => {
    const pathKeys = ['MDS_AUTH_USERS_FILE', 'MDS_API_TOKENS_FILE', 'MDS_AUTH_SESSION_SECRET_FILE', 'MDS_AUTH_CSRF_SECRET_FILE'];
    const paths = Object.fromEntries(pathKeys.map((name) => [name, `/source/${name}.json`]));
    const credentialRows = pathKeys.map(name => ({
      ...envPayload.values.find(entry => entry.name === 'MDS_AUTH_USERS_FILE'),
      name, title: name, value: `/destination/${name}.json`,
    }));

    beforeEach(() => {
      mockGetGcsEnvResponse.mockResolvedValue({ data: {
        ...envPayload, values: [...envPayload.values.filter(entry => !pathKeys.includes(entry.name)), ...credentialRows],
      } });
    });

    test('keeps all four local paths and saves only the ordinary preference by default', async () => {
      renderPage();
      await importProfile({ ...paths, MDS_ULOG_PROXY_TIMEOUT_SEC: 45 });
      const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
      const group = within(review).getByText('Credential paths · Keep all 4');
      expect(group.parentElement).not.toHaveAttribute('open');
      fireEvent.click(group);
      for (const name of pathKeys) {
        expect(within(review).getByRole('checkbox', { name: `Include ${name}` })).not.toBeChecked();
      }
      expect(within(review).getByRole('checkbox', { name: 'Include MDS_ULOG_PROXY_TIMEOUT_SEC' })).toBeChecked();
      fireEvent.click(within(review).getByRole('button', { name: 'Save selected changes' }));
      await screen.findByText(/apply pending/i);
      expect(mockUpdateGcsEnvResponse).toHaveBeenLastCalledWith({
        updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: '45.0' }, expected_revision: envPayload.revision,
      });
    });

    test('requires an explicit selection for a paths-only profile and retains single-setting editing', async () => {
      const name = pathKeys[0];
      renderPage();
      await importProfile(paths);
      const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
      const confirm = within(review).getByRole('button', { name: 'Save selected changes' });
      expect(confirm).toBeDisabled();
      fireEvent.click(within(review).getByText('Credential paths · Keep all 4'));
      fireEvent.click(within(review).getByRole('checkbox', { name: `Include ${name}` }));
      expect(confirm).toBeEnabled();
      expect(within(review).getByText('Credential paths · 1 of 4 selected')).toBeInTheDocument();
      fireEvent.click(confirm);
      await screen.findByText(/apply pending/i);
      expect(mockUpdateGcsEnvResponse).toHaveBeenLastCalledWith({
        updates: { [name]: paths[name] }, expected_revision: envPayload.revision,
      });
      fireEvent.click(screen.getByRole('button', { name: 'Advanced' }));
      fireEvent.click(await screen.findByRole('button', { name: `Edit ${name}` }));
      const editor = await screen.findByRole('dialog', { name: `Edit ${name}` });
      fireEvent.change(within(editor).getByLabelText('Value'), { target: { value: '/destination/new-users.json' } });
      fireEvent.click(within(editor).getByRole('button', { name: 'Review changes' }));
      const manual = await screen.findByRole('dialog', { name: 'Review ground station settings' });
      expect(within(manual).getByRole('checkbox', { name: `Include ${name}` })).toBeChecked();
      expect(within(manual).queryByText(/Credential paths ·/)).not.toBeInTheDocument();
    });
  });

  test('old mixed station profiles preserve the separate project preference owner', async () => {
    const key = 'MDS_GCS_FLEET_RPC_CONCURRENCY';
    mockGetEnvRegistryResponse.mockResolvedValue({ data: { ...registryPayload, entries: [
      { name: key, scope: 'gcs', project_portable: true },
    ] } });
    renderPage();
    await importProfile({ MDS_AUTH_ENABLED: true, [key]: 6 });
    const review = within(await screen.findByRole('dialog', { name: 'Review ground station settings' }));
    expect(review.getByText('1 preference belongs to Project preset.')).toBeVisible();
    expect(review.getByText('Import the same file there under Ground station preferences.')).toBeVisible();
    expect(mockUpdateGcsEnvResponse).toHaveBeenLastCalledWith({
      updates: { MDS_AUTH_ENABLED: true }, expected_revision: envPayload.revision, dry_run: true,
    });
    fireEvent.click(review.getByRole('button', { name: 'Save selected changes' }));
    await waitFor(() => expect(mockUpdateGcsEnvResponse).toHaveBeenLastCalledWith({
      updates: { MDS_AUTH_ENABLED: 'true' }, expected_revision: envPayload.revision,
    }));
    expect(mockSaveProjectSettingsPreset).not.toHaveBeenCalled();
  });

  test('reviews an older GCS profile without sending its retired publication option', async () => {
    mockGetEnvRegistryResponse.mockResolvedValue({ data: { ...registryPayload, entries: [{
      name: 'MDS_GIT_AUTO_PUSH', scope: 'gcs', deprecated: true, replacement: null, secret: false,
    }] } });
    renderPage();
    await importProfile({ MDS_GIT_AUTO_PUSH: 'true', MDS_ULOG_PROXY_TIMEOUT_SEC: 45 });
    const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
    expect(within(review).getByText(/1 retired setting skipped/i)).toBeInTheDocument();
    fireEvent.click(within(review).getByRole('button', { name: 'Save selected changes' }));
    await screen.findByText(/apply pending/i);
    expect(mockUpdateGcsEnvResponse.mock.calls).toEqual([
      [{ updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: 45 }, dry_run: true, expected_revision: envPayload.revision }],
      [{ updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: '45.0' }, expected_revision: envPayload.revision }],
    ]);

    await importProfile({ MDS_GIT_AUTO_PUSH: 'false' });
    await screen.findByText('No current settings in this profile');
    expect(mockUpdateGcsEnvResponse).toHaveBeenCalledTimes(2);
  });

  test.each([
    [registryPayload.registry_hash, { replacement: 'MDS_GCS_API_PORT' }],
    [registryPayload.registry_hash, { secret: true }],
    ['older-registry', {}],
  ])('does not drop an unverified, sensitive or replaced profile entry', async (hash, overrides) => {
    mockGetEnvRegistryResponse.mockResolvedValueOnce({ data: {
      ...registryPayload, registry_hash: hash, entries: [{
        name: 'OLD_KEY', scope: 'gcs', deprecated: true, replacement: null, secret: false, ...overrides,
      }],
    } });
    renderPage();
    await importProfile({ OLD_KEY: 'example', MDS_ULOG_PROXY_TIMEOUT_SEC: 45 });
    await screen.findByText(/OLD_KEY cannot be edited/);
    expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
  });

  test('invalidates a stale confirmation and requires a fresh revision and review', async () => {
    renderPage();
    await importProfile({ MDS_MODE: 'real' });
    const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
    mockUpdateGcsEnvResponse.mockRejectedValueOnce({ response: { status: 409 } });
    mockGetGcsEnvResponse.mockResolvedValueOnce({ data: { ...envPayload, revision: 'new-revision' } });
    fireEvent.click(within(review).getByRole('button', { name: 'Save selected changes' }));
    await screen.findByText('Ground station settings changed');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mockGetGcsEnvResponse).toHaveBeenCalledTimes(2);
    expect(mockUpdateGcsEnvResponse).toHaveBeenCalledTimes(2);
    mockUpdateGcsEnvResponse.mockResolvedValueOnce({ data: { dry_run: true, revision: 'new-revision', changes: [] } });
    await importProfile({ MDS_MODE: 'real' });
    await screen.findByText('No changes to save');
    expect(mockUpdateGcsEnvResponse).toHaveBeenLastCalledWith({
      updates: { MDS_MODE: 'real' }, dry_run: true, expected_revision: 'new-revision',
    });
  });

  test('cancelling the review leaves only the dry run', async () => {
    renderPage();
    await importProfile({ MDS_MODE: 'real' });
    const review = await screen.findByRole('dialog', { name: 'Review ground station settings' });
    fireEvent.click(within(review).getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mockUpdateGcsEnvResponse).toHaveBeenCalledTimes(1);
    expect(mockUpdateGcsEnvResponse).toHaveBeenCalledWith(expect.objectContaining({ dry_run: true }));
  });

  test('requires a revision-bound preview before any save', async () => {
    mockUpdateGcsEnvResponse.mockResolvedValueOnce({ data: { success: true, updated_keys: ['MDS_MODE'] } });
    renderPage();
    await importProfile({ MDS_MODE: 'real' });
    await screen.findByText(/returned an incomplete review/i);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mockUpdateGcsEnvResponse).toHaveBeenCalledTimes(1);
  });

  test.each([
    [{ version: 2 }, { MDS_MODE: 'real' }, /unsupported profile version/i],
    [{ scope: 'node' }, { MDS_MODE: 'real' }, /only GCS env profiles/i],
    [{}, { UNREGISTERED: 'value' }, /cannot be edited/i],
    [{}, { MDS_MODE: ['real'] }, /text, numeric, or boolean/i],
    [{}, { MDS_MODE: { value: 'real' } }, /text, numeric, or boolean/i],
  ])('rejects invalid profile data before making a request', async (overrides, entries, message) => {
    renderPage();
    await importProfile(entries, overrides);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
  });

  test('does not send a file-supplied secret to the settings API', async () => {
    mockGetGcsEnvResponse.mockResolvedValueOnce({ data: {
      ...envPayload,
      values: [...envPayload.values, { ...timeoutEntry, name: 'MDS_FAKE_SECRET', secret: true }],
    } });
    renderPage();
    await importProfile({ MDS_FAKE_SECRET: 'private-test-value' });
    await screen.findByText(/cannot be edited/i);
    expect(screen.queryByText('private-test-value')).not.toBeInTheDocument();
    expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
  });

  test('uses the configured operator name across picker, review and receipt, anchored to hardware', async () => {
    mockGetUnifiedGitStatusResponse.mockResolvedValueOnce({ data: { git_status: {
      11: { ...fleetPayload.git_status[1], hw_id: '11', pos_id: 1 },
      12: { ...fleetPayload.git_status[1], hw_id: '12', pos_id: 2 },
      13: { ...fleetPayload.git_status[1], hw_id: '13', pos_id: 3 },
      14: { ...fleetPayload.git_status[1], hw_id: '14', pos_id: 4 },
      15: { pos_id: 15 },
    } } });
    mockConfigObservation.mockReturnValue({ response: { data: [
      { hw_id: 1, pos_id: 11, callsign: 'Different aircraft' },
      { hw_id: 12, pos_id: 2, callsign: 'Scout' },
      { hw_id: 13, pos_id: 3, display_name: 'SCOUT' },
      { hw_id: 14, pos_id: 4, callsign: 'Kestrel' },
    ] } });
    await openNodes();
    const picker = screen.getByRole('combobox', { name: 'Aircraft' });
    expect(within(picker).getByRole('option', { name: 'Aircraft 11' })).toHaveValue('11');
    expect(within(picker).getByRole('option', { name: 'Scout · H12' })).toHaveValue('12');
    expect(within(picker).getByRole('option', { name: 'SCOUT · H13' })).toHaveValue('13');
    expect(within(picker).getByRole('option', { name: 'Kestrel' })).toHaveValue('14');
    expect(within(picker).queryByRole('option', { name: /Different aircraft|Drone 1|Aircraft 15/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Settings information' }));
    const information = screen.getByRole('dialog', { name: 'Settings information' });
    expect(within(information).getByText('Hardware ID')).toBeVisible();
    expect(within(information).getByText('Show slot')).toBeVisible();
    expect(within(information).getByText('11')).toBeVisible();
    expect(within(information).getByText('1')).toBeVisible();
    fireEvent.click(within(information).getByRole('button', { name: 'Close' }));
    pickNode('12');
    await screen.findByText('Log level');
    importNodeProfile({ MDS_LOG_LEVEL: 'DEBUG' });
    const dialog = await screen.findByRole('dialog', { name: 'Review settings for Scout · H12' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save selected changes' }));
    expect(await screen.findByText('Settings saved for Scout · H12. Apply pending.')).toBeVisible();
    expect(mockPatchFleetNodeEnvResponse).toHaveBeenLastCalledWith('12', {
      expected_hw_id: '12', expected_revision: 'node-12-v1', updates: { MDS_LOG_LEVEL: 'DEBUG' },
    });
  });

  test('reviews direct node changes before saving to the original hardware ID and revision', async () => {
    await openNodes();
    fireEvent.click(screen.getByRole('button', { name: 'Edit MDS_CONNECTIVITY_BACKEND' }));
    fireEvent.change(screen.getByRole('combobox', { name: 'Value' }), { target: { value: 'none' } });
    fireEvent.click(screen.getByRole('button', { name: 'Review changes' }));
    const dialog = await screen.findByRole('dialog', { name: 'Review settings for Aircraft 1' });
    const guarded = { expected_hw_id: '1', expected_revision: 'node-1-v1', updates: { MDS_CONNECTIVITY_BACKEND: 'none' } };
    expect(mockPatchFleetNodeEnvResponse.mock.calls).toEqual([['1', { ...guarded, dry_run: true }]]);
    expect(within(dialog).getByText('smart-wifi-manager')).toBeVisible();
    expect(within(dialog).getByText('Requires a node service restart')).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save selected changes' }));
    expect(await screen.findByText(/apply pending/i)).toBeInTheDocument();
    expect(mockPatchFleetNodeEnvResponse).toHaveBeenLastCalledWith('1', guarded);
    expect(mockUpdateGcsEnvResponse).not.toHaveBeenCalled();
  });

  test('imports checked rows into the selected aircraft regardless of export provenance', async () => {
    reportedNodes();
    await openNodes();
    pickNode('2');
    await screen.findByRole('button', { name: 'Edit MDS_LOG_LEVEL' });
    const updates = { MDS_LOG_LEVEL: 'DEBUG', MDS_CONNECTIVITY_BACKEND: 'none' };
    importNodeProfile(updates);
    const dialog = await screen.findByRole('dialog', { name: 'Review settings for Aircraft 2' });
    fireEvent.click(within(dialog).getByRole('checkbox', { name: 'Include MDS_CONNECTIVITY_BACKEND' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save selected changes' }));
    expect(await screen.findByText(/apply pending/i)).toBeInTheDocument();
    expect(mockPatchFleetNodeEnvResponse.mock.calls).toEqual([
      ['2', { updates, dry_run: true, expected_revision: 'node-2-v1', expected_hw_id: '2' }],
      ['2', { updates: { MDS_LOG_LEVEL: 'DEBUG' }, expected_revision: 'node-2-v1', expected_hw_id: '2' }],
    ]);
  });

  test.each([
    ['MDS_LOG_LEVEL', nodeLog, 'DEBUG', 'INFO', 'DEBUG', 'INFO'],
    ['MDS_PX4_PARAMETER_ONLINE_DOCS_METADATA_ENABLED', {
      ...nodeLog, title: 'Online parameter descriptions', domain: 'px4',
      value_type: 'boolean', default: 'true', allowed_values: ['true', 'false'],
    }, 'true', false, 'Enabled', 'Disabled'],
  ])('shows saved and running readbacks for %s without treating older replies as running evidence',
    async (name, base, saved, running, savedLabel, runningLabel) => {
      const entry = { ...base, name, value: saved };
      const snapshot = values => ({ data: { ...nodeEnvPayload, values: [...nodeEnvPayload.values, ...values] } });
      mockGetFleetNodeEnvResponse.mockResolvedValueOnce(snapshot([
        { ...entry, effective_value: running, effective_source: 'running_companion' },
      ])).mockResolvedValueOnce(snapshot([entry]));
      await openNodes();
      fireEvent.click(screen.getByRole('button', { name: 'Edit ' + name }));
      let dialog = within(screen.getByRole('dialog'));
      expect(dialog.getAllByRole('term').slice(0, 2).map(item => item.textContent)).toEqual(['Saved', 'Running']);
      expect(dialog.getAllByRole('definition').slice(0, 2).map(item => item.textContent)).toEqual([savedLabel, runningLabel]);
      const radioCount = entry.value_type === 'boolean' ? 1 : 0;
      expect(dialog.queryAllByRole('radio', { name: 'Enabled', checked: true })).toHaveLength(radioCount);
      expect(dialog.queryAllByRole('radio', { name: 'Disabled', checked: false })).toHaveLength(radioCount);
      fireEvent.click(dialog.getByRole('button', { name: 'Close environment editor' }));
      fireEvent.click(screen.getByRole('button', { name: 'Refresh environments' }));
      fireEvent.click(await screen.findByRole('button', { name: 'Edit ' + name }));
      dialog = within(screen.getByRole('dialog'));
      expect(dialog.getAllByRole('definition')[0]).toHaveTextContent(savedLabel);
      expect(dialog.queryByText('Running')).not.toBeInTheDocument();
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
    });

  test('keeps older nodes viewable and disables imports and edits until revision is verified', async () => {
    mockGetFleetNodeEnvResponse.mockResolvedValueOnce({ data: { ...nodeEnvPayload, revision: null } });
    await openNodes();
    expect(screen.getByRole('button', { name: 'Import selected drone env profile' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'View MDS_CONNECTIVITY_BACKEND' }));
    expect(screen.queryByRole('button', { name: 'Review changes' })).not.toBeInTheDocument();
    expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
  });

  test('rejects mismatched node responses before review', async () => {
    mockGetFleetNodeEnvResponse.mockResolvedValueOnce({ data: { ...nodeEnvPayload, hw_id: '2' } });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /fleet nodes/i }));
    expect(await screen.findByText('The reply belongs to a different aircraft.')).toBeVisible();
    expect(screen.queryByText('Connectivity backend')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Import selected drone env profile' })).toBeDisabled();
  });

  test('discards a late GET for a previously selected aircraft', async () => {
    let finish;
    reportedNodes();
    mockGetFleetNodeEnvResponse.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /fleet nodes/i }));
    await screen.findByText('Loading settings for Aircraft 1');
    pickNode('2');
    await screen.findByText('Log level');
    await act(async () => finish({ data: { ...nodeEnvPayload,
      values: [{ ...nodeEnvPayload.values[0], title: 'Stale aircraft value' }],
    } }));
    expect(screen.queryByText('Stale aircraft value')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Import selected drone env profile' })).toBeEnabled();
  });

  test('ignores a file read started before the aircraft changes, including when reselected', async () => {
    reportedNodes();
    await openNodes();
    let reader;
    const spy = jest.spyOn(FileReader.prototype, 'readAsText').mockImplementation(function read() { reader = this; });
    try {
      importNodeProfile({ MDS_LOG_LEVEL: 'DEBUG' });
      pickNode('2');
      await screen.findByText('Log level');
      pickNode('1');
      await screen.findByText('Log level');
      await act(async () => reader.onload());
      expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    } finally {
      spy.mockRestore();
    }
  });

  test('ignores a stale dry run when a different aircraft was selected', async () => {
    let finish;
    reportedNodes();
    mockPatchFleetNodeEnvResponse.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve; }));
    await openNodes();
    importNodeProfile({ MDS_LOG_LEVEL: 'DEBUG' });
    await waitFor(() => expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(1));
    pickNode('2');
    await screen.findByText('Log level');
    await act(async () => finish({ data: { hw_id: '1', revision: 'node-1-v1', dry_run: true, changes: [
      { name: 'MDS_LOG_LEVEL', before: 'INFO', before_present: true, after: 'DEBUG' },
    ] } }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(1);
  });

  test('reloads only the reviewed aircraft after a save conflict and requires another review', async () => {
    reportedNodes();
    await openNodes();
    pickNode('2');
    await screen.findByText('Log level');
    importNodeProfile({ MDS_LOG_LEVEL: 'DEBUG' });
    const dialog = await screen.findByRole('dialog', { name: 'Review settings for Aircraft 2' });
    mockPatchFleetNodeEnvResponse.mockRejectedValueOnce({ response: { status: 409 } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save selected changes' }));
    await screen.findByText('Settings changed for Aircraft 2');
    expect(mockGetFleetNodeEnvResponse.mock.calls.map(([id]) => id)).toEqual(['1', '2', '2']);
    expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  test.each([
    ['DEBUG', 'node-1-v2', 'Saved values match the review'],
    ['INFO', 'node-1-v3', 'Saved values differ from the review'],
    ['DEBUG', null, 'Save unconfirmed'],
    [null, null, 'Save unconfirmed'],
  ])('reads back an uncertain node save once, without resending it (%s, %s)', async (saved, revision, title) => {
    await openNodes();
    importNodeProfile({ MDS_LOG_LEVEL: 'DEBUG' });
    const dialog = await screen.findByRole('dialog', { name: 'Review settings for Aircraft 1' });
    mockPatchFleetNodeEnvResponse.mockRejectedValueOnce({ response: { status: 504 } });
    if (saved === null) {
      mockGetFleetNodeEnvResponse.mockRejectedValueOnce(new Error('Offline'));
    } else {
      mockGetFleetNodeEnvResponse.mockResolvedValueOnce({ data: {
        ...nodeEnvPayload, revision, values: [{ ...nodeLog, value: saved }],
      } });
    }
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save selected changes' }));
    expect(await screen.findByText(`${title} for Aircraft 1`)).toBeVisible();
    expect(mockGetFleetNodeEnvResponse.mock.calls.map(([id]) => id)).toEqual(['1', '1']);
    expect(mockPatchFleetNodeEnvResponse).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  test('a late readback after a lost save reply cannot report a result on another aircraft', async () => {
    let finish;
    reportedNodes();
    await openNodes();
    importNodeProfile({ MDS_LOG_LEVEL: 'DEBUG' });
    const dialog = await screen.findByRole('dialog', { name: 'Review settings for Aircraft 1' });
    mockPatchFleetNodeEnvResponse.mockRejectedValueOnce(new Error('Connection closed'));
    mockGetFleetNodeEnvResponse.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save selected changes' }));
    await waitFor(() => expect(finish).toBeDefined());
    pickNode('2');
    await screen.findByText('Log level');
    await act(async () => finish({ data: {
      ...nodeEnvPayload, revision: 'later', values: [{ ...nodeLog, value: 'DEBUG' }],
    } }));
    expect(screen.queryByText(/Saved values match|Saved values differ|Save unconfirmed/i)).not.toBeInTheDocument();
    expect(mockPatchFleetNodeEnvResponse.mock.calls.map(([id]) => id)).toEqual(['1', '1']);
  });

  test.each([
    [{ version: 2 }, { MDS_LOG_LEVEL: 'DEBUG' }, /unsupported profile version/i],
    [{ scope: 'gcs' }, { MDS_LOG_LEVEL: 'DEBUG' }, /only NODE env profiles/i],
    [{}, { MDS_LOG_LEVEL: {} }, /text, numeric, or boolean/i],
    [{}, { MDS_HW_ID: '99', MDS_LOG_LEVEL: 'DEBUG' }, /MDS_HW_ID cannot be edited/i],
  ])('rejects incompatible node profile entries before review', async (overrides, entries, message) => {
    await openNodes();
    importNodeProfile(entries, overrides);
    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(mockPatchFleetNodeEnvResponse).not.toHaveBeenCalled();
  });

  test('export keeps source ID as metadata and excludes target-owned identity entries', async () => {
    const identity = { ...nodeEnvPayload.values[0], name: 'MDS_HW_ID', title: 'Hardware ID', editable: true, value: '1' };
    mockGetFleetNodeEnvResponse.mockResolvedValueOnce({ data: { ...nodeEnvPayload, values: [...nodeEnvPayload.values, identity] } });
    await openNodes();
    expect(screen.getByRole('button', { name: 'View MDS_HW_ID' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Export selected drone env profile' }));
    const blob = URL.createObjectURL.mock.calls[0][0];
    const raw = await new Promise((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.readAsText(blob);
    });
    expect(JSON.parse(raw)).toMatchObject({ scope: 'node', hw_id: '1' });
    expect(JSON.parse(raw).entries).toEqual({ MDS_CONNECTIVITY_BACKEND: 'smart-wifi-manager' });
  });
});
