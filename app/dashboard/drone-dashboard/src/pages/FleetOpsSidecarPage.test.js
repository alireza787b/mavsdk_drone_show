import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import FleetOpsSidecarPage, { MAVLINK_SIDECAR_CONFIG, SMART_WIFI_SIDECAR_CONFIG } from './FleetOpsSidecarPage';
import {
  applyFleetSidecarReconcileResponse,
  dryRunFleetSidecarReconcileResponse,
  getFleetSidecarResponse,
  promoteFleetSidecarDraftResponse,
} from '../services/gcsApiService';

jest.mock('../services/gcsApiService', () => ({
  applyFleetSidecarPolicyResponse: jest.fn(),
  applyFleetSidecarReconcileResponse: jest.fn(),
  dryRunFleetSidecarPolicyResponse: jest.fn(),
  dryRunFleetSidecarReconcileResponse: jest.fn(),
  getFleetSidecarResponse: jest.fn(),
  promoteFleetSidecarDraftResponse: jest.fn(),
  reviewFleetSidecarBaselineResponse: jest.fn(),
  saveFleetSidecarBaselineResponse: jest.fn(),
}));

const wifiTable = {
  schema: 'mds.sidecar_profile.v1',
  sidecar: 'smart-wifi-manager',
  baseline: {
    present: true,
    path: 'fleet-sidecars/smart-wifi-manager.json',
    hash: 'abcdef1234567890',
    hash_semantics: 'sha256:canonical-sanitized-payload:12',
    profile_count: 1,
    profiles: [
      {
        id: 'field-primary',
        ssid: 'Demo Field',
        priority: 100,
        secret_status: 'stored',
      },
    ],
  },
  rows: [
    {
      hw_id: '1',
      pos_id: 1,
      ip: '198.51.100.11',
      presence: { state: 'online', age_seconds: 1 },
      service_state: 'active',
      installed_ref: 'v2.2.4',
      requested_ref: 'v2.2.4',
      dashboard_version: 'v2.1.11',
      mode: 'fleet-merge',
      station_policy_mode: 'fleet-merge',
      reported_policy_mode: 'observe',
      profile_source: 'node-local',
      desired_hash: 'abcdef1234567890',
      local_hash: 'abcdef1234567890',
      drift_state: 'local_extra',
      profile_count: 2,
      dashboard: { url: 'http://198.51.100.11:9080/' },
      profile_summary: {
        network_count: 2,
        profiles: [
          { id: 'field-primary', ssid: 'Demo Field Local', priority: 100, secret_status: 'stored' },
          { id: 'field-recovery', ssid: 'Demo Recovery', priority: 20, secret_status: 'external file' },
        ],
      },
      profiles: [
        { id: 'field-primary', ssid: 'Demo Field Local', priority: 100, secret_status: 'stored' },
        { id: 'field-recovery', ssid: 'Demo Recovery', priority: 20, secret_status: 'external file' },
      ],
      last_apply_result: 'local_extra',
    },
    {
      hw_id: '2',
      pos_id: 2,
      ip: '198.51.100.12',
      presence: { state: 'offline', age_seconds: 500 },
      service_state: 'unreachable',
      installed_ref: null,
      mode: 'fleet-merge',
      profile_source: null,
      desired_hash: 'abcdef1234567890',
      local_hash: null,
      drift_state: 'unreachable',
      profile_count: 0,
      dashboard: {},
      last_apply_result: null,
    },
  ],
};

const mavlinkTable = {
  schema: 'mds.sidecar_profile.v1',
  sidecar: 'mavlink-anywhere',
  baseline: {
    present: true,
    path: 'fleet-sidecars/mavlink-anywhere.json',
    hash: 'fedcba9876543210',
    hash_semantics: 'sha256:canonical-sanitized-payload:12',
    profile_count: 1,
    endpoints: [
      {
        name: 'gcs_ops',
        type: 'UdpEndpoint',
        mode: 'normal',
        address: '192.0.2.10',
        port: 24550,
        category: 'gcs',
        enabled: true,
      },
    ],
  },
  rows: [
    {
      hw_id: '1',
      pos_id: 1,
      ip: '198.51.100.11',
      presence: { state: 'online', age_seconds: 1 },
      service_state: 'active',
      installed_ref: 'v3.0.10',
      mode: 'local',
      profile_source: 'node-overlay',
      desired_hash: null,
      applied_hash: 'routehash123456',
      local_hash: 'routehash123456',
      drift_state: 'unmanaged',
      profile_count: 1,
      dashboard: { url: 'http://198.51.100.11:9070/' },
      profile_summary: {
        source_count: 1,
        endpoint_count: 1,
        sources: [
          { name: 'px4', type: 'UartEndpoint', device: '/dev/ttyS0', baud: 921600, role: 'source', mode: 'normal' },
        ],
        endpoints: [
          { name: 'gcs_vpn', type: 'UdpEndpoint', mode: 'normal', address: '192.0.2.11', port: 24550, category: 'gcs' },
        ],
      },
      sources: [
        { name: 'px4', type: 'UartEndpoint', device: '/dev/ttyS0', baud: 921600, role: 'source', mode: 'normal' },
      ],
      endpoints: [
        { name: 'gcs_vpn', type: 'UdpEndpoint', mode: 'normal', address: '192.0.2.11', port: 24550, category: 'gcs' },
      ],
      last_apply_result: 'unmanaged',
    },
  ],
};

describe('FleetOpsSidecarPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.sessionStorage.clear();
    getFleetSidecarResponse.mockResolvedValue({ data: wifiTable });
  });

  test('renders redacted baseline and disables unreachable nodes by default', async () => {
    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    expect(await screen.findByRole('heading', { name: /wi-fi networks/i })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /sidecar profile guide/i })).toHaveAttribute(
      'href',
      expect.stringContaining('docs/features/fleet-sidecar-profiles.md'),
    );
    expect(await screen.findByLabelText(/select P2\|H2/i)).toBeDisabled();
    expect(screen.queryByRole('button', {name: /review mode/i})).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /fleet settings/i }));

    expect(screen.getByRole('dialog', { name: /saved wi-fi networks/i })).toBeInTheDocument();
    expect(screen.getByText('Demo Field')).toBeInTheDocument();
    expect(screen.getByText('password stored')).toBeInTheDocument();
    const disclosure = screen.getByText('Technical details');
    expect(screen.getByText('Reference hash')).not.toBeVisible();
    fireEvent.click(disclosure);
    expect(screen.getByText('Reference hash')).toBeVisible();
    expect(screen.queryByText(/redacted-demo-value/i)).not.toBeInTheDocument();
  });

  test('an online aircraft can report a failed or local-only manager', async () => {
    getFleetSidecarResponse.mockResolvedValue({data: { ...wifiTable, rows: [{
      ...wifiTable.rows[0], service_state: 'failed', dashboard: { access_mode: 'local_only', port: 9080 },
    }] }});
    render(<FleetOpsSidecarPage />);
    expect(await screen.findByText('Manager failed')).toBeVisible();
    expect(screen.getByText('Local only')).toBeVisible();
    expect(screen.queryByRole('link', {name: /Wi-Fi Manager dashboard/i})).toBeNull();
  });

  test('node detail dialog shows sanitized local and fleet Wi-Fi profile detail', async () => {
    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    await screen.findByRole('heading', { name: /wi-fi networks/i });
    const driftButtons = await screen.findAllByRole('button', { name: /Local additions/i });
    fireEvent.click(driftButtons[0]);

    expect(screen.getByRole('dialog', { name: /aircraft wi-fi: P1\|H1/i })).toBeInTheDocument();
    fireEvent.click(screen.getByText('Technical details'));
    expect(screen.getByText('Pos ID')).toBeInTheDocument();
    expect(screen.getByText('HW ID')).toBeInTheDocument();
    const details = within(screen.getByRole('dialog'));
    expect(details.getByText('v2.1.11')).toBeInTheDocument();
    expect(details.getByText('v2.2.4')).toBeInTheDocument();
    expect(details.getByText('Station policy')).toBeInTheDocument();
    expect(details.getByText('Keep aircraft additions')).toBeInTheDocument();
    expect(details.getByText('Last companion report')).toBeInTheDocument();
    expect(details.getByText('View only')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: /open P1\|H1 wi-fi manager dashboard/i })[0]).toHaveAttribute(
      'href',
      'http://198.51.100.11:9080/'
    );
    expect(screen.getByText('Aircraft differences')).toBeInTheDocument();
    expect(screen.getByText('Saved Wi-Fi networks')).toBeInTheDocument();
    expect(screen.getByText('Demo Field Local')).toBeInTheDocument();
    expect(screen.getByText('Demo Recovery')).toBeInTheDocument();
    expect(screen.getAllByText('Demo Field').length).toBeGreaterThan(0);
    expect(screen.getByText('password external file')).toBeInTheDocument();
    expect(screen.queryByText(/redacted-demo-value/i)).not.toBeInTheDocument();
  });

  test('node Wi-Fi differences hide profiles that match the baseline fields', async () => {
    getFleetSidecarResponse.mockResolvedValue({
      data: {
        ...wifiTable,
        rows: [
          {
            ...wifiTable.rows[0],
            drift_state: 'in_sync',
            profile_count: 1,
            profiles: [
              {
                id: 'field-primary',
                ssid: 'Demo Field',
                priority: '100',
                secret_status: 'stored',
                source: 'node-runtime',
                last_connected_at: 'redacted',
              },
            ],
            profile_summary: {
              profiles: [
                {
                  id: 'field-primary',
                  ssid: 'Demo Field',
                  priority: '100',
                  secret_status: 'stored',
                  source: 'node-runtime',
                  last_connected_at: 'redacted',
                },
              ],
            },
          },
        ],
      },
    });

    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    await screen.findByRole('heading', { name: /wi-fi networks/i });
    fireEvent.click(await screen.findByRole('button', { name: /view P1\|H1 profile details/i }));

    expect(screen.getByText('Aircraft differences')).toBeInTheDocument();
    expect(screen.getByText('0 profiles')).toBeInTheDocument();
    expect(screen.getByText('No differences reported.')).toBeInTheDocument();
    expect(screen.getByText('Saved Wi-Fi networks')).toBeInTheDocument();
    expect(screen.getByText('Demo Field')).toBeInTheDocument();
  });

  test('MAVLink detail dialog shows node sources, node endpoints, and fleet endpoints', async () => {
    getFleetSidecarResponse.mockResolvedValue({ data: mavlinkTable });

    render(<FleetOpsSidecarPage config={MAVLINK_SIDECAR_CONFIG} />);

    await screen.findByRole('heading', { name: /mavlink connections/i });
    expect(await screen.findByRole('link', { name: /open P1\|H1 mavlink anywhere dashboard/i })).toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: /view P1\|H1 profile details/i }));

    expect(screen.getByRole('dialog', { name: /aircraft mavlink: P1\|H1/i })).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: /open P1\|H1 mavlink anywhere dashboard/i })[0]).toHaveAttribute(
      'href',
      'http://198.51.100.11:9070/'
    );
    expect(screen.getByText('Aircraft differences')).toBeInTheDocument();
    expect(screen.getByText('Saved MAVLink connections')).toBeInTheDocument();
    expect(screen.getByText('Inputs on aircraft')).toBeInTheDocument();
    expect(screen.getByText('px4')).toBeInTheDocument();
    expect(screen.getByText('/dev/ttyS0 @ 921600')).toBeInTheDocument();
    expect(screen.getByText('gcs_vpn')).toBeInTheDocument();
    expect(screen.getByText('gcs_ops')).toBeInTheDocument();
  });

  test('MAVLink keeps unobserved connections separate from a known zero and dashboard launch access', async () => {
    const empty = { ...mavlinkTable.rows[0], endpoints: [], sources: [] };
    getFleetSidecarResponse.mockResolvedValue({ data: {
      ...mavlinkTable,
      rows: [mavlinkTable.rows[0], {
        ...empty, hw_id: '4', pos_id: 4, profile_count: null,
        profile_summary: { endpoint_count: null, source_count: null },
        dashboard: { access_mode: 'local_only', url: null },
      }, {
        ...empty, hw_id: '5', pos_id: 5, profile_count: 0,
        profile_summary: { endpoint_count: 0, source_count: 0 },
        dashboard: { access_mode: 'disabled', url: null },
      }, {
        ...empty, hw_id: '6', pos_id: 6, profile_count: 0,
        profile_summary: { endpoint_count: null, source_count: null },
        dashboard: { access_mode: 'direct', url: null },
      }],
    } });

    render(<FleetOpsSidecarPage config={MAVLINK_SIDECAR_CONFIG} />);

    await screen.findByText('P4|H4');
    const row = (id) => within(screen.getByRole('row', { name: new RegExp(`P${id}\\|H${id}`) }));
    expect(row(1).getByText('1 out · 1 in')).toBeVisible();
    expect(row(4).getByText('Unknown')).toBeVisible();
    expect(screen.getByRole('columnheader', { name: 'Dashboard' })).toBeVisible();
    expect(row(4).getByText('Local only')).toBeVisible();
    expect(row(5).getByText('0')).toBeVisible();
    expect(row(5).getByText('Disabled')).toBeVisible();
    expect(row(6).getByText('Unknown')).toBeVisible();
    expect(row(6).getByText('No link')).toBeVisible();

    fireEvent.click(row(4).getByRole('button', { name: /view P4\|H4 profile details/i }));
    const detail = within(screen.getByRole('dialog', { name: /aircraft mavlink: P4\|H4/i }));
    expect(detail.getByText('Aircraft connections unavailable.')).toBeVisible();
    expect(detail.queryByText('No differences reported.')).toBeNull();
    expect(detail.getByText('gcs_ops')).toBeVisible();
    expect(promoteFleetSidecarDraftResponse).not.toHaveBeenCalled();
  });

  test.each([
    [{ ok: true, result: { managed_profile: true, applied: true } }, 'Saved on aircraft'],
    [{ ok: false, outcome: 'rolled_back', error: 'Previous Wi-Fi connection restored.' }, 'Wi-Fi restored'],
    [{ ok: false, outcome: 'unknown', error: 'Refresh the aircraft profile before retrying.' }, 'Unconfirmed'],
  ])('requires preview approval and shows %j as %s', async (outcome, label) => {
    dryRunFleetSidecarReconcileResponse.mockResolvedValue({
      data: {
        schema: 'mds.sidecar_profile.v1',
        job_id: 'dryrun-1',
        kind: 'reconcile-dry-run',
        sidecar: 'smart-wifi-manager',
        mode: 'fleet-merge',
        node_ids: ['1'],
        baseline_hash: 'abcdef123456',
        confirmation_token: 'confirm-token',
        results: {
          1: { ok: true, result: { dry_run_id: 'node-dryrun-1' } },
        },
      },
    });
    let finishApply;
    applyFleetSidecarReconcileResponse.mockImplementationOnce(() => new Promise(resolve => { finishApply = resolve; }));
    const receiptPayload = {
      data: {
        schema: 'mds.sidecar_profile.v1',
        job_id: 'dryrun-1',
        sidecar: 'smart-wifi-manager',
        applied: true,
        results: { 1: outcome },
      },
    };

    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    await screen.findByRole('heading', { name: /wi-fi networks/i });
    fireEvent.click(await screen.findByLabelText(/select P1\|H1/i));
    fireEvent.click(screen.getByRole('button', { name: /review settings/i }));

    await waitFor(() => {
      expect(dryRunFleetSidecarReconcileResponse).toHaveBeenCalledWith(
        'smart-wifi-manager',
        { node_ids: ['1'], mode: 'fleet-merge' }
      );
    });
    expect(await screen.findByRole('dialog', { name: /review settings changes/i })).toBeInTheDocument();

    const applyButton = screen.getByRole('button', { name: /apply settings/i });
    expect(applyButton).toBeDisabled();
    fireEvent.click(screen.getByLabelText(/acknowledge risks/i));
    fireEvent.change(screen.getByLabelText(/type preview confirmation token/i), {
      target: { value: 'confirm-token' },
    });
    expect(applyButton).not.toBeDisabled();
    fireEvent.click(applyButton);
    expect(await screen.findByText('Applying settings…')).toBeVisible();
    expect(applyButton).toBeDisabled();

    await waitFor(() => {
      expect(applyFleetSidecarReconcileResponse).toHaveBeenCalledWith(
        'smart-wifi-manager',
        {
          dry_run_id: 'dryrun-1',
          confirmation: {
            acknowledged_risks: true,
            advanced_strict_ack: false,
            confirmation_token: 'confirm-token',
            operator: 'dashboard',
          },
        }
      );
    });
    finishApply(receiptPayload);
    const receipt = within(await screen.findByRole('dialog', { name: 'Settings results' }));
    expect(receipt.getByText(label)).toBeVisible();
    expect(receipt.queryByText('Confirmation token')).toBeNull();
  });

  test('keeps observe and local modes inspect-only for reconcile', async () => {
    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    await screen.findByRole('heading', { name: /wi-fi networks/i });
    fireEvent.click(await screen.findByLabelText(/select P1\|H1/i));
    fireEvent.change(screen.getByLabelText(/^mode$/i), { target: { value: 'local' } });

    const reconcileButton = screen.getByRole('button', { name: /review settings/i });
    expect(reconcileButton).toBeDisabled();
    expect(reconcileButton).toHaveAttribute('title', expect.stringContaining('Review mode'));
    expect(dryRunFleetSidecarReconcileResponse).not.toHaveBeenCalled();
  });

  test('promote draft requires confirmation and leaves the fleet baseline intact', async () => {
    promoteFleetSidecarDraftResponse.mockResolvedValue({
      data: {
        schema: 'mds.sidecar_profile.v1',
        sidecar: 'smart-wifi-manager',
        node_id: '1',
        mutated_repo_baseline: false,
        draft: {
          summary: {
            hash: 'draft12345678',
            profile_count: 1,
            profiles: [{ id: 'field-primary', ssid: 'Demo Field', secret_status: 'redacted' }],
          },
        },
      },
    });

    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    await screen.findByRole('heading', { name: /wi-fi networks/i });
    fireEvent.click(await screen.findByLabelText(/select P1\|H1/i));
    fireEvent.click(screen.getByRole('button', { name: /copy from aircraft/i }));

    expect(screen.getByRole('dialog', { name: /copy from aircraft/i })).toBeInTheDocument();
    expect(promoteFleetSidecarDraftResponse).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: /generate draft/i }));

    await waitFor(() => {
      expect(promoteFleetSidecarDraftResponse).toHaveBeenCalledWith(
        'smart-wifi-manager',
        { node_id: '1' }
      );
    });
    expect(await screen.findByText('Fleet settings changed')).toBeInTheDocument();
    expect(screen.getByText('no')).toBeInTheDocument();
  });

  test('clearing ops token removes persistent stale browser token values', async () => {
    window.sessionStorage.setItem('fleetOpsMutationToken', 'session-token');
    window.localStorage.setItem('fleetOpsMutationToken', 'stale-token');

    render(<FleetOpsSidecarPage config={SMART_WIFI_SIDECAR_CONFIG} />);

    fireEvent.click(await screen.findByText('Advanced'));
    const tokenInput = await screen.findByLabelText(/fleet ops mutation token/i);
    expect(tokenInput).toHaveValue('session-token');
    fireEvent.change(tokenInput, { target: { value: '' } });

    expect(window.sessionStorage.getItem('fleetOpsMutationToken')).toBeNull();
    expect(window.localStorage.getItem('fleetOpsMutationToken')).toBeNull();
  });
});

test('managed profile copy shows changed networks and keeps a conflicting review open', async () => {
  const current = wifiTable.baseline;
  const proposed = { ...current, profiles: [...current.profiles, { id: 'guest', ssid: 'Training field' }] };
  const api = jest.requireMock('../services/gcsApiService');
  getFleetSidecarResponse.mockResolvedValue({ data: { ...wifiTable, baseline: { ...current, editable: true } } });
  api.reviewFleetSidecarBaselineResponse.mockResolvedValue({ data: { current, proposed, job_id: 'review' } });
  api.saveFleetSidecarBaselineResponse.mockRejectedValue(new Error('Fleet settings changed. Review the profile again.'));
  render(<FleetOpsSidecarPage />);
  fireEvent.click(await screen.findByRole('checkbox', { name: 'Select P1|H1' }));
  fireEvent.click(screen.getByRole('button', { name: 'Copy from aircraft' }));
  fireEvent.click(screen.getByRole('button', { name: 'Generate Draft' }));
  const dialog = await screen.findByRole('dialog', { name: 'Review fleet profile' });
  expect(within(dialog).getByText('Training field')).toBeInTheDocument();
  expect(within(dialog).queryByText('Demo Field')).not.toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save fleet settings' }));
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('Fleet settings changed');
  expect(api.reviewFleetSidecarBaselineResponse).toHaveBeenCalledWith('smart-wifi-manager', { node_id: '1' });
});
