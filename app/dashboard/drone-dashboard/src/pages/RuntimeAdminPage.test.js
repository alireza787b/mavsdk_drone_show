import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const mockSaveGcsConfigResponse = jest.fn();
const mockApplyGcsConfigResponse = jest.fn();
const mockApplyRuntimeUpdateResponse = jest.fn();
const mockFetchGcsResource = jest.fn();
const mockPostGcsResource = jest.fn();
let mockAuthContext = {
  dashboardAuthEnabled: false,
  apiAuthEnabled: false,
  role: null,
  user: null,
  status: { dashboard_auth_enabled: false, api_auth_enabled: false },
  logout: jest.fn(),
};

jest.mock('../hooks/useGcsGitInfo', () => ({
  __esModule: true,
  default: jest.fn(() => ({})),
}));

jest.mock('../hooks/useGcsRuntimeStatus', () => ({
  __esModule: true,
  default: jest.fn(() => ({})),
}));

jest.mock('../contexts/AuthContext', () => ({
  useAuth: () => mockAuthContext,
}));

jest.mock('../services/gcsApiService', () => ({
  saveGcsConfigResponse: (...args) => mockSaveGcsConfigResponse(...args),
  applyGcsConfigResponse: (...args) => mockApplyGcsConfigResponse(...args),
  applyRuntimeUpdateResponse: (...args) => mockApplyRuntimeUpdateResponse(...args),
  fetchGcsResource: (...args) => mockFetchGcsResource(...args),
  postGcsResource: (...args) => mockPostGcsResource(...args),
  GCS_ROUTE_KEYS: {
    systemRuntimeStatus: 'systemRuntimeStatus',
  },
  listAuthUsersResponse: jest.fn().mockResolvedValue({ data: { users: [] } }),
  listAuthTokensResponse: jest.fn().mockResolvedValue({ data: { tokens: [] } }),
  createAuthUserResponse: jest.fn(),
  updateAuthUserResponse: jest.fn(),
  createAuthTokenResponse: jest.fn(),
  revokeAuthTokenResponse: jest.fn(),
}));

const RuntimeAdminPage = require('./RuntimeAdminPage').default;
const routerFuture = { v7_relativeSplatPath: true, v7_startTransition: true };

const baseGitInfo = {
  repo: 'demo/customer-mds',
  branch: 'customer-demo',
  commit: 'abcdef12',
};

const baseRuntimeStatus = {
  error: null,
  loading: false,
  mode: 'real',
  modeLabel: 'REAL',
  configuredMode: 'real',
  configuredModeLabel: 'REAL',
  modeSource: 'env:MDS_MODE',
  repoAccessMode: 'https_token_file',
  gitAutoPush: false,
  configuredGitAutoPush: false,
  restartRequired: false,
  sitlInstanceCount: 0,
  installDir: '/opt/demo-gcs',
  gcsConfigPath: '/etc/mds/gcs.env',
  raw: {
    git_auth_token_file: '/root/.mds_git_read_token',
    git_auth_token_file_readable: true,
    git_ssh_key_file: null,
    git_ssh_key_file_readable: false,
  },
  gitAuthHealth: {
    status: 'healthy',
    summary: 'HTTPS token-file access is configured and readable.',
    issues: [],
  },
  repoSyncStatus: {
    branch: 'customer-demo',
    commit: 'abcdef12',
    remote_url: 'https://github.com/demo/customer-mds.git',
    tracking_branch: 'origin/customer-demo',
    status: 'clean',
    commits_ahead: 0,
    commits_behind: 2,
    update_readiness: 'ready_to_fast_forward',
    update_summary: 'Tracking branch is ahead by 2 commit(s); a controlled fast-forward update is available.',
    fast_forward_update_available: true,
  },
  fleetDefaults: {
    profile_id: 'customer-alpha',
    profile_source: 'file:/tmp/deployment.env',
    connectivity_backend: 'smart-wifi-manager',
    smart_wifi_manager_repo_url_https: 'https://github.com/demo/smart-wifi-manager.git',
    smart_wifi_manager_ref: 'v1.2.3',
    smart_wifi_manager_mode: 'fleet-merge',
    smart_wifi_manager_import_mode: 'merge',
    smart_wifi_manager_install_dir: '/opt/demo-smartwifi',
    smart_wifi_manager_dashboard_listen: '0.0.0.0:9080',
    smart_wifi_manager_profile_path: 'deployment/connectivity/demo/profile.json',
    mavlink_management_mode: 'fleet-merge',
    mavlink_anywhere_repo_url_https: 'https://github.com/demo/mavlink-anywhere.git',
    mavlink_anywhere_ref: 'v9.9.9',
    mavlink_anywhere_install_dir: '/opt/demo-mavlink',
    mavlink_anywhere_dashboard_listen: '0.0.0.0:9070',
    mavlink_anywhere_skip_dashboard: false,
  },
  mavlinkRuntime: {
    management_mode: 'fleet-merge',
    ref: 'v9.9.9',
    repo_web_url: 'https://github.com/demo/mavlink-anywhere/tree/v9.9.9',
    install_dir: '/opt/demo-mavlink',
    runtime_present: true,
    router_binary_present: true,
    router_service_status: 'active',
    dashboard_listen: '0.0.0.0:9070',
    dashboard_service_status: 'active',
  },
  connectivityRuntime: {
    backend: 'smart-wifi-manager',
    mode: 'fleet-merge',
    ref: 'v1.2.3',
    repo_web_url: 'https://github.com/demo/smart-wifi-manager/tree/v1.2.3',
    install_dir: '/opt/demo-smartwifi',
    profile_path: '/tmp/demo-profile.json',
    profile_present: true,
    dashboard_listen: '0.0.0.0:9080',
    service_status: 'active',
  },
  docs: {
    mds_init_setup: 'https://github.com/demo/customer-mds/blob/customer-demo/docs/guides/mds-init-setup.md',
    fleet_sync_and_secrets: 'https://github.com/demo/customer-mds/blob/customer-demo/docs/guides/fleet-sync-and-secrets.md',
    mavlink_routing_setup: 'https://github.com/demo/customer-mds/blob/customer-demo/docs/guides/mavlink-routing-setup.md',
    git_sync_feature: 'https://github.com/demo/customer-mds/blob/customer-demo/docs/features/git-sync.md',
  },
};

describe('RuntimeAdminPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockFetchGcsResource.mockReset().mockResolvedValue({ data: { mode: 'real' } });
    mockAuthContext = {
      dashboardAuthEnabled: false,
      apiAuthEnabled: false,
      role: null,
      user: null,
      status: { dashboard_auth_enabled: false, api_auth_enabled: false },
      logout: jest.fn(),
    };
  });

  test('renders live runtime posture and doc links', () => {
    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>
    );

    expect(screen.getByRole('heading', { level: 1, name: /gcs runtime/i })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Mode', exact: true })).toBeVisible();
    expect(screen.getByRole('link', { name: /open fleet ops/i })).toHaveAttribute('href', '/fleet-ops');
    expect(screen.getByRole('button', { name: 'Set runtime mode to REAL' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('Software details')).toBeVisible();
    expect(screen.getByText('Host details')).toBeVisible();
    expect(screen.getByText('/opt/demo-gcs')).not.toBeVisible();
    expect(screen.getByText('Host Capabilities')).not.toBeVisible();
    expect(screen.queryByText('GCS read-only/demo')).not.toBeInTheDocument();
    expect(screen.getByText('Token file configured')).toBeInTheDocument();
    expect(screen.getByText('smart-wifi-manager')).toBeInTheDocument();
    expect(screen.getByText(/https token-file access is configured and readable/i)).toBeInTheDocument();
    expect(screen.getByText(/tracking branch is ahead by 2 commit\(s\)/i)).toBeInTheDocument();
    expect(screen.queryByText('/root/.mds_git_read_token')).not.toBeInTheDocument();
    expect(screen.queryByText('/opt/demo-mavlink')).not.toBeInTheDocument();
    expect(screen.queryByText('/tmp/demo-profile.json')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /run controlled gcs update/i })).toBeEnabled();
    expect(screen.getByRole('link', { name: /bootstrap guide/i })).toHaveAttribute(
      'href',
      'https://github.com/demo/customer-mds/blob/customer-demo/docs/guides/mds-init-setup.md'
    );
    expect(screen.queryByRole('link', { name: /open mavlink-anywhere repo/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /open local dashboard/i })).not.toBeInTheDocument();
  });

  test('an interrupted token creation requires an account read before a new write', async () => {
    const { createAuthTokenResponse, listAuthTokensResponse } = require('../services/gcsApiService');
    mockAuthContext = {
      dashboardAuthEnabled: true,
      apiAuthEnabled: true,
      role: 'admin',
      user: { username: 'admin' },
      logout: jest.fn(),
    };
    let failCreate;
    createAuthTokenResponse.mockReturnValueOnce(new Promise((_, reject) => { failCreate = reject; }));
    render(<MemoryRouter future={routerFuture}><RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} /></MemoryRouter>);

    const launch = screen.getByRole('button', { name: 'Create' });
    fireEvent.click(launch);
    const dialog = screen.getByRole('dialog', { name: 'Create API token' });
    fireEvent.change(within(dialog).getByRole('textbox', { name: 'Purpose' }), { target: { value: 'diagnostic fixture' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create token' }));
    expect(within(dialog).getByRole('button', { name: 'Creating token…' })).toBeDisabled();
    failCreate(new Error('Connection interrupted'));

    expect(await screen.findByText(/Token creation unconfirmed/)).toBeInTheDocument();
    expect(launch).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Refresh accounts' }));
    await waitFor(() => expect(launch).toBeEnabled());
    expect(createAuthTokenResponse).toHaveBeenCalledTimes(1);
    expect(listAuthTokensResponse).toHaveBeenCalledTimes(2);
  });

  test('hides revoked API token audit records by default', async () => {
    const {
      listAuthTokensResponse,
      listAuthUsersResponse,
    } = require('../services/gcsApiService');
    mockAuthContext = {
      dashboardAuthEnabled: true,
      apiAuthEnabled: true,
      role: 'admin',
      user: { username: 'admin' },
      status: { dashboard_auth_enabled: true, api_auth_enabled: true },
      logout: jest.fn(),
    };
    listAuthUsersResponse.mockResolvedValueOnce({ data: { users: [] } });
    listAuthTokensResponse.mockResolvedValueOnce({
      data: {
        tokens: [
          { id: 'tok_active', name: 'operator-current', revoked: false },
          { id: 'tok_old', name: 'codex-board1-inspect-v5366', revoked: true },
        ],
      },
    });

    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>
    );

    expect(await screen.findByText('operator-current')).toBeInTheDocument();
    expect(screen.queryByText('codex-board1-inspect-v5366')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /revoked 1/i }));
    expect(await screen.findByText('codex-board1-inspect-v5366')).toBeInTheDocument();
  });

  test('persists runtime host config and schedules apply restart', async () => {
    mockSaveGcsConfigResponse.mockResolvedValue({
      data: {
        success: true,
        status: 'success',
        message: 'Host-local GCS settings were persisted. Restart the GCS runtime to apply them.',
        configured_mode: 'sitl',
        configured_git_auto_push: true,
        restart_required: true,
        warnings: [],
      },
    });
    mockApplyGcsConfigResponse.mockResolvedValue({
      data: {
        success: true,
        status: 'scheduled',
        message: 'GCS restart scheduled.',
        configured_mode: 'sitl',
        configured_git_auto_push: true,
        restart_required: true,
        scheduled: true,
        restart_delay_ms: 2000,
        warnings: [],
      },
    });

    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole('button', { name: /set runtime mode to sitl/i }));
    expect(screen.queryByRole('button', { name: /enable git auto-push/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /save runtime settings/i }));

    await waitFor(() => {
      expect(mockSaveGcsConfigResponse).toHaveBeenCalledWith({
        mode: 'sitl',
      });
    });

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /apply persisted runtime settings with restart/i })).toBeEnabled();
    });

    fireEvent.click(screen.getByRole('button', { name: /apply persisted runtime settings with restart/i }));

    await waitFor(() => {
      expect(mockApplyGcsConfigResponse).toHaveBeenCalledTimes(1);
    });

    await waitFor(() => {
      expect(screen.getByRole('progressbar', { name: 'Station reconnecting' })).toBeVisible();
    });
  });

  test('can save changed runtime settings and schedule restart from one action', async () => {
    mockSaveGcsConfigResponse.mockResolvedValue({
      data: {
        success: true,
        status: 'success',
        message: 'Host-local GCS settings were persisted. Restart the GCS runtime to apply them.',
        configured_mode: 'sitl',
        configured_git_auto_push: false,
        restart_required: true,
        warnings: [],
      },
    });
    mockApplyGcsConfigResponse.mockResolvedValue({
      data: {
        success: true,
        status: 'scheduled',
        message: 'GCS restart scheduled.',
        configured_mode: 'sitl',
        configured_git_auto_push: false,
        restart_required: true,
        scheduled: true,
        restart_delay_ms: 2000,
        warnings: [],
      },
    });

    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole('button', { name: /set runtime mode to sitl/i }));
    fireEvent.click(screen.getByRole('button', { name: /apply runtime changes and restart gcs/i }));

    await waitFor(() => {
      expect(mockSaveGcsConfigResponse).toHaveBeenCalledWith({
        mode: 'sitl',
      });
    });
    await waitFor(() => {
      expect(mockApplyGcsConfigResponse).toHaveBeenCalledTimes(1);
    });
  });

  test('can check the remote when the cached tracking ref is current', async () => {
    mockApplyRuntimeUpdateResponse.mockResolvedValue({ data: {
      success: true, status: 'up_to_date', scheduled: false,
      message: 'Local checkout matches its tracking branch.', warnings: [],
    } });
    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={{ ...baseRuntimeStatus, repoSyncStatus: {
          ...baseRuntimeStatus.repoSyncStatus, commits_behind: 0,
          update_readiness: 'up_to_date', fast_forward_update_available: false,
        } }} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>
    );
    const update = screen.getByRole('button', { name: /run controlled gcs update/i });
    expect(update).toBeEnabled();
    fireEvent.click(update);
    await waitFor(() => expect(mockApplyRuntimeUpdateResponse).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(update).toBeEnabled());
    expect(screen.queryByRole('progressbar', { name: 'Station reconnecting' })).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  test.each(['blocked_dirty', 'divergent', 'local_ahead', 'no_tracking_branch'])(
    'does not enable the update check for %s', (readiness) => {
      render(<MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={{ ...baseRuntimeStatus, repoSyncStatus: {
          ...baseRuntimeStatus.repoSyncStatus, update_readiness: readiness,
          fast_forward_update_available: false,
        } }} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>);
      expect(screen.getByRole('button', { name: /run controlled gcs update/i })).toBeDisabled();
      expect(mockApplyRuntimeUpdateResponse).not.toHaveBeenCalled();
    }
  );

  test('runs constrained runtime update when the checkout is fast-forwardable', async () => {
    mockApplyRuntimeUpdateResponse.mockResolvedValue({
      data: {
        success: true,
        status: 'scheduled',
        message: 'Controlled GCS update scheduled.',
        update_readiness: 'ready_to_fast_forward',
        current_commit: 'abcdef12',
        target_commit: 'fedcba98',
        tracking_branch: 'origin/customer-demo',
        pending_paths_count: 3,
        blocked_paths: [],
        scheduled: true,
        restart_delay_ms: 2000,
        warnings: [],
      },
    });

    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>
    );

    fireEvent.click(screen.getByRole('button', { name: /run controlled gcs update/i }));

    await waitFor(() => {
      expect(mockApplyRuntimeUpdateResponse).toHaveBeenCalledTimes(1);
    });

    await waitFor(() => {
      expect(screen.getByRole('progressbar', { name: 'Station reconnecting' })).toBeVisible();
    });
  });

  test('presents a status retry when the station restart remains unconfirmed', async () => {
    jest.useFakeTimers();
    try {
      mockSaveGcsConfigResponse.mockResolvedValue({ data: {
        success: true, configured_mode: 'sitl', restart_required: true,
      } });
      mockApplyGcsConfigResponse.mockResolvedValue({ data: {
        status: 'scheduled', scheduled: true, target_mode: 'sitl',
      } });
      render(<MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>);
      fireEvent.click(screen.getByRole('button', { name: 'Set runtime mode to SITL' }));
      fireEvent.click(screen.getByRole('button', { name: 'Apply runtime changes and restart GCS' }));
      expect(await screen.findByRole('progressbar', { name: 'Station reconnecting' })).toBeVisible();
      expect(screen.queryByText('Restart required')).not.toBeInTheDocument();
      await act(async () => { jest.advanceTimersByTime(125000); });
      expect(screen.getByText('Restart unconfirmed')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
      expect(screen.getByRole('progressbar', { name: 'Station reconnecting' })).toBeVisible();
      expect(mockApplyGcsConfigResponse).toHaveBeenCalledTimes(1);
    } finally {
      jest.useRealTimers();
    }
  });

  test.each(['verified', 'unconfirmed'])('reports the matching update receipt as %s', async (phase) => {
    jest.useFakeTimers();
    try {
      const current = 'a'.repeat(40);
      const target = 'b'.repeat(40);
      const verified = {
        target_commit: target, phase: 'verified', previous: { launch_id: 'old-worker' },
        last_verified: { launch_id: 'new-worker', commit: target },
      };
      const status = (commit, launch_id, receipt) => ({ data: {
        mode: 'real', running_software: { commit, launch_id, tracked_changes: false },
        running_dashboard: { commit, launch_id, state: 'verified' }, software_update: receipt,
      } });
      mockApplyRuntimeUpdateResponse.mockResolvedValue({ data: {
        status: 'scheduled', scheduled: true, target_commit: target, previous_launch_id: 'old-worker',
      } });
      const waiting = [
        status(current, 'old-worker'),
        status('c'.repeat(40), 'other-worker'),
        status(target, 'old-worker', verified),
        status(target, 'new-worker'),
        status(target, 'new-worker', { ...verified, previous: { launch_id: 'other' } }),
        status(target, 'new-worker', { ...verified, last_verified: { launch_id: 'other' } }),
        status(target, 'new-worker', { ...verified, phase: 'pending' }),
      ];
      waiting.forEach((result) => mockFetchGcsResource.mockResolvedValueOnce(result));
      mockFetchGcsResource.mockResolvedValue(status(target, 'new-worker', phase === 'verified'
        ? verified : { ...verified, phase, last_verified: { launch_id: 'old-worker', commit: current } }));
      render(
        <MemoryRouter future={routerFuture}>
          <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
        </MemoryRouter>
      );
      fireEvent.click(screen.getByRole('button', { name: /run controlled gcs update/i }));
      await act(async () => { jest.advanceTimersByTime(0); });
      for (let i = 0; i < waiting.length; i += 1) {
        await act(async () => { jest.advanceTimersByTime(i === 0 ? 4500 : 2500); });
        expect(screen.getByText('Waiting for the reviewed revision')).toBeVisible();
      }
      await act(async () => { jest.advanceTimersByTime(2500); });
      const expected = phase === 'verified' ? 'GCS updated to bbbbbbbb.' : 'Update unconfirmed';
      expect(screen.getByText(expected)).toBeVisible();
      if (phase === 'unconfirmed') {
        fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
        await act(async () => { jest.advanceTimersByTime(0); });
      }
      expect(screen.getByText(expected)).toBeVisible();
      expect(Boolean(screen.queryByText(/GCS updated to/))).toBe(phase === 'verified');
      expect(mockApplyRuntimeUpdateResponse).toHaveBeenCalledTimes(1);
      expect(screen.queryByRole('progressbar', { name: 'Station reconnecting' })).toBeNull();
    } finally {
      jest.useRealTimers();
    }
  });

  test('waits for served dashboard evidence and retries only its diagnostic after an unconfirmed readback', async () => {
    jest.useFakeTimers();
    try {
      const target = 'b'.repeat(40);
      const data = {
        mode: 'real', running_software: { commit: target, launch_id: 'new-worker', tracked_changes: false },
        running_dashboard: null,
        software_update: { target_commit: target, phase: 'verified', previous: { launch_id: 'old-worker' },
          last_verified: { launch_id: 'new-worker', commit: target } },
      };
      mockApplyRuntimeUpdateResponse.mockResolvedValue({ data: {
        status: 'scheduled', scheduled: true, target_commit: target, previous_launch_id: 'old-worker',
      } });
      mockFetchGcsResource.mockImplementation(async () => ({ data: { ...data } }));
      mockPostGcsResource.mockResolvedValue({ data: { status: 'checking' } });
      render(<MemoryRouter future={routerFuture}>
        <RuntimeAdminPage runtimeOverride={baseRuntimeStatus} gitInfoOverride={baseGitInfo} />
      </MemoryRouter>);
      fireEvent.click(screen.getByRole('button', { name: /run controlled gcs update/i }));
      await act(async () => { jest.advanceTimersByTime(0); });
      await act(async () => { jest.advanceTimersByTime(4500); });
      expect(screen.getByText('Verifying dashboard')).toBeVisible();
      expect(screen.queryByText(/GCS updated to/)).toBeNull();
      data.running_dashboard = { state: 'unconfirmed', commit: target, launch_id: 'new-worker' };
      await act(async () => { jest.advanceTimersByTime(2500); });
      expect(screen.getByText('Dashboard unconfirmed')).toBeVisible();
      fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
      await act(async () => { jest.advanceTimersByTime(0); });
      expect(mockPostGcsResource).toHaveBeenCalledWith('/api/v1/system/dashboard-verification', {});
      data.running_dashboard = { state: 'verified', commit: target, launch_id: 'new-worker' };
      await act(async () => { jest.advanceTimersByTime(4500); });
      expect(screen.getByText('GCS updated to bbbbbbbb.')).toBeVisible();
      expect(mockApplyRuntimeUpdateResponse).toHaveBeenCalledTimes(1);
    } finally { jest.useRealTimers(); }
  });

  test('warns when switching toward REAL while local SITL containers still exist', () => {
    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage
          runtimeOverride={{
            ...baseRuntimeStatus,
            mode: 'sitl',
            modeLabel: 'SITL',
            configuredMode: 'real',
            configuredModeLabel: 'REAL',
            restartRequired: true,
            sitlInstanceCount: 2,
          }}
          gitInfoOverride={baseGitInfo}
        />
      </MemoryRouter>
    );

    expect(screen.getByText(/2 local SITL instance\(s\) are still running/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /open sitl control/i })).toHaveAttribute('href', '/sitl-control');
  });

  test('disables constrained update when a restart is already pending', () => {
    render(
      <MemoryRouter future={routerFuture}>
        <RuntimeAdminPage
          runtimeOverride={{
            ...baseRuntimeStatus,
            restartRequired: true,
          }}
          gitInfoOverride={baseGitInfo}
        />
      </MemoryRouter>
    );

    expect(screen.getByRole('button', { name: /run controlled gcs update/i })).toBeDisabled();
    expect(screen.getByText(/apply the pending runtime restart before attempting an in-place gcs update/i)).toBeInTheDocument();
  });
});
