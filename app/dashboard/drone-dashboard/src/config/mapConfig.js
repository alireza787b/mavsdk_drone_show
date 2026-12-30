// src/config/mapConfig.js
// Shared map configuration constants for dual-provider (Mapbox + Leaflet) system

import { readDashboardSetting } from './dashboardSettings';

export const MAP_PROVIDERS = {
  MAPBOX: 'mapbox',
  MAPTILER: 'maptiler',
  LEAFLET: 'leaflet',
};

export const MAP_PROVIDER_LABELS = {
  auto: 'Automatic',
  leaflet: 'Free map',
  mapbox: 'Mapbox',
  maptiler: 'MapTiler',
};

export const MAPBOX_STYLES = {
  'satellite-streets-v12': 'Satellite streets',
  'streets-v12': 'Streets',
  'outdoors-v12': 'Outdoors',
  'light-v11': 'Light',
  'dark-v11': 'Dark',
};
export const DEFAULT_MAPBOX_STYLE = 'satellite-streets-v12';
export const MAPTILER_STYLES = {
  hybrid: 'Satellite streets',
  'streets-v2': 'Streets',
  'outdoor-v2': 'Outdoor',
};
export const DEFAULT_MAPTILER_STYLE = 'hybrid';

export const TILE_LAYERS = {
  osm: {
    name: 'OpenStreetMap',
    url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    maxNativeZoom: 19,
  },
  esriSatellite: {
    name: 'Satellite (Esri)',
    url: 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    attribution: '&copy; Esri &mdash; Esri, DeLorme, NAVTEQ',
    maxNativeZoom: 17, // varies by location (15-19); 17 is universally safe
  },
  openTopoMap: {
    name: 'OpenTopoMap',
    url: 'https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png',
    attribution: '&copy; OpenTopoMap contributors',
    subdomains: 'abc',
    maxNativeZoom: 17,
  },
  googleSatellite: {
    name: 'Google Satellite',
    url: 'https://{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}',
    attribution: 'Map data &copy; Google',
    subdomains: ['mt0', 'mt1', 'mt2', 'mt3'],
    maxNativeZoom: 20,
  },
};

export const DEFAULT_CENTER = { lat: 35.6895, lng: 139.6917 }; // Tokyo
export const DEFAULT_LEAFLET_SUBDOMAINS = 'abc';

export const LEAFLET_DEFAULTS = {
  minZoom: 2,
  maxZoom: 22,
  maxBounds: [[-90, -180], [90, 180]],
  maxBoundsViscosity: 1.0,
  worldCopyJump: true,
};

export const PROVIDER_STORAGE_KEY = 'mds_map_provider';
export const TILE_STORAGE_KEY = 'mds_tile_layer';
// Use an official provider as the default Leaflet fallback layer.
// Google tiles remain available as an opt-in layer, but should not be the
// automatic default for operational views.
export const DEFAULT_TILE_KEY = 'esriSatellite';

const owns = (object, key) => Object.prototype.hasOwnProperty.call(object, key);

export const resolveTileLayerKey = (key, fallback = DEFAULT_TILE_KEY) => (
  owns(TILE_LAYERS, key) ? key : fallback
);

const resolveMapboxStyle = (style) => owns(MAPBOX_STYLES, style) ? style : DEFAULT_MAPBOX_STYLE;
export const getMapboxStyleUrl = (style) => `mapbox://styles/mapbox/${resolveMapboxStyle(style)}`;
const resolveMapTilerStyle = (style) => owns(MAPTILER_STYLES, style) ? style : DEFAULT_MAPTILER_STYLE;
export const getMapTilerStyleUrl = (style, key) =>
  `https://api.maptiler.com/maps/${resolveMapTilerStyle(style)}/style.json?key=${encodeURIComponent(key)}`;

export const isPublicMapboxToken = (token) => /^pk\.[A-Za-z0-9._-]{1,2045}$/.test(token);
export const isPublicMapTilerKey = (key) => /^[A-Za-z0-9]{1,128}$/.test(key);

const BUILD_MAP_SETTINGS = {
  REACT_APP_MAP_PROVIDER: process.env.REACT_APP_MAP_PROVIDER,
  REACT_APP_MAPBOX_ACCESS_TOKEN: process.env.REACT_APP_MAPBOX_ACCESS_TOKEN ||
    process.env.REACT_APP_MAPBOX_TOKEN || process.env.REACT_APP_MAP_TOKEN,
  REACT_APP_MAP_DEFAULT_LAYER: process.env.REACT_APP_MAP_DEFAULT_LAYER,
  REACT_APP_MAPBOX_DEFAULT_STYLE: process.env.REACT_APP_MAPBOX_DEFAULT_STYLE,
  REACT_APP_MAPTILER_KEY: process.env.REACT_APP_MAPTILER_KEY,
  REACT_APP_MAPTILER_DEFAULT_STYLE: process.env.REACT_APP_MAPTILER_DEFAULT_STYLE,
};

export function readMapSettings(config) {
  const read = config ? (key) => String(config[key] || '').trim()
    : (key) => readDashboardSetting(key, BUILD_MAP_SETTINGS[key]);
  const preference = read('REACT_APP_MAP_PROVIDER').toLowerCase();
  const token = read('REACT_APP_MAPBOX_ACCESS_TOKEN');
  const maptilerKey = read('REACT_APP_MAPTILER_KEY');
  return {
    providerPreference: owns(MAP_PROVIDER_LABELS, preference) ? preference : 'auto',
    mapboxToken: isPublicMapboxToken(token) ? token : '',
    defaultLayer: resolveTileLayerKey(read('REACT_APP_MAP_DEFAULT_LAYER')),
    mapboxStyle: resolveMapboxStyle(read('REACT_APP_MAPBOX_DEFAULT_STYLE')),
    maptilerToken: isPublicMapTilerKey(maptilerKey) ? maptilerKey : '',
    maptilerStyle: resolveMapTilerStyle(read('REACT_APP_MAPTILER_DEFAULT_STYLE')),
  };
}

const initialSettings = readMapSettings();
export const DEFAULT_PROVIDER = initialSettings.providerPreference === MAP_PROVIDERS.LEAFLET
  ? MAP_PROVIDERS.LEAFLET : MAP_PROVIDERS.MAPBOX;
export const MAPBOX_TOKEN = DEFAULT_PROVIDER === MAP_PROVIDERS.LEAFLET ? '' : initialSettings.mapboxToken;

export const MAP_SETTINGS_CHANGE_EVENT = 'mds:map-settings-change';

export function applyDashboardMapSettings(settings) {
  window.__MDS_DASHBOARD_CONFIG__ = {
    ...window.__MDS_DASHBOARD_CONFIG__,
    ...Object.fromEntries(Object.keys(BUILD_MAP_SETTINGS).filter(key => owns(settings, key))
      .map(key => [key, settings[key]])),
  };
  window.dispatchEvent(new Event(MAP_SETTINGS_CHANGE_EVENT));
}

export async function fetchDashboardMapSettings() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const result = await fetch('/mds-runtime-config.js', { cache: 'no-store', signal: controller.signal });
    if (!result.ok) throw new Error('Public map settings are unavailable.');
    const script = await result.text();
    const json = /^window\.__MDS_DASHBOARD_CONFIG__=(\{[^\r\n]*\});\s*$/.exec(script);
    if (!json) throw new Error('Public map settings are unavailable.');
    const settings = JSON.parse(json[1]);
    if (Object.keys(BUILD_MAP_SETTINGS).some(key => typeof settings[key] !== 'string')) {
      throw new Error('Public map settings are unavailable.');
    }
    return settings;
  } finally {
    clearTimeout(timeout);
  }
}

/**
 * Return a Leaflet-safe tile layer configuration.
 *
 * Leaflet calls `_getSubdomain()` for every TileLayer, not only `{s}` URLs.
 * Because React passes `undefined` props through to Leaflet, every shared
 * config must provide a concrete subdomain value or it can override Leaflet's
 * internal default and crash tile creation.
 */
export const getLeafletTileLayerConfig = (key) => {
  const resolvedKey = resolveTileLayerKey(key);
  const layer = TILE_LAYERS[resolvedKey];

  return {
    key: resolvedKey,
    ...layer,
    subdomains: layer.subdomains || DEFAULT_LEAFLET_SUBDOMAINS,
  };
};

/** Get the user's saved tile preference (falls back to the default operational layer) */
export const getUserTilePreference = (defaultLayer = readMapSettings().defaultLayer) => {
  try {
    const saved = localStorage.getItem(TILE_STORAGE_KEY);
    return resolveTileLayerKey(saved, defaultLayer);
  } catch {
    return defaultLayer;
  }
};

/** Persist the user's tile layer choice */
export const setUserTilePreference = (key) => {
  try {
    if (owns(TILE_LAYERS, key)) localStorage.setItem(TILE_STORAGE_KEY, key);
  } catch { /* ignore storage errors */ }
};

// Mapbox connectivity check URL (lightweight style metadata)
export const MAPBOX_PING_URL = (token, style) =>
  `https://api.mapbox.com/styles/v1/mapbox/${resolveMapboxStyle(style)}?access_token=${encodeURIComponent(token)}`;

export async function checkMapboxConnection(token, style, controller = new AbortController()) {
  if (!isPublicMapboxToken(token)) return { available: false, reason: 'Enter a public Mapbox token starting with pk.' };
  return checkMapConnection('Mapbox', MAPBOX_PING_URL(token, style), controller);
}

export async function checkMapTilerConnection(key, style, controller = new AbortController()) {
  if (!isPublicMapTilerKey(key)) return { available: false, reason: 'Enter a public MapTiler API key.' };
  return checkMapConnection('MapTiler', getMapTilerStyleUrl(style, key), controller);
}

async function checkMapConnection(name, url, controller) {
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const response = await fetch(url, { signal: controller.signal, credentials: 'omit' });
    if (response.ok) return { available: true, reason: null };
    if (response.status === 401 || response.status === 403) {
      return { available: false, reason: `${name} denied access. Check the key and its allowed dashboard URLs.` };
    }
    return { available: false, reason: `${name} returned HTTP ${response.status}.` };
  } catch {
    return { available: false, reason: `${name} could not be reached from this browser.` };
  } finally {
    clearTimeout(timeout);
  }
}
