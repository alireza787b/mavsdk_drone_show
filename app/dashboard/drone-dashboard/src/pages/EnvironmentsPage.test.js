import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const mockGetEnvRegistryResponse = jest.fn();
const mockGetGcsEnvResponse = jest.fn();
const mockGetUnifiedGitStatusResponse = jest.fn();
const mockGetFleetNodeEnvResponse = jest.fn();
const mockUpdateGcsEnvResponse = jest.fn();
const mockUpdateFleetNodeEnvResponse = jest.fn();
const mockApplyGcsEnvResponse = jest.fn();

jest.mock('../services/gcsApiService', () => ({
  getEnvRegistryResponse: (...args) => mockGetEnvRegistryResponse(...args),
  getGcsEnvResponse: (...args) => mockGetGcsEnvResponse(...args),
  getUnifiedGitStatusResponse: (...args) => mockGetUnifiedGitStatusResponse(...args),
  getFleetNodeEnvResponse: (...args) => mockGetFleetNodeEnvResponse(...args),
  updateGcsEnvResponse: (...args) => mockUpdateGcsEnvResponse(...args),
  updateFleetNodeEnvResponse: (...args) => mockUpdateFleetNodeEnvResponse(...args),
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
    URL.createObjectURL = jest.fn(() => 'blob:env-profile');
    URL.revokeObjectURL = jest.fn();
    HTMLAnchorElement.prototype.click = jest.fn();
    mockGetEnvRegistryResponse.mockResolvedValue({ data: registryPayload });
    mockGetGcsEnvResponse.mockResolvedValue({ data: envPayload });
    mockGetUnifiedGitStatusResponse.mockResolvedValue({ data: fleetPayload });
    mockGetFleetNodeEnvResponse.mockResolvedValue({ data: nodeEnvPayload });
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
    mockUpdateFleetNodeEnvResponse.mockResolvedValue({
      data: {
        success: true,
        changed_keys: ['MDS_CONNECTIVITY_BACKEND'],
        restart_required: true,
        config_path: '/etc/mds/local.env',
      },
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

  test('renders registry-backed GCS environment posture', async () => {
    renderPage();

    expect(await screen.findByRole('heading', { level: 1, name: 'Settings' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ground station' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText('/etc/mds/gcs.env')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Settings information' }));
    const information = await screen.findByRole('dialog', { name: 'Settings information' });
    expect(within(information).getByText('/etc/mds/gcs.env')).toBeInTheDocument();
    expect(within(information).getByRole('link', { name: 'Registry reference' })).toHaveAttribute('href');
    expect(within(information).getByRole('link', { name: 'Variable reference' })).toHaveAttribute('href');
    fireEvent.keyDown(information, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(await screen.findByText('Runtime mode')).toBeInTheDocument();
    expect(screen.getByText('Simurgh non-action circuit breaker')).toBeInTheDocument();
    expect(screen.getByText('Dashboard auth')).toBeInTheDocument();
    expect(screen.queryByText('Auth users file')).not.toBeInTheDocument();
    expect(screen.getByText(/unregistered keys/i)).toBeInTheDocument();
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
    expect(within(editor).getByRole('textbox', { name: 'Value' })).toHaveValue('30');
    expect(within(editor).getByRole('textbox', { name: 'Value' })).toHaveAccessibleDescription('Greater than 0');
    expect(within(editor).getByText('40.0 (process)')).toBeInTheDocument();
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
      [{ updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: 45, MDS_MODE: 'real', MDS_AUTH_ENABLED: 'false' },
        dry_run: true, expected_revision: envPayload.revision }],
      [{ updates: { MDS_ULOG_PROXY_TIMEOUT_SEC: '45.0' }, expected_revision: envPayload.revision }],
    ]);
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

  test('blocks confirms when node selection changed since profile review', async () => {
    mockGetUnifiedGitStatusResponse.mockResolvedValueOnce({ data: { git_status: {
      ...fleetPayload.git_status,
      2: { ...fleetPayload.git_status[1], hw_id: '2', pos_id: 2 },
    } } });
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: /fleet nodes/i }));
    await screen.findByText('Connectivity backend');
    const profile = { version: 1, kind: 'mds-env-profile', scope: 'node', entries: { MDS_CONNECTIVITY_BACKEND: 'none' } };
    const file = new File([JSON.stringify(profile)], 'node.json');
    fireEvent.change(screen.getByLabelText('Import selected drone env profile file'), { target: { files: [file] } });
    const dialog = await screen.findByRole('dialog', { name: /import drone 1/i });
    fireEvent.click(screen.getByRole('button', { name: /drone 2 hw 2/i }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Import' }));
    expect(await screen.findByText(/review the profile again for the selected drone/i)).toBeInTheDocument();
    expect(mockUpdateFleetNodeEnvResponse.mock.calls).toEqual([
      ['1', { updates: { MDS_CONNECTIVITY_BACKEND: 'none' }, dry_run: true }],
    ]);
  });

  test('shows and edits selected fleet node env values', async () => {
    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: /fleet nodes/i }));

    expect((await screen.findAllByText(/hw 1/i)).length).toBeGreaterThan(0);
    expect(screen.getByText('real')).toBeInTheDocument();
    expect(screen.getByText('5/20')).toBeInTheDocument();
    expect(screen.getByText(/identity ok/i)).toBeInTheDocument();
    expect(await screen.findByText('Connectivity backend')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /edit mds_connectivity_backend/i }));
    fireEvent.change(screen.getByRole('combobox', { name: /^value$/i }), { target: { value: 'none' } });
    fireEvent.click(screen.getByRole('button', { name: /^save$/i }));

    await waitFor(() => {
      expect(mockUpdateFleetNodeEnvResponse).toHaveBeenCalledWith('1', {
        updates: { MDS_CONNECTIVITY_BACKEND: 'none' },
      });
    });
  });
});
