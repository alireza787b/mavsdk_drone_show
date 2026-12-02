import React from 'react';
import { render, screen } from '@testing-library/react';
import { config, getBackendURL, getDroneServiceURL } from './apiConfig';
import { buildGcsUrl, buildGcsWebSocketUrl } from '../services/gcsApiService';

const keys = [
  'REACT_APP_MDS_SERVER_URL', 'REACT_APP_GCS_PORT', 'REACT_APP_DRONE_PORT', 'REACT_APP_MAP_PROVIDER',
  'REACT_APP_MAPBOX_ACCESS_TOKEN', 'REACT_APP_MAPBOX_TOKEN', 'REACT_APP_MAP_TOKEN',
];
const original = Object.fromEntries(keys.map(key => [key, process.env[key]]));
const originalConfig = window.__MDS_DASHBOARD_CONFIG__;

beforeEach(() => {
  keys.forEach(key => { delete process.env[key]; });
  delete window.__MDS_DASHBOARD_CONFIG__;
});
afterEach(() => {
  keys.forEach(key => {
    if (original[key] === undefined) delete process.env[key];
    else process.env[key] = original[key];
  });
  if (originalConfig === undefined) delete window.__MDS_DASHBOARD_CONFIG__;
  else window.__MDS_DASHBOARD_CONFIG__ = originalConfig;
  localStorage.removeItem('mds_map_provider');
});

test('maps HTTP and WebSocket requests to the configured station and ports, including IPv6', () => {
  window.__MDS_DASHBOARD_CONFIG__ = {
    REACT_APP_MDS_SERVER_URL: 'https://[2001:db8::8]/', REACT_APP_GCS_PORT: '5500', REACT_APP_DRONE_PORT: '7700',
  };
  expect(getBackendURL()).toBe('https://[2001:db8::8]:5500');
  expect(getBackendURL(8080)).toBe('https://[2001:db8::8]:8080');
  expect(getDroneServiceURL()).toBe('https://[2001:db8::8]:7700');
  expect(buildGcsUrl('/api/example')).toBe('https://[2001:db8::8]:5500/api/example');
  expect(buildGcsWebSocketUrl('/ws/example')).toBe('wss://[2001:db8::8]:5500/ws/example');
  expect(config.isAutoDetected).toBe(false);
});

test('uses an explicit host port before the default and lets a separate GCS port override it', () => {
  process.env.REACT_APP_MDS_SERVER_URL = 'https://[2001:db8::8]:8400/';
  expect(config.gcsPort).toBe('8400');
  expect(getBackendURL()).toBe('https://[2001:db8::8]:8400');
  expect(getDroneServiceURL()).toBe('https://[2001:db8::8]:7070');
  process.env.REACT_APP_GCS_PORT = '5555';
  expect(getBackendURL()).toBe('https://[2001:db8::8]:5555');
  window.__MDS_DASHBOARD_CONFIG__ = { REACT_APP_MDS_SERVER_URL: 'https://example.test:443', REACT_APP_GCS_PORT: '' };
  expect(config.gcsPort).toBe('443');
  expect(getBackendURL()).toBe('https://example.test');
  window.__MDS_DASHBOARD_CONFIG__.REACT_APP_MDS_SERVER_URL = 'https://[2001:db8::8]';
  expect(getBackendURL()).toBe('https://[2001:db8::8]:5030');
});

test('uses build settings for absent keys and clears stale build overrides for explicitly empty keys', () => {
  process.env.REACT_APP_MDS_SERVER_URL = 'https://standalone.example';
  process.env.REACT_APP_GCS_PORT = '5555';
  process.env.REACT_APP_DRONE_PORT = '7777';
  expect(getBackendURL()).toBe('https://standalone.example:5555');
  window.__MDS_DASHBOARD_CONFIG__ = { REACT_APP_MDS_SERVER_URL: '', REACT_APP_GCS_PORT: '' };
  const host = `${window.location.protocol}//${window.location.hostname}`;
  expect(getBackendURL()).toBe(`${host}:5030`);
  expect(getDroneServiceURL()).toBe(`${host}:7777`);
  window.__MDS_DASHBOARD_CONFIG__.REACT_APP_DRONE_PORT = '';
  expect(getDroneServiceURL()).toBe(`${host}:7070`);
  expect(config.isAutoDetected).toBe(true);
});

function mapConfig() {
  let result;
  jest.isolateModules(() => { result = require('./mapConfig'); });
  return result;
}

test('reads the managed token and honors an explicit clear over legacy build aliases', () => {
  process.env.REACT_APP_MAPBOX_TOKEN = 'pk.standalone';
  expect(mapConfig().MAPBOX_TOKEN).toBe('pk.standalone');
  window.__MDS_DASHBOARD_CONFIG__ = { REACT_APP_MAPBOX_ACCESS_TOKEN: 'pk.managed' };
  expect(mapConfig().MAPBOX_TOKEN).toBe('pk.managed');
  window.__MDS_DASHBOARD_CONFIG__.REACT_APP_MAPBOX_ACCESS_TOKEN = '';
  expect(mapConfig().MAPBOX_TOKEN).toBe('');
});

test.each(['REACT_APP_MAPBOX_ACCESS_TOKEN', 'REACT_APP_MAPBOX_TOKEN', 'REACT_APP_MAP_TOKEN'])(
  'discards a private token supplied through %s', key => {
    process.env[key] = 'sk.private-test-value';
    expect(mapConfig().MAPBOX_TOKEN).toBe('');
  }
);

test('forced Leaflet overrides a cached Mapbox selection and skips the Mapbox probe', () => {
  window.__MDS_DASHBOARD_CONFIG__ = { REACT_APP_MAP_PROVIDER: 'leaflet', REACT_APP_MAPBOX_ACCESS_TOKEN: 'pk.managed' };
  localStorage.setItem('mds_map_provider', 'mapbox');
  const previousFetch = window.fetch;
  window.fetch = jest.fn();
  try {
    const { MapProvider, useMapContext } = require('../contexts/MapContext');
    function CurrentProvider() {
      const current = useMapContext();
      return <output>{current.provider} {current.isMapboxAvailable ? 'available' : 'disabled'}</output>;
    }
    render(<MapProvider><CurrentProvider /></MapProvider>);
    expect(screen.getByText('leaflet disabled')).toBeInTheDocument();
    expect(window.fetch).not.toHaveBeenCalled();
  } finally {
    window.fetch = previousFetch;
  }
});
