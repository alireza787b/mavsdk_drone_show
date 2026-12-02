// Managed stations load these public values before the application bundle.
// A present empty string deliberately clears the corresponding build setting.
export function readDashboardSetting(key, buildValue = '') {
  const settings = typeof window !== 'undefined' && window.__MDS_DASHBOARD_CONFIG__;
  if (settings && Object.prototype.hasOwnProperty.call(settings, key) && typeof settings[key] === 'string') {
    return settings[key].trim();
  }
  return (buildValue || '').trim();
}
