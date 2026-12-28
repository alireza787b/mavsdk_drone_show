import React, { act } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import App from './App';
import { getAuthStatusResponse } from './services/gcsApiService';

// Mock primary routed pages
jest.mock('./pages/Overview', () => ({ __esModule: true, default: () => <div data-testid="overview" /> }));
let mockMissionConfigLoad;
jest.mock('./pages/MissionConfig', () => ({
  __esModule: true,
  default: () => {
    if (mockMissionConfigLoad) throw mockMissionConfigLoad;
    const { PageShell } = jest.requireActual('./components/ui');
    return <PageShell title="Station settings" docsRoute="/mission-config"
      docsOptions={{ doc: { label: 'Station format', docPath: 'docs/guides/config-json-format.md' } }}>
      <div data-testid="mission-config" />
    </PageShell>;
  },
}));
jest.mock('./components/SidebarMenu', () => ({ collapsed, mobile, mobileOpen }) => (
  <nav
    data-testid="sidebar"
    data-collapsed={String(collapsed)}
    data-mobile={String(mobile)}
    data-open={String(mobileOpen)}
  />
));
let mockSoftwareNotice;
let mockActivity;
jest.mock('./components/SyncWarningBanner', () => ({ __esModule: true, default: () => <div data-testid="software-row" />, useSoftwareNotice: () => mockSoftwareNotice }));
jest.mock('./components/CommandActivityPanel', () => () => <section data-testid="command-activity" />);
jest.mock('./components/ErrorBoundary', () => ({ children }) => <>{children}</>);
jest.mock('./contexts/CommandActivityContext', () => ({
  CommandActivityProvider: ({ children }) => <>{children}</>,
  useCommandActivity: () => mockActivity,
}));
jest.mock('./hooks/useGcsRuntimeStatus', () => ({
  __esModule: true,
  default: () => ({
    loading: false,
    error: null,
    mode: 'sitl',
    modeLabel: 'SITL',
    configuredMode: 'sitl',
    configuredModeLabel: 'SITL',
    restartRequired: false,
    docs: {},
  }),
}));

// Mock lazy-loaded pages — must return { default: Component } for React.lazy
jest.mock('./pages/SwarmDesign', () => ({ __esModule: true, default: () => {
  const { PageShell } = jest.requireActual('./components/ui');
  return <PageShell title="Smart Swarm" docsRoute="/swarm-design"
    docsOptions={{ repoUrl: 'git@github.com:demo/station.git', branch: 'release/v6' }}><div data-testid="smart-swarm" /></PageShell>;
} }));
jest.mock('./pages/DroneShowWorkspace', () => ({ __esModule: true, default: () => <div data-testid="drone-show-workspace" /> }));
jest.mock('./pages/CustomShowWorkspace', () => ({ __esModule: true, default: () => <div data-testid="custom-show" /> }));
jest.mock('./pages/GlobeView', () => ({ __esModule: true, default: () => <div data-testid="globe-view" /> }));
jest.mock('./pages/SwarmTrajectoryWorkspace', () => ({ __esModule: true, default: () => <div data-testid="swarm-trajectory" /> }));
jest.mock('./pages/TrajectoryPlanning', () => ({ __esModule: true, default: () => <div data-testid="trajectory-planning" /> }));
jest.mock('./pages/QuickScoutPage', () => ({ __esModule: true, default: () => <div data-testid="quickscout" /> }));
jest.mock('./pages/FleetEnrollmentPage', () => ({ __esModule: true, default: () => <div data-testid="fleet-enrollment" /> }));
jest.mock('./pages/SimurghOperatorPage', () => ({ __esModule: true, default: () => <div data-testid="simurgh-operator" /> }));
jest.mock('./pages/LogViewer', () => ({ __esModule: true, default: () => <div data-testid="log-viewer" /> }));

// Mock services
jest.mock('./services/logService', () => ({
  reportFrontendError: jest.fn().mockResolvedValue({ status: 'received' }),
}));

jest.mock('./services/gcsApiService', () => {
  const actual = jest.requireActual('./services/gcsApiService');
  return {
    ...actual,
    getFleetConfigResponse: async () => ({ data: [] }),
    getFleetTelemetryResponse: async () => ({ data: { telemetry: {} } }),
    getUnifiedGitStatusResponse: async () => ({ data: { needs_sync_count: 0 } }),
    fetchGcsResource: async () => ({ data: {} }),
    getAuthStatusResponse: jest.fn(),
    loginResponse: jest.fn(),
    logoutResponse: jest.fn().mockResolvedValue({ data: { authenticated: false } }),
    setGcsCsrfToken: jest.fn(),
  };
});

describe('App', () => {
  const originalInnerWidth = window.innerWidth;

  beforeEach(() => {
    mockSoftwareNotice = null;
    mockActivity = { newResults: [] };
    getAuthStatusResponse.mockResolvedValue({
      data: {
        dashboard_auth_enabled: false,
        api_auth_enabled: false,
        authenticated: false,
      },
    });
  });

  afterEach(() => {
    window.innerWidth = originalInnerWidth;
    window.history.pushState({}, '', '/');
  });

  test('renders without crashing', async () => {
    render(<App />);
    expect(await screen.findByTestId('sidebar')).toBeInTheDocument();
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
    expect(screen.getByTestId('command-activity')).toBeInTheDocument();
  });

  test('one clear action acknowledges only the displayed results and software memo', async () => {
    const result = { commandId: 'finished', isTerminal: true };
    const active = { commandId: 'running', isTerminal: false };
    mockActivity = { newResults: [result], commandMonitors: [active, result], clearResults: jest.fn(), dismissCommandMonitor: jest.fn() };
    mockSoftwareNotice = { count: 2, label: 'Review software', clear: jest.fn() };
    render(<App />);
    const memo = await screen.findByRole('button', { name: /Memos · Review software/ });
    fireEvent.click(memo);
    expect(screen.getByTestId('software-row')).toBeVisible();
    fireEvent.keyDown(memo, { key: 'Escape' });
    expect(memo).toHaveFocus();
    expect(screen.queryByTestId('software-row')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Clear all notices' }));
    expect(mockActivity.clearResults).toHaveBeenCalledWith([result]);
    expect(mockActivity.dismissCommandMonitor).not.toHaveBeenCalled();
    expect(mockSoftwareNotice.clear).toHaveBeenCalledTimes(1);
  });

  test('renders sidebar navigation', async () => {
    render(<App />);
    expect(await screen.findByTestId('sidebar')).toBeInTheDocument();
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
  });

  test('renders default route (Overview)', async () => {
    render(<App />);
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /dashboard guide/i })).toHaveAttribute(
      'href',
      expect.stringContaining('/docs/guides/dashboard-operator.md')
    );
    const strip = screen.getByRole('group', { name: 'Operations and notifications' });
    expect(strip).toContainElement(screen.getByRole('link', { name: /dashboard guide/i }));
    expect(strip).toContainElement(screen.getByTestId('command-activity'));
  });

  test('one shell guide uses the page repository and branch without a second header action', async () => {
    window.history.pushState({}, '', '/swarm-design?tab=design');
    render(<App />);
    await screen.findByRole('heading', { name: 'Smart Swarm' });
    const guide = screen.getByRole('link', { name: 'Smart swarm guide' });
    expect(screen.getByRole('group', { name: 'Operations and notifications' })).toContainElement(guide);
    expect(guide).toHaveAttribute('href', 'https://github.com/demo/station/blob/release/v6/docs/features/smart-swarm.md');
  });

  test('retries a failed first access check before opening the dashboard', async () => {
    let failAccessCheck;
    getAuthStatusResponse.mockReturnValueOnce(new Promise((_, reject) => { failAccessCheck = reject; }));

    render(<App />);
    expect(screen.getByRole('status')).toHaveTextContent('Checking access…');
    expect(getAuthStatusResponse).toHaveBeenLastCalledWith({ timeout: 10000 });
    expect(screen.queryByTestId('sidebar')).not.toBeInTheDocument();

    failAccessCheck(new Error('Internal server diagnostics'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn’t connect to the GCS');
    expect(screen.queryByText('Internal server diagnostics')).not.toBeInTheDocument();
    expect(screen.queryByTestId('sidebar')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(getAuthStatusResponse).toHaveBeenLastCalledWith({ timeout: 10000 });
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
  });

  test('keeps the shell available while a workspace is opening', async () => {
    let finishLoading;
    mockMissionConfigLoad = new Promise(resolve => { finishLoading = resolve; });
    window.history.pushState({}, '', '/mission-config');
    render(<App />);

    expect(await screen.findByText('Opening workspace…')).toBeVisible();
    expect(screen.getByRole('status')).toHaveTextContent('Opening workspace…');
    expect(screen.getByTestId('sidebar')).toBeVisible();

    await act(async () => {
      mockMissionConfigLoad = undefined;
      finishLoading();
    });
    expect(await screen.findByTestId('mission-config')).toBeVisible();
    expect(screen.getByRole('link', { name: 'Mission Config guide' })).toHaveAttribute('href', expect.stringContaining('/docs/guides/project-setup.md'));
    expect(screen.getByRole('link', { name: 'Station format' })).toHaveAttribute('href', expect.stringContaining('/docs/guides/config-json-format.md'));
    expect(screen.queryByText('Opening workspace…')).not.toBeInTheDocument();
  });

  test('requires login when API auth is enabled even if dashboard auth is open', async () => {
    getAuthStatusResponse.mockResolvedValueOnce({
      data: {
        dashboard_auth_enabled: false,
        api_auth_enabled: true,
        authenticated: false,
      },
    });

    render(<App />);

    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByTestId('overview')).not.toBeInTheDocument();
  });

  test('uses overlay navigation on mobile viewports', async () => {
    window.innerWidth = 375;
    render(<App />);

    const sidebar = await screen.findByTestId('sidebar');
    expect(sidebar).toHaveAttribute('data-mobile', 'true');
    expect(sidebar).toHaveAttribute('data-collapsed', 'false');
    expect(sidebar).toHaveAttribute('data-open', 'false');

    fireEvent.click(screen.getByLabelText('Open navigation menu'));
    const backdrop = screen.getByLabelText('Close navigation overlay');
    expect(backdrop).toBeInTheDocument();
    const controls = screen.getByRole('group', { name: 'Mobile navigation' });
    expect(controls).not.toContainElement(backdrop);
    expect(controls).toContainElement(screen.getByLabelText('Close navigation menu'));
    expect(controls).toHaveClass('is-open');
    expect(screen.queryByLabelText('Open GCS Runtime')).not.toBeInTheDocument();
    expect(sidebar).toHaveAttribute('data-open', 'true');
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
  });

  test('routes to the Simurgh Operator dashboard', async () => {
    window.history.pushState({}, '', '/simurgh');
    render(<App />);

    expect(await screen.findByTestId('simurgh-operator')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /simurgh guide/i })).toHaveAttribute(
      'href',
      expect.stringContaining('/docs/guides/simurgh-operator.md')
    );
  });

  test('redirects legacy route-editor bookmarks to the single mission Plan', async () => {
    window.history.pushState({}, '', '/trajectory-planning');
    render(<App />);
    expect(await screen.findByTestId('swarm-trajectory')).toBeInTheDocument();
    expect(window.location.pathname + window.location.search).toBe('/swarm-trajectory?tab=plan');
    expect(screen.queryByTestId('trajectory-planning')).not.toBeInTheDocument();
  });

  test('old aircraft-detail bookmarks resolve to the canonical Overview', async () => {
    window.history.pushState({}, '', '/drone-detail');
    render(<App />);
    expect(await screen.findByTestId('overview')).toBeInTheDocument();
    expect(window.location.pathname).toBe('/');
  });
});
