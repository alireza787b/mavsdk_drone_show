import { FIELD_NAMES } from '../constants/fieldMappings';
import { getDroneReadinessModel } from './droneReadiness';

describe('getDroneReadinessModel', () => {
  it('shows clear MDS observations when current telemetry has no flags', () => {
    const drone = {
      [FIELD_NAMES.IS_READY_TO_ARM]: true,
      [FIELD_NAMES.READINESS_STATUS]: 'ready',
      [FIELD_NAMES.PREFLIGHT_LAST_UPDATE]: Date.now(),
      [FIELD_NAMES.PREFLIGHT_BLOCKERS]: [],
      [FIELD_NAMES.PREFLIGHT_WARNINGS]: [],
      [FIELD_NAMES.STATUS_MESSAGES]: [],
      [FIELD_NAMES.READINESS_CHECKS]: [],
    };

    const result = getDroneReadinessModel(drone, { level: 'online' });

    expect(result.isReady).toBe(true);
    expect(result.status).toBe('ready');
    expect(result.summary).toBe('No MDS telemetry flags');
  });

  it('clears MDS observations when telemetry is degraded', () => {
    const nowMs = Date.now();
    const drone = {
      [FIELD_NAMES.IS_READY_TO_ARM]: true,
      [FIELD_NAMES.READINESS_STATUS]: 'ready',
      [FIELD_NAMES.READINESS_SUMMARY]: 'Ready to fly',
      [FIELD_NAMES.PREFLIGHT_BLOCKERS]: [],
      [FIELD_NAMES.PREFLIGHT_WARNINGS]: [],
      [FIELD_NAMES.STATUS_MESSAGES]: [],
      [FIELD_NAMES.READINESS_CHECKS]: [],
      [FIELD_NAMES.PREFLIGHT_LAST_UPDATE]: nowMs,
    };

    const result = getDroneReadinessModel(drone, {
      level: 'degraded',
      telemetryAgeSec: 12,
      heartbeatAgeSec: 3,
    });

    expect(result.isReady).toBe(false);
    expect(result.status).toBe('unknown');
    expect(result.summary).toBe('MDS telemetry observations unavailable');
    expect(result.warnings).toHaveLength(0);
  });

  it('keeps recent PX4 status text separate from MDS observations', () => {
    const drone = {
      [FIELD_NAMES.IS_READY_TO_ARM]: true,
      [FIELD_NAMES.READINESS_STATUS]: 'ready',
      [FIELD_NAMES.PREFLIGHT_LAST_UPDATE]: Date.now(),
      [FIELD_NAMES.PREFLIGHT_BLOCKERS]: [],
      [FIELD_NAMES.PREFLIGHT_WARNINGS]: [{
        source: 'px4',
        severity: 'warning',
        message: 'GPS quality is marginal',
        timestamp: Date.now(),
      }],
      [FIELD_NAMES.STATUS_MESSAGES]: [],
      [FIELD_NAMES.READINESS_CHECKS]: [],
    };

    const result = getDroneReadinessModel(drone, { level: 'online' });

    expect(result.isReady).toBe(true);
    expect(result.status).toBe('ready');
    expect(result.warnings).toHaveLength(0);
    expect(result.recentMessages[0].message).toBe('GPS quality is marginal');
  });

  it('falls back to unknown when link is stale and no recent readiness snapshot exists', () => {
    const nowMs = Date.now();
    const drone = {
      [FIELD_NAMES.IS_READY_TO_ARM]: true,
      [FIELD_NAMES.READINESS_STATUS]: 'ready',
      [FIELD_NAMES.READINESS_SUMMARY]: 'Ready to fly',
      [FIELD_NAMES.PREFLIGHT_BLOCKERS]: [],
      [FIELD_NAMES.PREFLIGHT_WARNINGS]: [],
      [FIELD_NAMES.STATUS_MESSAGES]: [],
      [FIELD_NAMES.READINESS_CHECKS]: [],
      [FIELD_NAMES.PREFLIGHT_LAST_UPDATE]: nowMs - 180_000,
    };

    const result = getDroneReadinessModel(drone, {
      level: 'offline',
      telemetryAgeSec: 120,
      heartbeatAgeSec: 140,
    });

    expect(result.isReady).toBe(false);
    expect(result.status).toBe('unknown');
    expect(result.checks).toHaveLength(0);
    expect(result.warnings).toHaveLength(0);
  });
});

test('interprets a legacy unknown vehicle state as an MDS observation', () => {
  const now = Date.now();
  const result = getDroneReadinessModel({
    telemetry_available: true,
    readiness_status: 'warning',
    readiness_summary: 'MAVLink system state UNINIT',
    preflight_last_update: now,
    preflight_warnings: [{ source: 'mds_observation', message: 'MAVLink system state UNINIT', timestamp: now }],
    readiness_checks: [{ id: 'system', detail: 'MAVLink system state UNINIT', ready: false }],
  }, { level: 'online' });
  expect(result.summary).toBe('Flight controller status unknown');
  expect(result.warnings[0].message).toBe('Flight controller status unknown');
  expect(result.checks[0].detail).toBe('Flight controller status unknown');
});
