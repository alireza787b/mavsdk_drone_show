export const hasCamera = heartbeat =>
  heartbeat?.camera_pairing_available === true || heartbeat?.camera_pairing_known === true;

export const cameraSetupPath = id => '/fleet-ops?camera=' + encodeURIComponent(id);

export function cameraState(item) {
  const heartbeat = item?.raw.data_settings_heartbeat;
  const ready = item?.raw.heartbeat_network_info?.camera_preview_ready === true;
  if (!hasCamera(heartbeat)) return null;
  if (item.raw.data_settings_feed_current !== true || !heartbeat.presence
      || item.availability.ageSec === null) return 'unknown';
  if (heartbeat.presence.heartbeat_recent !== true || item.availability.stale
      || !item.availability.available) return 'offline';
  if (heartbeat.camera_pairing_available !== true) return 'review';
  if (ready) return 'ready';
  return heartbeat.camera_pairing_known ? 'review' : 'setup';
}
