import React from 'react';
import { act, render, screen } from '@testing-library/react';
import LeafletMapBase from './LeafletMapBase';
import { LEAFLET_DEFAULTS, TILE_LAYERS } from '../../config/mapConfig';

let mockTileEvents;

jest.mock('react-leaflet', () => ({
  MapContainer: ({ maxZoom, children }) => <div data-testid="map" data-max-zoom={maxZoom}>{children}</div>,
  TileLayer: ({ maxNativeZoom, maxZoom, url, eventHandlers }) => {
    mockTileEvents = eventHandlers;
    return <span data-testid="tiles" data-native={maxNativeZoom} data-max-zoom={maxZoom} data-url={url} />;
  },
  useMapEvents: () => null,
}));

test.each(Object.keys(TILE_LAYERS))('%s caps tile requests at native zoom while supporting map overzoom', (layer) => {
  render(<LeafletMapBase defaultLayer={layer} />);
  expect(screen.getByTestId('map')).toHaveAttribute('data-max-zoom', String(LEAFLET_DEFAULTS.maxZoom));
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-max-zoom', String(LEAFLET_DEFAULTS.maxZoom));
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-native', String(TILE_LAYERS[layer].maxNativeZoom));
  expect(TILE_LAYERS[layer].maxNativeZoom).toBeLessThan(LEAFLET_DEFAULTS.maxZoom);
});


test('switches on an unavailable layer, reports a second outage and retains the requested layer for retry', () => {
  const onTileStatus = jest.fn();
  const tree = (layerAttempt) => <LeafletMapBase defaultLayer="esriSatellite" layerAttempt={layerAttempt} onTileStatus={onTileStatus} />;
  const view = render(tree(0));
  act(() => { mockTileEvents.tileload(); mockTileEvents.tileerror(); mockTileEvents.load(); });
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-url', TILE_LAYERS.esriSatellite.url);
  act(() => { mockTileEvents.loading(); mockTileEvents.tileerror(); mockTileEvents.load(); });
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-url', TILE_LAYERS.osm.url);
  expect(onTileStatus).toHaveBeenLastCalledWith({ key: 'osm', request: 'esriSatellite', failed: false });
  act(() => { mockTileEvents.loading(); mockTileEvents.tileerror(); mockTileEvents.load(); });
  expect(onTileStatus).toHaveBeenLastCalledWith({ key: 'osm', request: 'esriSatellite', failed: true });
  view.rerender(tree(1));
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-url', TILE_LAYERS.esriSatellite.url);
  expect(onTileStatus).toHaveBeenLastCalledWith({ key: 'esriSatellite', request: 'esriSatellite', failed: false });
});

test('backs off a basemap with no tile response and cancels the timer on unmount', () => {
  jest.useFakeTimers();
  const onTileStatus = jest.fn();
  const view = render(<LeafletMapBase defaultLayer="esriSatellite" onTileStatus={onTileStatus} />);
  try {
    act(() => mockTileEvents.loading());
    act(() => jest.advanceTimersByTime(12000));
    expect(onTileStatus).toHaveBeenLastCalledWith({ key: 'osm', request: 'esriSatellite', failed: false });
    act(() => mockTileEvents.loading());
    const calls = onTileStatus.mock.calls.length;
    view.unmount();
    act(() => jest.advanceTimersByTime(12000));
    expect(onTileStatus).toHaveBeenCalledTimes(calls);
  } finally { jest.useRealTimers(); }
});
