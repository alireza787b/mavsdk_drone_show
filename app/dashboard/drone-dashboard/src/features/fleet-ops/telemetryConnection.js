import { LIVE_TELEMETRY_THRESHOLD_MS } from '../../utilities/droneRuntimeStatus';

export function telemetryPathLabel(observation, current, clock, now) {
  if (observation?.service !== 'telemetry' || !['preferred', 'backup'].includes(observation.path)
    || !Number.isSafeInteger(observation.observed_at_ms) || observation.observed_at_ms <= 0) return null;

  const { receivedAtMs, serverNowMs } = clock || {};
  const stationNow = Number.isFinite(receivedAtMs) && Number.isFinite(serverNowMs)
    ? serverNowMs + Math.max(0, now - receivedAtMs) : now;
  const age = stationNow - observation.observed_at_ms;
  return current && age >= -1000 && age <= LIVE_TELEMETRY_THRESHOLD_MS
    ? `Using ${observation.path}` : `Last observed · ${observation.path}`;
}
