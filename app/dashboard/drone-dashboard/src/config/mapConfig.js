// src/config/mapConfig.js
// Shared map configuration constants for dual-provider (Mapbox + Leaflet) system

import { readDashboardSetting } from './dashboardSettings';

export const MAP_PROVIDERS = {
  MAPBOX: 'mapbox',
  LEAFLET: 'leaflet',
};

const providerPreference = readDashboardSetting('REACT_APP_MAP_PROVIDER', process.env.REACT_APP_MAP_PROVIDER);
export const DEFAULT_PROVIDER = providerPreference.toLowerCase() === MAP_PROVIDERS.LEAFLET
  ? MAP_PROVIDERS.LEAFLET : MAP_PROVIDERS.MAPBOX;

const token = readDashboardSetting('REACT_APP_MAPBOX_ACCESS_TOKEN',
  process.env.REACT_APP_MAPBOX_ACCESS_TOKEN || process.env.REACT_APP_MAPBOX_TOKEN || process.env.REACT_APP_MAP_TOKEN);
export const MAPBOX_TOKEN = DEFAULT_PROVIDER === MAP_PROVIDERS.LEAFLET || /^sk\./i.test(token) ? '' : token;

export const TILE_LAYERS = {
  osm: {
    name: 'OpenStreetMap',
    url: 'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
    attribution: '&copy; <a href="https://osm.org/copyright">OpenStreetMap</a> contributors',
    subdomains: 'abc',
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

export const resolveTileLayerKey = (key) => (
  key && TILE_LAYERS[key] ? key : DEFAULT_TILE_KEY
);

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
export const getUserTilePreference = () => {
  try {
    const saved = localStorage.getItem(TILE_STORAGE_KEY);
    return resolveTileLayerKey(saved);
  } catch {
    return DEFAULT_TILE_KEY;
  }
};

/** Persist the user's tile layer choice */
export const setUserTilePreference = (key) => {
  try {
    if (TILE_LAYERS[key]) localStorage.setItem(TILE_STORAGE_KEY, key);
  } catch { /* ignore storage errors */ }
};

// Mapbox connectivity check URL (lightweight style metadata)
export const MAPBOX_PING_URL = (token) =>
  `https://api.mapbox.com/styles/v1/mapbox/streets-v12?access_token=${token}`;
