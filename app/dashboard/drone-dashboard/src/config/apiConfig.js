import { readDashboardSetting } from './dashboardSettings';

function serverOverride() {
  return readDashboardSetting('REACT_APP_MDS_SERVER_URL', process.env.REACT_APP_MDS_SERVER_URL);
}

function getBaseServerURL() {
  const configured = serverOverride();
  if (configured) return configured.replace(/\/$/, '');
  if (typeof window !== 'undefined' && window.location) {
    return `${window.location.protocol}//${window.location.hostname}`;
  }
  return 'http://localhost';
}

function getGCSPort() {
  const configured = readDashboardSetting('REACT_APP_GCS_PORT', process.env.REACT_APP_GCS_PORT);
  if (configured) return configured;
  // URL.port drops explicit default ports such as :443. Preserve that choice
  // while keeping the drone endpoint on its independently configured port.
  return serverOverride().match(/^https?:\/\/[^/?#]+:(\d+)\/?$/i)?.[1] || '5030';
}

function getDronePort() {
  return readDashboardSetting('REACT_APP_DRONE_PORT', process.env.REACT_APP_DRONE_PORT) || '7070';
}

function serviceURL(port) {
  const url = new URL(getBaseServerURL());
  url.port = port;
  return url.origin;
}

export function getBackendURL(port = null) {
  return serviceURL(port || getGCSPort());
}

export function getDroneServiceURL() {
  return serviceURL(getDronePort());
}

export const config = {
  get baseURL() { return getBaseServerURL(); },
  get gcsPort() { return getGCSPort(); },
  get dronePort() { return getDronePort(); },
  get gcsURL() { return getBackendURL(); },
  get droneURL() { return getDroneServiceURL(); },
  get isAutoDetected() { return !serverOverride(); },
};

const apiConfigModule = { getBackendURL, getDroneServiceURL, config };
export default apiConfigModule;
