import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import StationMapSettings from './StationMapSettings';
import { fetchGcsResource, putGcsResource } from '../../services/gcsApiService';

jest.mock('../../services/gcsApiService', () => ({
  GCS_ROUTE_KEYS: { mapSettings: 'mapSettings' },
  fetchGcsResource: jest.fn(),
  putGcsResource: jest.fn(),
}));

const current = {
  revision: 'a'.repeat(64), provider: 'auto', default_layer: 'esriSatellite', mapbox_style: 'satellite-streets-v12',
  maptiler_style: 'hybrid', token_configured: true, maptiler_key_configured: false, writable: true,
};
const activeConfig = {
  REACT_APP_MAP_PROVIDER: 'maptiler', REACT_APP_MAP_DEFAULT_LAYER: 'osm',
  REACT_APP_MAPBOX_ACCESS_TOKEN: 'pk.retained', REACT_APP_MAPBOX_DEFAULT_STYLE: 'satellite-streets-v12',
  REACT_APP_MAPTILER_KEY: 'PublicFixture123', REACT_APP_MAPTILER_DEFAULT_STYLE: 'outdoor-v2',
};
const saved = {
  ...current, revision: 'b'.repeat(64), provider: 'maptiler', default_layer: 'osm', maptiler_style: 'outdoor-v2',
  maptiler_key_configured: true,
};
const originalFetch = global.fetch;

function renderMaps(isAdmin = true) {
  return render(<MemoryRouter initialEntries={['/runtime-admin#maps']}
    future={{ v7_relativeSplatPath: true, v7_startTransition: true }}>
    <StationMapSettings isAdmin={isAdmin} authEnabled />
  </MemoryRouter>);
}

beforeEach(() => {
  fetchGcsResource.mockResolvedValue({ data: current });
  putGcsResource.mockResolvedValue({ data: saved });
  global.fetch = jest.fn();
});

afterEach(() => {
  jest.resetAllMocks();
  global.fetch = originalFetch;
  delete window.__MDS_DASHBOARD_CONFIG__;
});

test('tests MapTiler in the browser and verifies the served settings after saving', async () => {
  fetchGcsResource.mockResolvedValueOnce({ data: current }).mockResolvedValueOnce({ data: saved });
  global.fetch.mockResolvedValueOnce({ ok: true }).mockResolvedValueOnce({ ok: true,
    text: async () => `window.__MDS_DASHBOARD_CONFIG__=${JSON.stringify(activeConfig)};\n` });
  renderMaps();
  fireEvent.change(await screen.findByLabelText('Default provider'), { target: { value: 'maptiler' } });
  fireEvent.change(screen.getByLabelText('Free map layer'), { target: { value: 'osm' } });
  fireEvent.change(screen.getByLabelText('MapTiler style'), { target: { value: 'outdoor-v2' } });
  fireEvent.change(screen.getByLabelText('Public MapTiler API key'), { target: { value: 'PublicFixture123' } });
  expect(screen.queryByLabelText('Public Mapbox token')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Test connection' }));
  expect(await screen.findByText('MapTiler is reachable from this browser.')).toBeInTheDocument();
  expect(global.fetch).toHaveBeenCalledWith('https://api.maptiler.com/maps/outdoor-v2/style.json?key=PublicFixture123',
    expect.objectContaining({ credentials: 'omit' }));
  expect(putGcsResource).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: /^save$/i }));
  expect(await screen.findByText('Map settings saved and verified.')).toBeInTheDocument();
  expect(putGcsResource).toHaveBeenCalledWith('mapSettings', {
    revision: current.revision, provider: 'maptiler', default_layer: 'osm', mapbox_style: 'satellite-streets-v12',
    maptiler_style: 'outdoor-v2', maptiler_key: 'PublicFixture123',
  }, expect.any(Object));
  expect(window.__MDS_DASHBOARD_CONFIG__).toEqual(activeConfig);
  expect(screen.getByLabelText('Public MapTiler API key')).toHaveValue('');
});

test('leaves a 409 pending review until the operator explicitly reloads', async () => {
  putGcsResource.mockRejectedValueOnce({ response: { status: 409 } });
  renderMaps();
  fireEvent.change(await screen.findByLabelText('Free map layer'), { target: { value: 'osm' } });
  fireEvent.click(screen.getByRole('button', { name: /^save$/i }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Reload the settings');
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
  expect(fetchGcsResource).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Reload settings' }));
  await waitFor(() => expect(screen.getByLabelText('Free map layer')).toHaveValue('esriSatellite'));
  expect(putGcsResource).toHaveBeenCalledTimes(1);
});

test('does not request the admin API for an operator', () => {
  renderMaps(false);
  expect(screen.getByText('An administrator can change the station defaults.')).toBeInTheDocument();
  expect(fetchGcsResource).not.toHaveBeenCalled();
});
