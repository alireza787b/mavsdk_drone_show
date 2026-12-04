import React from 'react';
import { render, screen } from '@testing-library/react';
import LeafletMapBase from './LeafletMapBase';
import { LEAFLET_DEFAULTS, TILE_LAYERS } from '../../config/mapConfig';

jest.mock('react-leaflet', () => ({
  MapContainer: ({ maxZoom, children }) => <div data-testid="map" data-max-zoom={maxZoom}>{children}</div>,
  TileLayer: ({ maxNativeZoom, maxZoom }) => <span data-testid="tiles" data-native={maxNativeZoom} data-max-zoom={maxZoom} />,
  useMapEvents: () => null,
}));

test.each(Object.keys(TILE_LAYERS))('%s caps tile requests at native zoom while supporting map overzoom', (layer) => {
  render(<LeafletMapBase defaultLayer={layer} />);
  expect(screen.getByTestId('map')).toHaveAttribute('data-max-zoom', String(LEAFLET_DEFAULTS.maxZoom));
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-max-zoom', String(LEAFLET_DEFAULTS.maxZoom));
  expect(screen.getByTestId('tiles')).toHaveAttribute('data-native', String(TILE_LAYERS[layer].maxNativeZoom));
  expect(TILE_LAYERS[layer].maxNativeZoom).toBeLessThan(LEAFLET_DEFAULTS.maxZoom);
});
