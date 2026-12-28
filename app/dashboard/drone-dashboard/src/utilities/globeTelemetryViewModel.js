import { DRONE_RUNTIME_CLOCK_PROP, FIELD_NAMES, normalizeDroneData } from '../constants/fieldMappings';
import { buildAircraftViewModel } from '../features/fleet-overview/fleetViewModel';
import { getDroneShowStateName } from '../constants/droneStates';
import { getPromotedMissionConfigField } from './missionConfigFields';
import { normalizeComparableId } from './missionIdentityUtils';
import { getDroneRuntimeStatus } from './droneRuntimeStatus';
import { resolveCommonAltitude, resolveMslAltitude } from './telemetryAltitude';


function toFiniteNumber(value, fallback = null) {
  if ((typeof value !== 'number' && typeof value !== 'string') || String(value).trim() === '') return fallback;
  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : fallback;
}

function hasNonZeroCoordinate(lat, lon) {
  return Number.isFinite(lat)
    && Number.isFinite(lon)
    && (Math.abs(lat) > 0.000001 || Math.abs(lon) > 0.000001);
}

export function buildGlobeDroneViewModels(telemetryPayload = {}, configPayload = [], nowMs = Date.now(), fleetById) {
  // Configuration editors may suggest H as the default slot. Only show a reported slot here.
  const configMap = new Map((Array.isArray(configPayload) ? configPayload : [])
    .map(row => [normalizeComparableId(row?.hw_id), row]).filter(([id]) => id));

  return Object.entries(telemetryPayload || {})
    .filter(([, drone]) => drone && typeof drone === 'object' && Object.keys(drone).length > 0)
    .map(([id, rawDrone]) => {
      const drone = normalizeDroneData(rawDrone) || {};
      if (rawDrone[DRONE_RUNTIME_CLOCK_PROP]) Object.defineProperty(drone, DRONE_RUNTIME_CLOCK_PROP,
        { value: rawDrone[DRONE_RUNTIME_CLOCK_PROP], configurable: true });
      const config = configMap.get(String(id)) || {};
      const stateValue = drone[FIELD_NAMES.STATE] ?? null;
      const velocityNorth = toFiniteNumber(drone[FIELD_NAMES.VELOCITY_NORTH]);
      const velocityEast = toFiniteNumber(drone[FIELD_NAMES.VELOCITY_EAST]);
      const velocityDown = toFiniteNumber(drone[FIELD_NAMES.VELOCITY_DOWN]);
      const hasVelocity = [velocityNorth, velocityEast, velocityDown].every(Number.isFinite);
      const speed = hasVelocity
        ? Math.sqrt((velocityNorth ** 2) + (velocityEast ** 2) + (velocityDown ** 2))
        : null;
      const runtimeStatus = getDroneRuntimeStatus(drone, nowMs);
      const promotedField = getPromotedMissionConfigField(config);
      const operatorAlias = promotedField?.displayValue && promotedField.displayValue !== 'Not set'
        ? promotedField.displayValue
        : String(config.callsign || drone.callsign || '').trim();
      const latitude = toFiniteNumber(drone[FIELD_NAMES.POSITION_LAT], 0);
      const longitude = toFiniteNumber(drone[FIELD_NAMES.POSITION_LONG], 0);
      const altitudeReading = resolveMslAltitude(drone);
      const altitude = altitudeReading.value;
      const commonAltitude = resolveCommonAltitude(drone).value;
      const globalPositionValid = drone[FIELD_NAMES.GLOBAL_POSITION_VALID] === undefined
        ? hasNonZeroCoordinate(latitude, longitude)
        : Boolean(drone[FIELD_NAMES.GLOBAL_POSITION_VALID]) && hasNonZeroCoordinate(latitude, longitude);
      drone.hw_id = drone[FIELD_NAMES.HW_ID] ?? id;
      const trusted = fleetById?.get(String(id)) || buildAircraftViewModel(drone, nowMs);

      const result = {
        ...drone,
        hw_id: String(drone[FIELD_NAMES.HW_ID] ?? id),
        pos_id: normalizeComparableId(config.pos_id ?? drone[FIELD_NAMES.POS_ID]) || null,
        ip: config.ip || drone.ip || null,
        operator_alias: operatorAlias,
        operator_alias_label: promotedField?.label || null,
        position: [latitude, longitude, trusted?.position.current && !trusted.altitude.trustedForMap ? null : commonAltitude],
        noMapFix: !globalPositionValid || !trusted?.position.current,
        global_position_valid: globalPositionValid,
        global_position_age_ms: toFiniteNumber(drone[FIELD_NAMES.GLOBAL_POSITION_AGE_MS]),
        position_source: drone[FIELD_NAMES.POSITION_SOURCE] || 'unavailable',
        position_unavailable_reason: drone[FIELD_NAMES.POSITION_UNAVAILABLE_REASON] || null,
        state: stateValue,
        stateLabel: stateValue === null ? 'Unknown' : getDroneShowStateName(stateValue),
        follow_mode: toFiniteNumber(drone[FIELD_NAMES.FOLLOW_MODE]),
        altitude,
        altitude_source: altitudeReading.source,
        altitude_label: altitudeReading.label,
        altitude_available: altitudeReading.value !== null,
        marker_color: config.marker_color || config.markerColor || drone.marker_color || '',
        battery_voltage: toFiniteNumber(drone[FIELD_NAMES.BATTERY_VOLTAGE]),
        distance_to_home_m: toFiniteNumber(drone[FIELD_NAMES.DISTANCE_TO_HOME_M]),
        flight_mode: drone[FIELD_NAMES.FLIGHT_MODE] ?? null,
        flightState: trusted?.flightState,
        base_mode: drone[FIELD_NAMES.BASE_MODE] ?? null,
        system_status: drone[FIELD_NAMES.SYSTEM_STATUS] ?? null,
        is_armed: drone[FIELD_NAMES.IS_ARMED] ?? null,
        gps_fix_type: drone[FIELD_NAMES.GPS_FIX_TYPE] ?? null,
        gps_raw_valid: drone[FIELD_NAMES.GPS_RAW_VALID] ?? null,
        gps_raw_age_ms: toFiniteNumber(drone[FIELD_NAMES.GPS_RAW_AGE_MS]),
        gps_raw_altitude_m: toFiniteNumber(drone[FIELD_NAMES.GPS_RAW_ALTITUDE_M]),
        satellites_visible: drone[FIELD_NAMES.SATELLITES_VISIBLE] ?? null,
        mission: drone[FIELD_NAMES.MISSION] ?? null,
        last_mission: drone[FIELD_NAMES.LAST_MISSION] ?? null,
        speed_mps: speed,
        last_update: drone[FIELD_NAMES.UPDATE_TIME] ?? drone[FIELD_NAMES.TIMESTAMP] ?? drone[FIELD_NAMES.HEARTBEAT_LAST_SEEN] ?? null,
        runtimeStatus,
        runtime_level: runtimeStatus.level,
        runtime_indicator_class: runtimeStatus.indicatorClass,
        runtime_label: runtimeStatus.label,
      };
      if (drone[DRONE_RUNTIME_CLOCK_PROP]) Object.defineProperty(result, DRONE_RUNTIME_CLOCK_PROP,
        { value: drone[DRONE_RUNTIME_CLOCK_PROP], configurable: true });
      return result;
    })
    .sort((left, right) => String(left.pos_id).localeCompare(String(right.pos_id), undefined, { numeric: true }));
}
