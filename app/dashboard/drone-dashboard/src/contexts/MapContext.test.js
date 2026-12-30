import React, { act } from 'react';
import { render, screen } from '@testing-library/react';
import { MapProvider, useMapContext } from './MapContext';
import { applyDashboardMapSettings, PROVIDER_STORAGE_KEY } from '../config/mapConfig';

const originalFetch = global.fetch;
const config = {
  REACT_APP_MAP_PROVIDER: 'auto', REACT_APP_MAPBOX_ACCESS_TOKEN: 'pk.MapboxFixture',
  REACT_APP_MAPTILER_KEY: 'MapTilerFixture', REACT_APP_MAPTILER_DEFAULT_STYLE: 'outdoor-v2',
};

function CurrentMap() {
  const { provider, maptilerStyle, isLoading } = useMapContext();
  return <output>{isLoading ? 'Checking' : `${provider} ${maptilerStyle}`}</output>;
}

beforeEach(() => {
  window.__MDS_DASHBOARD_CONFIG__ = config;
  localStorage.removeItem(PROVIDER_STORAGE_KEY);
});

afterEach(() => {
  delete window.__MDS_DASHBOARD_CONFIG__;
  global.fetch = originalFetch;
});

test('automatic prefers Mapbox when both managed providers are accessible', async () => {
  global.fetch = jest.fn().mockResolvedValue({ ok: true });
  render(<MapProvider><CurrentMap /></MapProvider>);
  expect(await screen.findByText('mapbox outdoor-v2')).toBeInTheDocument();
});

test('automatic falls back to MapTiler then free and reloads an explicit default', async () => {
  global.fetch = jest.fn(async url => ({ ok: url.includes('api.maptiler.com'), status: 403 }));
  render(<MapProvider><CurrentMap /></MapProvider>);
  expect(await screen.findByText('maptiler outdoor-v2')).toBeInTheDocument();
  act(() => applyDashboardMapSettings({ ...config, REACT_APP_MAPTILER_KEY: 'OtherPublicKey' }));
  expect(await screen.findByText('maptiler outdoor-v2')).toBeInTheDocument();
  act(() => applyDashboardMapSettings({ ...config, REACT_APP_MAPTILER_KEY: '' }));
  expect(await screen.findByText('leaflet outdoor-v2')).toBeInTheDocument();
  act(() => applyDashboardMapSettings({ ...config, REACT_APP_MAP_PROVIDER: 'maptiler' }));
  expect(await screen.findByText('maptiler outdoor-v2')).toBeInTheDocument();
});

test('managed free preference does not contact either credential provider', () => {
  global.fetch = jest.fn();
  window.__MDS_DASHBOARD_CONFIG__ = { ...config, REACT_APP_MAP_PROVIDER: 'leaflet' };
  localStorage.setItem(PROVIDER_STORAGE_KEY, 'maptiler');
  render(<MapProvider><CurrentMap /></MapProvider>);
  expect(screen.getByText('leaflet outdoor-v2')).toBeInTheDocument();
  expect(global.fetch).not.toHaveBeenCalled();
});
