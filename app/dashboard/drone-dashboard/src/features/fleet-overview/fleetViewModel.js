import { aircraftLabels } from '../../utilities/aircraftName';
import { getDroneReadinessModel, isUnknownFlightControllerObservation, readinessSourceLabel } from '../../utilities/droneReadiness';
import { DRONE_RUNTIME_CLOCK_PROP } from '../../constants/fieldMappings';
import { getDroneRuntimeStatus, getDroneReferenceNowMs } from '../../utilities/droneRuntimeStatus';
import { getBatteryPresentation } from '../../utilities/batteryPresentation';
import { getDroneDisplayIdentity } from '../../utilities/dronePresentation';
import { resolveCommonAltitude } from '../../utilities/telemetryAltitude';
import { px4LandedState } from '../../utilities/px4LandedState';
import { classifyNodeBootStatus } from '../../utilities/fleetOpsViewModel';
import { getFlightModeName, getSystemStatusName } from '../../constants/px4FlightModes';
import { getCommandMetadata } from '../../constants/missionCatalog';
import { getFriendlyMissionName } from '../../utilities/missionUtils';
import { getAircraftAvailability } from './fleetAvailability';
import { uniqueTargetIds } from './targetSelection';
import { px4ArmingVerdict } from '../../utilities/px4Arming';
import { getFleetNetworkStatus } from './fleetNetworkStatus';
import { classifyGitSync } from '../../utilities/fleetOpsViewModel';
import { classifyDataSettings } from '../../utilities/dataSettingsStatus';

const SAMPLE_CURRENT_MS = 10000;
const GPS_LABELS = ['No GPS', 'No fix', '2D fix', '3D fix', 'DGPS', 'RTK float', 'RTK fixed', 'Static', 'PPP'];
const FLIGHT_LABELS = { ON_GROUND: 'Grounded', IN_AIR: 'Airborne', TAKING_OFF: 'Taking off', LANDING: 'Landing' };
function numberOrNull(value) {
  if (typeof value !== 'number' && typeof value !== 'string') return null;
  if (typeof value === 'string' && !value.trim()) return null;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : null;
}

function sampleIsCurrent(drone, prefix, nowMs) {
  const age = numberOrNull(drone[`${prefix}_age_ms`]);
  const timestamp = numberOrNull(drone[`${prefix}_timestamp_ms`]);
  const receivedAt = numberOrNull(drone[DRONE_RUNTIME_CLOCK_PROP]?.receivedAtMs);
  const elapsed = receivedAt === null ? 0 : Math.max(0, nowMs - receivedAt);
  if (age !== null && (age < 0 || age + elapsed > SAMPLE_CURRENT_MS)) return false;
  if (timestamp !== null && (timestamp <= 0 || timestamp > getDroneReferenceNowMs(drone, nowMs) || getDroneReferenceNowMs(drone, nowMs) - timestamp > SAMPLE_CURRENT_MS)) return false;
  return true;
}

/** Pure presentation only. No displayed state grants command admission. */
export function buildAircraftViewModel(drone, nowMs, displayPolicy) {
  if (!Number.isFinite(nowMs)) throw new TypeError('Fleet presentation requires an explicit nowMs clock');
  const [id] = uniqueTargetIds([drone?.hw_id ?? drone?.hw_ID]);
  if (!id) return null;
  const identity = getDroneDisplayIdentity({ ...drone, hw_id: id });
  const runtime = getDroneRuntimeStatus(drone, nowMs);
  const availability = getAircraftAvailability(drone, nowMs, displayPolicy);
  const current = drone.telemetry_available !== false && runtime.level === 'online';
  const boot = classifyNodeBootStatus(drone.node_boot_status, getDroneReferenceNowMs(drone, nowMs));
  const hasTelemetry = runtime.telemetryAgeSec !== null;
  const armed = current && typeof drone.is_armed === 'boolean' ? drone.is_armed : null;
  const phaseTimed = 'landed_state_timestamp_ms' in drone || 'landed_state_age_ms' in drone;
  const phaseObserved = numberOrNull(drone.landed_state_timestamp_ms) > 0 || numberOrNull(drone.landed_state_age_ms) !== null;
  const phaseCurrent = current && (!phaseTimed || (phaseObserved && sampleIsCurrent(drone, 'landed_state', nowMs)));
  const flightState = phaseCurrent ? (FLIGHT_LABELS[px4LandedState(drone.landed_state)] || 'Unknown') : 'Unknown';
  const nativeStatus = current && numberOrNull(drone.heartbeat_timestamp_ms) > 0
    && sampleIsCurrent(drone, 'heartbeat', nowMs) ? numberOrNull(drone.system_status) : null;
  const flightFault = [5, 6, 8].includes(nativeStatus); // MAV_STATE critical, emergency, flight termination.
  const flightCondition = flightFault || ['Airborne', 'Taking off', 'Landing'].includes(flightState) ? {
    status: flightFault ? 'fault' : nativeStatus === 4 ? 'active' : 'unconfirmed',
    label: `${flightFault || nativeStatus === 4 ? `PX4 ${getSystemStatusName(nativeStatus)}` : 'PX4 flight report unavailable'} · ${flightState}`,
  } : null;
  const decodedMode = getFlightModeName(drone.flight_mode);
  const modeKnown = hasTelemetry && !/^(?:Unknown|No Data|Invalid Mode|Auto\.\d+)/.test(decodedMode);
  const missionMetadata = hasTelemetry ? getCommandMetadata(drone.mission) : null;
  const readiness = getDroneReadinessModel(drone, runtime, nowMs);
  const preflight = px4ArmingVerdict(drone, nowMs);
  const battery = getBatteryPresentation(drone);
  const batteryAvailable = battery.remaining !== null || (battery.voltage !== null && battery.voltage > 0);
  const batterySampleObserved = numberOrNull(drone.battery_timestamp_ms) > 0 || battery.ageMs !== null;
  const batteryCurrent = current && batterySampleObserved && sampleIsCurrent(drone, 'battery', nowMs);
  const altitude = resolveCommonAltitude(drone);
  const reportAge = numberOrNull(altitude.report?.freshness_ms);
  const receivedAt = numberOrNull(drone[DRONE_RUNTIME_CLOCK_PROP]?.receivedAtMs);
  const reportElapsed = receivedAt === null ? 0 : Math.max(0, nowMs - receivedAt);
  const altitudeSources = Object.fromEntries(Object.entries(drone.altitude_report?.sources || {}).map(([source, sample]) => {
    const value = sample?.valid === true ? numberOrNull(sample.value_m) : null;
    const age = numberOrNull(sample?.age_ms);
    const stale = value !== null && (!current || sample.fresh !== true || sample.stale === true
      || ['unknown', 'future'].includes(sample.timing_status) || age === null || age < 0 || age + reportElapsed > 3000);
    return [source, { ...sample, value, stale }];
  }));
  const altitudeCurrent = current && !altitude.stale
    && (reportAge === null || reportAge + reportElapsed <= 3000) && (
    altitude.source !== 'absolute_msl' || sampleIsCurrent(drone, altitude.trustedForMap ? 'global_position' : 'gps_raw', nowMs)
  );
  // GPS_RAW_INT fields default to zero before a real sample arrives.
  const gpsObserved = numberOrNull(drone.gps_raw_timestamp_ms) > 0;
  const rawFixType = gpsObserved ? numberOrNull(drone.gps_fix_type) : null;
  const fixType = Number.isInteger(rawFixType) && rawFixType >= 0 && rawFixType < GPS_LABELS.length ? rawFixType : null;
  const satellites = gpsObserved ? numberOrNull(drone.satellites_visible) : null;
  const gpsCurrent = gpsObserved && current && sampleIsCurrent(drone, 'gps_raw', nowMs);
  const latitude = numberOrNull(drone.position_lat);
  const longitude = numberOrNull(drone.position_long);
  const coordinatesValid = latitude !== null && longitude !== null
    && Math.abs(latitude) <= 90 && Math.abs(longitude) <= 180;
  const globalValid = coordinatesValid && drone.global_position_valid !== false
    && (drone.global_position_valid === true || latitude !== 0 || longitude !== 0);
  const positionCurrent = current && globalValid && altitude.report?.timing_status !== 'future' && sampleIsCurrent(drone, 'global_position', nowMs);

  const issues = [];
  if (flightFault) issues.push({ key: 'native-flight', tone: 'danger', source: 'PX4', label: `PX4 ${getSystemStatusName(nativeStatus)}` });
  if (!current && boot.ageSec !== null && (boot.active || boot.state === 'error')) {
    issues.push({ key: 'boot', tone: boot.tone, label: boot.label });
  }
  // A configured but never-observed aircraft is not a new loss-of-link alarm.
  // Once observed, losing it remains an actionable condition even if filtered out.
  if (!current && (hasTelemetry || availability.ageSec !== null || boot.active || boot.state === 'error')) issues.push({
    key: 'telemetry', tone: runtime.indicatorClass === 'offline' ? 'danger' : 'warning',
    label: runtime.level === 'online' ? 'Telemetry unavailable' : runtime.label,
  });
  if (batteryCurrent && ['warning', 'danger'].includes(battery.tone)) {
    issues.push({ key: 'battery', tone: battery.tone, label: `Battery: ${battery.label}`, source: 'PX4 battery' });
  }
  readiness.warnings.filter(issue => !isUnknownFlightControllerObservation(issue.message)).forEach((issue) => issues.push({
    key: `readiness:${issue.message}`, tone: 'warning',
    reason: issue.message, source: readinessSourceLabel(issue.source),
    label: `${readinessSourceLabel(issue.source)}: ${issue.message}`,
  }));
  const distinctIssues = Array.from(new Map(issues.map((issue) => [issue.key, issue])).values())
    .sort((left, right) => Number(right.tone === 'danger') - Number(left.tone === 'danger'));

  return {
    id, raw: drone, identity,
    software: classifyGitSync(drone.data_settings_feed_current && drone.data_settings_heartbeat?.online
      && drone.data_settings_heartbeat.presence?.heartbeat_recent !== false ? drone.software_revision : null,
    drone.station_revision),
    dataSettings: classifyDataSettings(drone.data_settings_heartbeat, drone.data_settings_heartbeat?.online,
      drone.data_settings_feed_current === true),
    label: identity.alias?.value || `Aircraft ${id}`,
    runtime, availability, boot, current, armed, flightState, flightCondition,
    preflight,
    systemStatusCode: numberOrNull(drone.heartbeat_timestamp_ms) > 0 ? numberOrNull(drone.system_status) : null,
    flightMode: { label: modeKnown ? decodedMode : 'Unknown', known: modeKnown,
      current: current && modeKnown, stale: !current && hasTelemetry && modeKnown },
    mission: { label: missionMetadata ? getFriendlyMissionName(drone.mission) : 'Unknown', known: Boolean(missionMetadata),
      value: missionMetadata?.value ?? null, current: current && Boolean(missionMetadata),
      stale: !current && hasTelemetry && Boolean(missionMetadata) },
    network: getFleetNetworkStatus(drone.heartbeat_network_info, availability.available && !availability.stale),
    readiness: { status: readiness.status, label: readiness.statusLabel,
      summary: current && readiness.status !== 'unknown' ? readiness.summary : '' },
    battery: {
      ...battery, current: batteryCurrent && batteryAvailable,
      stale: batteryAvailable && !batteryCurrent, available: batteryAvailable,
      text: batteryAvailable ? battery.detailText : 'Unavailable',
    },
    altitude: {
      ...altitude, ageMs: reportAge === null ? null : reportAge + reportElapsed, current: altitudeCurrent && altitude.value !== null,
      stale: altitude.value !== null && !altitudeCurrent,
      trustedForMap: Boolean(altitude.trustedForMap && positionCurrent && altitudeCurrent),
    },
    altitudeSources,
    gps: {
      fixType,
      fixedSeconds: gpsCurrent && fixType === 6 && Number(drone.rtk_fixed_observed_since_ms) > 0
        && drone.gps_raw_timestamp_ms >= drone.rtk_fixed_observed_since_ms
        ? Math.floor((drone.gps_raw_timestamp_ms - drone.rtk_fixed_observed_since_ms) / 1000) : null,
      label: GPS_LABELS[fixType] || 'Unknown',
      satellites: Number.isInteger(satellites) && satellites >= 0 && satellites < 255 ? satellites : null,
      hdop: gpsObserved ? numberOrNull(drone.hdop) : null,
      vdop: gpsObserved ? numberOrNull(drone.vdop) : null,
      current: gpsCurrent && fixType !== null, stale: !gpsCurrent && fixType !== null,
    },
    position: {
      latitude: globalValid ? latitude : null,
      longitude: globalValid ? longitude : null,
      current: Boolean(positionCurrent),
      stale: Boolean(globalValid && !positionCurrent),
      reason: positionCurrent ? null : drone.position_unavailable_reason || 'No current trusted position',
    },
    lastKnown: hasTelemetry && !current,
    issues: distinctIssues, attention: distinctIssues.length > 0 || preflight?.can_arm === false,
  };
}

/** Preserve prior identity order; append new identities deterministically, never by severity. */
export function buildFleetViewModel(drones = [], { nowMs, previousOrder = [], displayPolicy } = {}) {
  if (!Number.isFinite(nowMs)) throw new TypeError('Fleet presentation requires an explicit nowMs clock');
  const byId = new Map();
  drones.forEach((drone) => {
    const aircraft = buildAircraftViewModel(drone, nowMs, displayPolicy);
    if (aircraft && !byId.has(aircraft.id)) byId.set(aircraft.id, aircraft);
  });
  const retained = uniqueTargetIds(previousOrder).filter((id) => byId.has(id));
  const retainedSet = new Set(retained);
  const added = Array.from(byId.keys()).filter((id) => !retainedSet.has(id))
    .sort((left, right) => left.localeCompare(right, 'en', { numeric: true }));
  const order = [...retained, ...added];
  const aircraft = order.map((id) => byId.get(id));
  const names = aircraft.map(item => ({ hw_id: item.id, pos_id: item.identity.posId, callsign: item.identity.alias?.value }));
  const labels = aircraftLabels(names);
  aircraft.forEach((item, index) => { item.label = labels[index]; });
  const summary = {
    total: aircraft.length,
    current: aircraft.filter((item) => item.current).length,
    available: aircraft.filter((item) => item.availability.available).length,
    stale: aircraft.filter((item) => item.availability.stale).length,
    unavailable: aircraft.filter((item) => !item.current).length,
    attention: aircraft.filter((item) => item.attention).length,
    armed: aircraft.filter((item) => item.armed === true).length,
    disarmed: aircraft.filter((item) => item.armed === false).length,
    armUnknown: aircraft.filter((item) => item.armed === null).length,
    airborne: aircraft.filter((item) => item.flightState === 'Airborne').length,
    grounded: aircraft.filter((item) => item.flightState === 'Grounded').length,
    unmappable: aircraft.filter((item) => !item.position.current).length,
  };
  return { aircraft, byId, order, summary };
}
