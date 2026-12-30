import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { useMapContext } from '../contexts/MapContext';
import { MAP_PROVIDERS } from '../config/mapConfig';
import { AircraftMenuProvider } from './AircraftMenu';
import GlobeMapView from './GlobeMapView';

jest.mock('../contexts/MapContext', () => ({ useMapContext: jest.fn() }));
jest.mock('./map/LeafletMapBase', () => ({ center, zoom, children }) => <div data-testid="leaflet-map"
  data-center={JSON.stringify(center)} data-zoom={zoom}>{children}</div>);
const mockEvents = new Map();
const mockTerrainMap = { on: jest.fn(), off: jest.fn(), addSource: jest.fn(), removeSource: jest.fn(),
  setTerrain: jest.fn(), getTerrain: () => ({ source: 'mds-fleet-terrain' }), getSource: jest.fn(),
  isStyleLoaded: () => true, getStyle: () => ({}) };
const mockContainer = { clientWidth: 1200, clientHeight: 600 };
const mockMapbox = { on: (name, fn) => mockEvents.set(name, fn), off: (name) => mockEvents.delete(name),
  fitBounds: jest.fn(), getCenter: () => ({ lat: 38, lng: 53 }), getZoom: () => 12, getBearing: () => 30, getPitch: () => 20,
  jumpTo: jest.fn(), zoomIn: jest.fn(), resize: jest.fn(), getMap: () => mockTerrainMap, getContainer: () => mockContainer };
jest.mock('./map/mapboxRuntime', () => ({ version: 'test' }));
jest.mock('react-map-gl', () => {
  const React = require('react');
  return {
    Map: React.forwardRef(({ children, initialViewState, mapStyle, onError, mapLib }, ref) => {
      React.useImperativeHandle(ref, () => mockMapbox);
      return <div data-testid="mapbox-map" data-camera={JSON.stringify(initialViewState)} data-style={mapStyle} data-library={mapLib?.version}>
        <button type="button" onClick={() => onError({ target: null })}>Simulate map failure</button>{children}
      </div>;
    }),
    Marker: ({ children }) => <div>{children}</div>,
  };
});
jest.mock('./map/mapLibreRenderer', () => ({ ...jest.requireMock('react-map-gl'), mapLib: { version: 'csp' } }));
jest.mock('react-leaflet', () => {
  const map = { invalidateSize: jest.fn(), fitBounds: jest.fn(), panTo: jest.fn() };
  return {
    useMap: () => map,
    Marker: ({ icon, children }) => <span ref={node => { node?.appendChild(icon.options.html); }}>{children}</span>,
  };
});

const drones = ['1', '2'].map((hw_id) => ({ hw_id, operator_alias: hw_id === '2' ? 'Piper' : '', position: [35, 51, 10] }));
const members = [{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1' }];

beforeEach(() => jest.clearAllMocks());

test.each([MAP_PROVIDERS.MAPBOX, MAP_PROVIDERS.LEAFLET])('%s markers offer the same contextual menu and disambiguate overlapping aircraft', (provider) => {
  useMapContext.mockReturnValue({ provider, isMapboxAvailable: true, mapboxToken: 'public-map-token' });
  const onAction = jest.fn();
  const onSelect = jest.fn();
  render(<AircraftMenuProvider scope="globe-map" members={members} onAction={onAction}>
    <GlobeMapView drones={drones} onSelectDrone={onSelect} />
  </AircraftMenuProvider>);
  const first = screen.getByRole('button', { name: 'Open H1 tactical card' });
  const second = screen.getByRole('button', { name: 'Open Piper tactical card' });
  const previous = document.elementsFromPoint;
  document.elementsFromPoint = () => [second, first];
  try {
    fireEvent.contextMenu(second, { clientX: 35, clientY: 51 });
    expect(screen.getByRole('menu', { name: 'Choose aircraft' })).toBeVisible();
    fireEvent.click(screen.getByRole('menuitem', { name: 'H1' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Edit formation…' }));
    expect(onAction).toHaveBeenLastCalledWith('edit', '1');
    expect(onSelect).not.toHaveBeenCalled();

    fireEvent.keyDown(second, { shiftKey: true, key: 'F10' });
    expect(screen.getByRole('menu', { name: 'Actions for H2' })).toBeVisible();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
    expect(onAction).toHaveBeenLastCalledWith('inspect', '2');
  } finally {
    document.elementsFromPoint = previous;
  }
});

test('Leaflet fits the first fix and explicit requests, preserving the camera across gaps', () => {
  useMapContext.mockReturnValue({ provider: MAP_PROVIDERS.LEAFLET });
  const map = require('react-leaflet').useMap();
  const { rerender } = render(<GlobeMapView drones={drones} />);
  expect(map.fitBounds).toHaveBeenCalledTimes(1);
  rerender(<GlobeMapView drones={[]} />);
  rerender(<GlobeMapView drones={drones.slice(0, 1)} />);
  expect(map.fitBounds).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByLabelText('Fit map to live fleet'));
  expect(map.fitBounds).toHaveBeenCalledTimes(2);
});


test('Mapbox startup failure keeps the inspected aircraft visible in Free map', () => {
  useMapContext.mockReturnValue({ provider: MAP_PROVIDERS.MAPBOX, isMapboxAvailable: true, mapboxToken: 'public-map-token' });
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <GlobeMapView drones={drones} selectedDroneId="2" />
  </MemoryRouter>);
  expect(screen.getByTestId('mapbox-map')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Simulate map failure' }));
  expect(screen.queryByTestId('mapbox-map')).toBeNull();
  expect(screen.getByRole('status')).toHaveTextContent('Mapbox unavailable · Free map');
  expect(screen.getByRole('button', { name: 'Open Piper tactical card' })).toHaveClass('is-inspected');
});


test('basemap and provider changes keep the current camera and inspected marker', () => {
  const settings = { provider: MAP_PROVIDERS.MAPBOX, isMapboxAvailable: true, mapboxToken: 'public-map-token', setProvider: jest.fn() };
  useMapContext.mockReturnValue(settings);
  const tree = (active = true) => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <GlobeMapView drones={drones} selectedDroneId="2" active={active} />
  </MemoryRouter>;
  const view = render(tree());
  fireEvent.click(screen.getByRole('button', { name: 'Layers' }));
  fireEvent.change(screen.getByLabelText('Basemap'), { target: { value: 'outdoors-v12' } });
  expect(screen.getByTestId('mapbox-map')).toHaveAttribute('data-style', 'mapbox://styles/mapbox/outdoors-v12');
  expect(mockMapbox.fitBounds).toHaveBeenCalledTimes(1);
  view.rerender(tree(false));
  view.rerender(tree(true));
  expect(mockMapbox.resize).toHaveBeenCalledTimes(2);
  expect(mockMapbox.fitBounds).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Reset north and pitch' }));
  expect(mockMapbox.jumpTo).toHaveBeenCalledWith({ bearing: 0, pitch: 0 });
  fireEvent.click(screen.getByRole('button', { name: 'Zoom in' }));
  expect(mockMapbox.zoomIn).toHaveBeenCalledTimes(1);
  act(() => mockEvents.get('moveend')?.());
  fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'leaflet' } });
  expect(settings.setProvider).toHaveBeenCalledWith('leaflet');
  useMapContext.mockReturnValue({ ...settings, provider: MAP_PROVIDERS.LEAFLET });
  view.rerender(tree());
  expect(screen.getByTestId('leaflet-map')).toHaveAttribute('data-center', '[38,53]');
  expect(screen.getByTestId('leaflet-map')).toHaveAttribute('data-zoom', '13');
  expect(require('react-leaflet').useMap().fitBounds).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Open Piper tactical card' })).toHaveClass('is-inspected');
});

test('locates and tracks live positions and releases tracking through a manual gesture', () => {
  useMapContext.mockReturnValue({ provider: MAP_PROVIDERS.LEAFLET });
  const onTrack = jest.fn();
  const map = require('react-leaflet').useMap();
  const { rerender } = render(<GlobeMapView drones={drones} onTrack={onTrack} />);
  rerender(<GlobeMapView drones={drones} onTrack={onTrack} locate={{ id: '2' }} />);
  expect(map.panTo).toHaveBeenLastCalledWith([35, 51], { animate: false });
  rerender(<GlobeMapView drones={[drones[0], { ...drones[1], position: [36, 52, 10] }]} onTrack={onTrack} tracking="2" />);
  expect(map.panTo).toHaveBeenLastCalledWith([36, 52], { animate: false });
  fireEvent.wheel(screen.getByTestId('leaflet-map'));
  expect(onTrack).toHaveBeenLastCalledWith(null);
});


test('MapTiler offers its own styles and only requests terrain when enabled', () => {
  useMapContext.mockReturnValue({ provider: MAP_PROVIDERS.MAPTILER, isMapTilerAvailable: true, maptilerToken: 'test-maptiler-key' });
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <GlobeMapView drones={drones} />
  </MemoryRouter>);
  expect(screen.getByTestId('mapbox-map')).toHaveAttribute('data-library', 'csp');
  expect(screen.getByTestId('mapbox-map')).toHaveAttribute('data-style', 'https://api.maptiler.com/maps/hybrid/style.json?key=test-maptiler-key');
  expect(screen.getByRole('link', { name: 'MapTiler' })).toHaveAttribute('href', 'https://www.maptiler.com/');
  expect(mockTerrainMap.addSource).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Layers' }));
  fireEvent.change(screen.getByLabelText('Basemap'), { target: { value: 'outdoor-v2' } });
  expect(screen.getByTestId('mapbox-map')).toHaveAttribute('data-style', 'https://api.maptiler.com/maps/outdoor-v2/style.json?key=test-maptiler-key');
  fireEvent.click(screen.getByLabelText('3D terrain'));
  expect(mockTerrainMap.addSource).toHaveBeenCalledWith('mds-fleet-terrain', expect.objectContaining({
    type: 'raster-dem', url: 'https://api.maptiler.com/tiles/terrain-rgb-v2/tiles.json?key=test-maptiler-key',
  }));
  expect(mockTerrainMap.setTerrain).toHaveBeenCalledWith({ source: 'mds-fleet-terrain', exaggeration: 1 });
  expect(mockMapbox.jumpTo).toHaveBeenCalledWith({ pitch: 45 });
});

test('responsive reflow fits a fleet until the operator changes the camera', () => {
  const previous = global.ResizeObserver;
  let resize;
  global.ResizeObserver = class { constructor(callback) { resize = callback; } observe() {} disconnect() {} };
  useMapContext.mockReturnValue({ provider: MAP_PROVIDERS.MAPBOX, isMapboxAvailable: true, mapboxToken: 'public-map-token' });
  const view = render(<GlobeMapView drones={drones} />);
  try {
    expect(mockMapbox.fitBounds).toHaveBeenCalledTimes(1);
    mockContainer.clientWidth = 390;
    act(() => resize());
    expect(mockMapbox.fitBounds).toHaveBeenCalledTimes(2);
    act(() => mockEvents.get('dragstart')({ originalEvent: {} }));
    mockContainer.clientWidth = 320;
    act(() => resize());
    expect(mockMapbox.fitBounds).toHaveBeenCalledTimes(2);
    expect(mockMapbox.resize).toHaveBeenCalledTimes(3);
  } finally {
    view.unmount();
    mockContainer.clientWidth = 1200;
    global.ResizeObserver = previous;
  }
});

test('terrain selected after style.load but before idle is applied when tiles finish', () => {
  useMapContext.mockReturnValue({ provider: MAP_PROVIDERS.MAPTILER, isMapTilerAvailable: true, maptilerToken: 'test-maptiler-key' });
  const busy = jest.spyOn(mockTerrainMap, 'isStyleLoaded').mockReturnValue(false);
  try {
    const view = render(<MemoryRouter><GlobeMapView drones={drones} /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Layers' }));
    fireEvent.click(screen.getByLabelText('3D terrain'));
    const idle = mockTerrainMap.on.mock.calls.find(([event]) => event === 'idle')[1];
    expect(mockTerrainMap.addSource).not.toHaveBeenCalled();
    act(() => idle());
    expect(mockTerrainMap.setTerrain).toHaveBeenCalledTimes(1);
    view.unmount();
    expect(mockTerrainMap.off).toHaveBeenCalledWith('idle', idle);
  } finally {
    busy.mockRestore();
  }
});
