import {
  buildFleetOpsViewModel,
  buildGitHubDocsUrl,
  classifyNodePresence,
  classifyGitSyncRuntime,
  classifyMavlinkRuntime,
  classifyConnectivityRuntime,
  compactHash,
} from './fleetOpsViewModel';

describe('fleetOpsViewModel', () => {
  test('builds fleet rows and compliance counters from git status and heartbeat payloads', () => {
    const gitPayload = {
      gcs_status: {
        branch: 'main',
        commit: 'abcdef123456',
        remote_url: 'git@github.com:demo/customer-mds.git',
      },
      git_status: {
        1: {
          pos_id: 1,
          hw_id: '1',
          ip: '198.51.100.11',
          branch: 'main',
          commit: 'abcdef123456',
          in_sync_with_gcs: true,
          repo_access_mode: 'https_token_file',
          git_auth_health_status: 'healthy',
          git_auth_health_summary: 'HTTPS token-file access is configured and readable.',
          mavlink_runtime: {
            management_mode: 'fleet-merge',
            ref: 'v3.0.10',
            router_service_status: 'active',
            dashboard_service_status: 'active',
            dashboard_access_mode: 'local_only',
            desired_config_hash: 'abcdef1234567890abcdef',
            applied_config_hash: 'abcdef1234567890abcdef',
            config_hash_match: true,
          },
          connectivity_runtime: {
            backend: 'none',
            service_status: 'unknown',
            mode: 'observe',
            profile_present: false,
          },
        },
        2: {
          pos_id: 2,
          hw_id: '2',
          ip: '198.51.100.12',
          branch: 'main',
          commit: '1111111',
          in_sync_with_gcs: false,
          repo_access_mode: 'ssh_key',
          git_auth_health_status: 'warning',
          git_auth_health_summary: 'SSH key is missing.',
        },
      },
    };
    const heartbeatPayload = {
      heartbeats: [
        { pos_id: 1, hw_id: '1', ip: '198.51.100.11', online: true, runtime_mode: 'real' },
        { pos_id: 2, hw_id: '2', ip: '198.51.100.12', online: false, runtime_mode: 'real' },
      ],
    };

    const viewModel = buildFleetOpsViewModel(gitPayload, heartbeatPayload);

    expect(viewModel.rows).toHaveLength(2);
    expect(viewModel.summary).toMatchObject({
      total: 2,
      online: 1,
      stale: 0,
      offline: 1,
      synced: 1,
      authHealthy: 1,
      mavlinkHealthy: 1,
      connectivityNotApplicable: 1,
      sidecarAttention: 0,
      nodeSyncRuntimeAttention: 0,
      needsAttention: 1,
    });
    expect(viewModel.rows[0]).toMatchObject({
      posId: '1',
      runtimeModeLabel: 'REAL',
      accessLabel: 'HTTPS token',
      needsAttention: false,
    });
    expect(viewModel.docs.fleetOps).toBe('https://github.com/demo/customer-mds/blob/main/docs/guides/fleet-ops.md');
    expect(viewModel.rows[1]).toMatchObject({
      posId: '2',
      needsAttention: true,
      hasMaintenanceDrift: false,
      sync: expect.objectContaining({ state: 'drifted' }),
      auth: expect.objectContaining({ tone: 'warning' }),
    });
  });

  test('marks mavlink-anywhere as not applicable for SITL nodes', () => {
    expect(classifyMavlinkRuntime({ router_service_status: 'active' }, 'sitl')).toMatchObject({
      state: 'not_applicable',
      tone: 'muted',
    });
  });

  test('marks fleet-managed sidecar hash drift as operator attention', () => {
    expect(classifyMavlinkRuntime({
      management_mode: 'fleet-merge',
      router_service_status: 'active',
      dashboard_enabled: false,
      desired_config_hash: 'ffffffffffffffff',
      applied_config_hash: 'eeeeeeeeeeeeeeee',
      config_hash_match: false,
    }, 'real')).toMatchObject({
      state: 'drifted',
      label: 'Drift',
      tone: 'warning',
    });
  });

  test.each([['active', 'muted'], ['failed', 'danger']])(
    'reports local ownership and preserves a %s router service report',
    (routerServiceStatus, tone) => {
      expect(classifyMavlinkRuntime({
        management_mode: 'local',
        drift_state: 'unmanaged',
        router_service_status: routerServiceStatus,
        config_hash_match: false,
      }, 'real')).toMatchObject({
        state: 'local',
        label: 'Locally managed',
        tone,
        detail: expect.stringContaining(`Router ${routerServiceStatus}`),
      });
    },
  );

  test('marks node-local git sync runtime warnings as operator attention', () => {
    expect(classifyGitSyncRuntime({
      status: 'success',
      summary: 'Git synchronization completed successfully; unit update requires installer refresh.',
      service_reload_status: 'warning',
      deferred_unit_actions: ['git_sync_mds.service:manual_unit_update_required'],
      mavsdk_runtime_status: 'present',
      mavlink_runtime_reconcile_status: 'success',
      connectivity_reconcile_status: 'not_required',
    })).toMatchObject({
      state: 'attention',
      label: 'Attention',
      tone: 'warning',
    });
  });

  test('does not treat not-required runtime steps as warnings', () => {
    expect(classifyGitSyncRuntime({
      status: 'success',
      summary: 'Git synchronization completed successfully.',
      service_reload_status: 'not_required',
      mavsdk_runtime_status: 'provisioned',
      mavlink_runtime_reconcile_status: 'success',
      connectivity_reconcile_status: 'not_required',
    })).toMatchObject({
      state: 'healthy',
      tone: 'good',
    });
  });

  test('does not treat SITL systemd reconcile skip as operator attention', () => {
    expect(classifyGitSyncRuntime({
      status: 'success',
      summary: 'Git synchronization completed successfully.',
      service_reload_status: 'skipped',
      service_reload_message: 'Systemd unit reconcile skipped for this runtime.',
      mavsdk_runtime_status: 'present',
      mavlink_runtime_reconcile_status: 'not_required',
      connectivity_reconcile_status: 'not_required',
    })).toMatchObject({
      state: 'healthy',
      tone: 'good',
    });
  });

  test('does not treat unknown-only git sync runtime state as attention', () => {
    expect(classifyGitSyncRuntime({
      status: 'unknown',
      summary: 'No node-local git sync runtime state has been recorded yet.',
      mavsdk_runtime_status: 'unknown',
      mavlink_runtime_reconcile_status: 'unknown',
      connectivity_reconcile_status: 'unknown',
    })).toMatchObject({
      state: 'unknown',
      tone: 'muted',
    });
  });

  test('a completed unit update is healthy while a failed update needs attention', () => {
    const completed = { status: 'success', service_reload_status: 'updated',
      mavsdk_runtime_status: 'provisioned', mavlink_runtime_reconcile_status: 'not_required',
      connectivity_reconcile_status: 'not_required', deferred_unit_actions: ['led_indicator.service:next_boot'] };
    expect(classifyGitSyncRuntime(completed)).toMatchObject({ state: 'healthy', tone: 'good' });
    expect(classifyGitSyncRuntime({ ...completed, service_reload_status: 'failed' }))
      .toMatchObject({ state: 'attention', tone: 'danger' });
  });

  test.each([[null, 'unknown', 'muted'], [false, 'profile_missing', 'warning'], [true, 'healthy', 'good']])(
    'keeps unverified Wi-Fi profile presence %s distinct from absence', (profile, state, tone) => {
      expect(classifyConnectivityRuntime({ backend: 'smart-wifi-manager', service_status: 'active',
        mode: 'fleet-merge', profile_present: profile }, 'real')).toMatchObject({ state, tone });
    });

  test('marks mavsdk runtime repair warnings as operator attention', () => {
    expect(classifyGitSyncRuntime({
      status: 'success',
      summary: 'Git synchronization completed successfully.',
      service_reload_status: 'not_required',
      mavsdk_runtime_status: 'warning',
      mavlink_runtime_reconcile_status: 'success',
      connectivity_reconcile_status: 'not_required',
    })).toMatchObject({
      state: 'attention',
      label: 'Attention',
      tone: 'warning',
    });
  });

  test('compacts sidecar hashes for fleet display', () => {
    expect(compactHash('abcdef1234567890')).toBe('abcdef123456');
    expect(compactHash('')).toBe('unknown');
  });

  test('builds safe GitHub docs URLs only from normal GitHub remotes', () => {
    expect(buildGitHubDocsUrl('https://github.com/demo/customer-mds.git', 'main', '/docs/guides/fleet-ops.md'))
      .toBe('https://github.com/demo/customer-mds/blob/main/docs/guides/fleet-ops.md');
    expect(buildGitHubDocsUrl('git@github.com:demo/customer-mds.git', 'main', 'docs/guides/fleet-ops.md'))
      .toBe('https://github.com/demo/customer-mds/blob/main/docs/guides/fleet-ops.md');
    expect(buildGitHubDocsUrl('https://token@github.com/demo/customer-mds.git', 'main', 'docs/guides/fleet-ops.md'))
      .toBeNull();
  });

  test('separates never-seen, recent-loss, stale, and offline node presence', () => {
    expect(classifyNodePresence(null, 100000)).toMatchObject({
      state: 'never_seen',
      tone: 'muted',
    });
    expect(classifyNodePresence({ online: false, runtime_mode: 'real', last_heartbeat: 90000 }, 100000)).toMatchObject({
      state: 'recently_lost',
      tone: 'warning',
    });
    expect(classifyNodePresence({ online: false, runtime_mode: 'real', last_heartbeat: 50000 }, 100000)).toMatchObject({
      state: 'stale',
      tone: 'warning',
    });
    expect(classifyNodePresence({ online: false, runtime_mode: 'real', last_heartbeat: 1000 }, 100000)).toMatchObject({
      state: 'offline',
      tone: 'danger',
    });
  });

  test('uses canonical backend presence snapshots when available', () => {
    expect(classifyNodePresence({
      online: false,
      presence_state: 'stale',
      presence: {
        state: 'stale',
        source: 'heartbeat',
        age_sec: 44.2,
        detail: 'Link stale for 44.2s.',
      },
    }, 100000)).toMatchObject({
      state: 'stale',
      label: 'Stale',
      tone: 'warning',
      source: 'heartbeat',
    });
  });
});

test('hardware IDs stay separate from overlapping position IDs', () => {
  const git = { gcs_status: { commit: 'abc1234' }, git_status: {
    1: { hw_id: '1', pos_id: 2, commit: 'unknown', status: 'unknown' },
    2: { hw_id: '2', pos_id: 1, commit: 'abc1234', status: 'clean' },
  } };
  const fleet = buildFleetOpsViewModel(git, { heartbeats: [
    { hw_id: '1', pos_id: 2, online: true }, { hw_id: '2', pos_id: 1, online: false },
  ] });
  expect(fleet.rows.find(row => row.hwId === '1')).toMatchObject({ online: true, needsAttention: true, sync: { state: 'unknown' } });
  expect(fleet.rows.find(row => row.hwId === '2')).toMatchObject({ online: false, sync: { state: 'synced' } });
});

test.each([
  ['not_required', 'muted', false],
  ['unknown', 'warning', true],
  ['warning', 'warning', true],
  ['error', 'danger', true],
])('synced simulator reports Git auth %s without masking other health signals', (status, tone, needsAttention) => {
  const view = buildFleetOpsViewModel({
    gcs_status: { commit: 'abcdef123456' },
    git_status: {
      1: { commit: 'abcdef123456', status: 'synced', in_sync_with_gcs: true, git_auth_health_status: status },
    },
  }, { heartbeats: [{ hw_id: '1', online: true, runtime_mode: 'sitl', presence: { state: 'live' } }] });
  expect(view.rows[0]).toMatchObject({ auth: { tone }, needsAttention });
  expect(view.summary.needsAttention).toBe(Number(needsAttention));
});

test('Wi-Fi service status does not infer a station baseline from an optional aircraft source', () => {
  const reported = { backend: 'smart-wifi-manager', mode: 'fleet-merge', service_status: 'active',
    profile_source: 'no-node-profile', profile_present: false, config_hash_match: true };
  for (const mode of ['fleet-merge', 'fleet-strict', 'observe']) {
    const active = classifyConnectivityRuntime({ ...reported, mode }, 'real');
    expect(active).toMatchObject({ label: 'Active', tone: 'good' });
    expect(active.detail).not.toMatch(/missing|add an approved|matches the fleet/i);
  }
  expect(classifyConnectivityRuntime({ ...reported, config_hash_match: false }, 'real'))
    .toMatchObject({ state: 'drifted', tone: 'warning' });
  expect(classifyConnectivityRuntime({ ...reported, service_status: 'failed', config_hash_match: false }, 'real'))
    .toMatchObject({ state: 'failed', tone: 'danger' });
  expect(classifyConnectivityRuntime({ ...reported, profile_source: 'missing' }, 'real'))
    .toMatchObject({ state: 'profile_missing', tone: 'warning' });
});
