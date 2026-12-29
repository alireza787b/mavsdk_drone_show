import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SitlControlPage from './SitlControlPage';

import { GIT_COMMIT } from '../version';
import {
  createSitlInstance,
  getSitlControlHost,
  getSitlControlImages,
  getSitlControlInstanceLogs,
  getSitlControlInstances,
  getSitlControlOperation,
  getSitlControlOperations,
  getSitlControlPolicy,
  reconcileSitlFleet,
  releaseSitlImage,
  removeSitlInstance,
  restartSitlInstance,
  runSitlInstanceAction,
} from '../services/sitlControlService';
jest.mock('../features/fleet-overview/useFleetResources', () => () => ({
  drones: [{ hw_ID: '1', update_time: 1760000000, telemetry_available: true }],
  config: { response: { data: [{ hw_id: '1' }] } },
  configuredIds: ['1'],
  nowMs: 1760000000000,
}));

jest.mock('../services/sitlControlService', () => ({
  getSitlControlPolicy: jest.fn(),
  createSitlInstance: jest.fn(),
  getSitlControlHost: jest.fn(),
  getSitlControlImages: jest.fn(),
  getSitlControlInstances: jest.fn(),
  getSitlControlInstanceLogs: jest.fn(),
  getSitlControlOperations: jest.fn(),
  getSitlControlOperation: jest.fn(),
  reconcileSitlFleet: jest.fn(),
  releaseSitlImage: jest.fn(),
  restartSitlInstance: jest.fn(),
  removeSitlInstance: jest.fn(),
  runSitlInstanceAction: jest.fn(),
}));

jest.setTimeout(15000);

describe('SitlControlPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();

    getSitlControlPolicy.mockResolvedValue({
      sim_mode: true,
      read_only: false,
      defaults: {
        default_image: 'mavsdk-drone-show-sitl:latest',
        default_network_name: 'drone-network',
        default_git_sync: true,
        default_requirements_sync: true,
      },
      features: {
        lifecycle_mutations: true,
        cleanup_removals: true,
        bulk_actions: true,
        image_release: true,
      },
      docker: {
        daemon_reachable: true,
        server_version: '28.0.0',
        socket_path: '/var/run/docker.sock',
      },
    });
    getSitlControlHost.mockResolvedValue({
      host: {
        hostname: 'hetzner',
        platform: 'Linux',
        platform_release: '6.8.0',
        architecture: 'x86_64',
        cpu_count_logical: 8,
        memory_total_bytes: 4 * 1024 * 1024 * 1024,
        memory_available_bytes: 2 * 1024 * 1024 * 1024,
        disk_path: '/tmp',
        disk_total_bytes: 40 * 1024 * 1024 * 1024,
        disk_free_bytes: 12 * 1024 * 1024 * 1024,
        portainer_available: true,
        portainer_port: 9000,
        portainer_scheme: 'http',
      },
    });
    getSitlControlImages.mockResolvedValue({
      images: [
        {
          image_id: 'sha256:1',
          primary_tag: 'mavsdk-drone-show-sitl:latest',
          repo_tags: ['mavsdk-drone-show-sitl:latest', 'mavsdk-drone-show-sitl:v5'],
          branch: 'main',
          commit: 'abc1234',
          in_use_by_instances: 1,
          size_bytes: 1024 * 1024 * 1024,
          created_at: '2026-04-13T00:00:00Z',
        },
      ],
    });
    getSitlControlInstances.mockResolvedValue({
      instances: [
        {
          container_id: 'container-one',
          name: 'drone-1',
          state: 'running',
          status: 'running',
          hw_id: '1',
          pos_id_hint: 1,
          image_ref: 'mavsdk-drone-show-sitl:latest',
          git_repo_url: 'https://github.com/alireza787b/mavsdk_drone_show.git',
          git_branch: 'main',
          ip_addresses: { 'drone-network': '172.18.0.2' },
          git_sync_enabled: true,
          requirements_sync_enabled: true,
          started_at: '2026-04-13T00:01:00Z',
        },
        {
          container_id: 'container-two',
          name: 'drone-2',
          state: 'exited',
          status: 'exited',
          hw_id: '2',
          pos_id_hint: 2,
          image_ref: 'mavsdk-drone-show-sitl:latest',
          git_repo_url: 'https://github.com/alireza787b/mavsdk_drone_show.git',
          git_branch: 'main',
          ip_addresses: { 'drone-network': '172.18.0.3' },
          git_sync_enabled: false,
          requirements_sync_enabled: true,
          started_at: '2026-04-13T00:02:00Z',
        },
      ],
    });
    getSitlControlInstanceLogs.mockResolvedValue({
      lines: ['boot', 'ready'],
      source: 'docker',
    });
    getSitlControlOperations.mockResolvedValue({
      operations: [
        {
          operation_id: 'sitl-op-1',
          operation_type: 'reconcile_fleet',
          status: 'running',
          summary: 'Reconciling SITL fleet',
          detail: 'Waiting for readiness',
          affected_instances: ['drone-1'],
          log_lines: ['boot'],
          created_at: 1000,
          updated_at: 1000,
        },
      ],
    });
    getSitlControlOperation.mockResolvedValue({
      operation_id: 'sitl-op-1',
      operation_type: 'reconcile_fleet',
      status: 'running',
      summary: 'Reconciling SITL fleet',
      detail: 'Waiting for readiness',
      affected_instances: ['drone-1'],
      log_lines: ['boot', 'ready'],
      created_at: 1000,
      updated_at: 1001,
    });
    reconcileSitlFleet.mockResolvedValue({
      operation_id: 'sitl-op-2',
      summary: 'SITL fleet reconcile queued',
    });
    createSitlInstance.mockResolvedValue({
      operation_id: 'sitl-op-create',
      summary: 'Created drone-3',
    });
    restartSitlInstance.mockResolvedValue({
      operation_id: 'sitl-op-3',
      summary: 'Restart queued',
    });
    removeSitlInstance.mockResolvedValue({
      operation_id: 'sitl-op-4',
      summary: 'Remove queued',
    });
    runSitlInstanceAction.mockResolvedValue({
      operation_id: 'sitl-op-5',
      summary: 'Batch restart queued',
    });
    releaseSitlImage.mockResolvedValue({
      operation_id: 'sitl-op-6',
      summary: 'SITL image save queued',
    });
  });

  test('renders inventory with collapsed instance details by default', async () => {
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    expect(await screen.findByText('SITL Control')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Simulators' })).toBeInTheDocument();
    expect(await screen.findByText('Image ready')).toBeInTheDocument();
    expect(await screen.findByLabelText(/image repository/i)).toHaveValue('mavsdk-drone-show-sitl');
    expect(await screen.findByLabelText(/image tag/i)).toHaveValue('latest');
    expect(await screen.findByText('drone-1')).toBeInTheDocument();
    expect(screen.getByText('Live telemetry')).toBeInTheDocument();
    expect(screen.queryByText('Logs')).not.toBeInTheDocument();
    expect(getSitlControlInstanceLogs).not.toHaveBeenCalled();
    expect(screen.queryByText('Waiting for readiness')).not.toBeInTheDocument();
  });

  test.each([false, true])('links the first-use setup guide when Docker ready is %s', async (dockerReady) => {
    const policy = await getSitlControlPolicy();
    getSitlControlPolicy.mockResolvedValue({ ...policy, docker: { ...policy.docker, daemon_reachable: dockerReady } });
    getSitlControlImages.mockResolvedValue({ images: [] });
    getSitlControlInstances.mockResolvedValue({ instances: [] });
    getSitlControlOperations.mockResolvedValue({ operations: [] });
    render(<SitlControlPage />, { wrapper: MemoryRouter });
    expect(await screen.findByText(dockerReady ? 'Simulator image needed' : 'Docker unavailable')).toBeInTheDocument();
    expect(screen.getByText(dockerReady ? 'No local simulators running' : 'Local inventory unavailable')).toBeVisible();
    expect(Boolean(screen.queryByLabelText('Simulator status'))).toBe(dockerReady);
    const guide = screen.getByRole('link', { name: 'Setup guide' });
    expect(guide).toHaveAttribute('href', expect.stringContaining('docs/guides/sitl-control.md'));
    expect(screen.getByRole('button', { name: 'Add aircraft' })).toBeDisabled();
  });

  test('accepts a loaded image when the station uses one of its other tags', async () => {
    const { images } = await getSitlControlImages();
    getSitlControlImages.mockResolvedValue({
      images: [{ ...images[0], primary_tag: 'mavsdk-drone-show-sitl:v5' }],
    });
    render(<SitlControlPage />, { wrapper: MemoryRouter });
    expect(await screen.findByRole('button', { name: 'Add aircraft' })).toBeEnabled();
  });

  test('toggles instance detail open and closed and loads logs only when selected', async () => {
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    const row = await screen.findByRole('button', { name: /drone-1/i });
    fireEvent.click(row);

    await waitFor(() => {
      expect(getSitlControlInstanceLogs).toHaveBeenCalledWith('drone-1', { tail: 200 });
    });
    const detailPanel = await screen.findByText('Logs');
    expect(detailPanel).toBeInTheDocument();
    expect(screen.getByText(/^Git sync$/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /drone-1/i }));

    await waitFor(() => {
      expect(screen.queryByText('Logs')).not.toBeInTheDocument();
    });
  });

  test('adds the visible quantity directly and keeps destructive reconcile behind confirmation', async () => {
    getSitlControlOperation.mockImplementation(async id => ({
      operation_id: id, operation_type: 'reconcile_fleet', status: 'succeeded',
      summary: 'Fleet ready', detail: '', affected_instances: [], log_lines: [],
    }));
    getSitlControlOperations.mockResolvedValue({
      operations: [{ operation_id: 'sitl-op-2', operation_type: 'reconcile_fleet',
        status: 'succeeded', summary: 'Fleet ready', affected_instances: [], log_lines: [] }],
    });
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    expect(await screen.findByRole('button', { name: /^reconcile$/i })).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/desired instances/i), { target: { value: '4' } });
    fireEvent.click(screen.getByRole('button', { name: /^reconcile$/i }));
    const reconcileDialog = await screen.findByRole('dialog');
    fireEvent.click(within(reconcileDialog).getByRole('button', { name: /^reconcile$/i }));

    await waitFor(() => {
      expect(reconcileSitlFleet).toHaveBeenCalledWith(expect.objectContaining({ target_count: 4 }));
    });

    expect(await screen.findByRole('spinbutton', { name: 'Simulators to add' })).toHaveValue(1);
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Simulators to add' }), { target: { value: '3' } });
    await waitFor(() => expect(screen.getByRole('button', { name: /^add aircraft$/i })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: /^add aircraft$/i }));

    await waitFor(() => {
      expect(createSitlInstance).toHaveBeenCalledWith(expect.objectContaining({
        count: 3,
        image_ref: 'mavsdk-drone-show-sitl:latest',
      }));
    });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(reconcileSitlFleet).toHaveBeenCalledTimes(1);
  });

  test('operations remain collapsed until opened explicitly', async () => {
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    expect(await screen.findByText('Operations')).toBeInTheDocument();
    expect(screen.queryByText('Waiting for readiness')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /operations/i }));

    expect(await screen.findByText('Reconciling SITL fleet')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /reconciling sitl fleet/i }));

    await waitFor(() => expect(getSitlControlOperation).toHaveBeenCalledWith('sitl-op-1'));
    expect(await screen.findByText('Waiting for readiness')).toBeInTheDocument();
  });

  test('uses the station startup policy and retains an explicit override', async () => {
    const policy = await getSitlControlPolicy();
    getSitlControlPolicy.mockResolvedValue({
      ...policy,
      defaults: { ...policy.defaults, default_git_sync: false, default_requirements_sync: false },
    });
    render(<SitlControlPage />, { wrapper: MemoryRouter });
    const gitSync = await screen.findByRole('checkbox', { name: 'Git sync on boot', hidden: true });
    const requirementsSync = screen.getByRole('checkbox', { name: 'Requirements sync on boot', hidden: true });
    expect(gitSync).not.toBeChecked();
    expect(requirementsSync).not.toBeChecked();
    fireEvent.click(gitSync);
    fireEvent.click(screen.getByRole('button', { name: 'Add aircraft' }));
    await waitFor(() => expect(createSitlInstance).toHaveBeenCalledWith(expect.objectContaining({
      count: 1,
      git_sync_enabled: true,
      requirements_sync_enabled: false,
    })));
  });

  test('host resources stay collapsed until opened explicitly', async () => {
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    expect(await screen.findByRole('button', { name: /host/i })).toBeInTheDocument();
    expect(screen.queryByText('Docker API')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /host/i }));

    expect(await screen.findByText('Docker API')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /open panel/i })).toHaveAttribute('href', 'http://localhost:9000');
  });

  test('image save flow stays inside Images and uses explicit confirmation', async () => {
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    fireEvent.click(await screen.findByRole('button', { name: /images/i }));
    fireEvent.click(screen.getByRole('button', { name: /save image/i }));

    expect(await screen.findByText(/source mavsdk-drone-show-sitl:latest/i)).toBeVisible();
    expect(screen.getByLabelText(/source image repository/i)).toHaveValue('mavsdk-drone-show-sitl');
    const outputTagInput = screen.getByRole('textbox', { name: /output docker tag/i });
    await waitFor(() => {
      expect(outputTagInput).toHaveValue(GIT_COMMIT);
    });
    expect(screen.getByLabelText(/export archive/i)).not.toBeChecked();
    expect(screen.getByLabelText(/compress/i)).not.toBeChecked();
    fireEvent.change(outputTagInput, { target: { value: 'release-demo' } });
    fireEvent.click(screen.getAllByRole('button', { name: /^save image$/i }).slice(-1)[0]);

    const saveDialog = await screen.findByRole('dialog');
    fireEvent.click(within(saveDialog).getByRole('button', { name: /^save image$/i }));

    await waitFor(() => {
      expect(releaseSitlImage).toHaveBeenCalledWith(expect.objectContaining({
        image_repo: 'mavsdk-drone-show-sitl',
        version_tag: 'release-demo',
        tag_latest: true,
        tag_commit: true,
        export_archive: false,
        compress_archive: false,
      }));
    });
  });

  test('selects visible simulators explicitly and preserves scope while filtering', async () => {
    render(<SitlControlPage />, { wrapper: MemoryRouter });

    expect(await screen.findByRole('heading', { name: 'Simulators' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Restart selected simulators' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all visible simulators' }));
    expect(screen.getByRole('checkbox', { name: 'Select drone-1' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Select drone-2' })).toBeChecked();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select drone-1' }));
    expect(screen.getByRole('checkbox', { name: 'Select all visible simulators' })).toBePartiallyChecked();
    fireEvent.click(screen.getByRole('button', { name: 'Clear simulator selection' }));
    expect(screen.getByRole('checkbox', { name: 'Select drone-2' })).not.toBeChecked();
    fireEvent.change(screen.getByLabelText(/search sitl instances/i), { target: { value: 'drone-2' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all visible simulators' }));
    fireEvent.change(screen.getByLabelText(/search sitl instances/i), { target: { value: 'drone-1' } });
    expect(screen.getByText('1 selected · 1 hidden')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Restart selected simulators' }));
    const batchDialog = await screen.findByRole('dialog');
    fireEvent.click(within(batchDialog).getByRole('button', { name: /^restart$/i }));

    await waitFor(() => {
      expect(runSitlInstanceAction).toHaveBeenCalledWith({
        action: 'restart',
        instance_names: ['drone-2'],
        expected_container_ids: { 'drone-2': 'container-two' },
      });
    });
  });

  test('cleanup-only mode keeps local removal available while hiding full SITL lifecycle sections', async () => {
    getSitlControlPolicy.mockResolvedValue({
      sim_mode: false,
      read_only: false,
      defaults: {
        default_image: 'mavsdk-drone-show-sitl:latest',
        default_network_name: 'drone-network',
        default_git_sync: true,
        default_requirements_sync: true,
      },
      features: {
        lifecycle_mutations: false,
        cleanup_removals: true,
        bulk_actions: true,
        image_release: false,
      },
      docker: {
        daemon_reachable: true,
        server_version: '28.0.0',
        socket_path: '/var/run/docker.sock',
      },
    });

    render(<SitlControlPage />, { wrapper: MemoryRouter });

    expect(await screen.findByText('Cleanup only')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Fleet' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^reconcile$/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /save image/i })).not.toBeInTheDocument();

    fireEvent.click(await screen.findByRole('button', { name: /drone-1/i }));

    const restartButton = await screen.findByRole('button', { name: /^restart$/i });
    const removeButton = await screen.findByRole('button', { name: /^remove$/i });
    expect(restartButton).toBeDisabled();
    expect(removeButton).toBeEnabled();

    expect(screen.queryByRole('button', { name: 'Restart selected simulators' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Remove selected simulators' })).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select drone-1' }));
    expect(screen.getByRole('button', { name: 'Remove selected simulators' })).toBeEnabled();
  });
});
