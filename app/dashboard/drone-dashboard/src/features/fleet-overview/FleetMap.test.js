import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import FleetMap from './FleetMap';
import { AircraftMenuProvider } from '../../components/AircraftMenu';

const mockMap = { fitBounds: jest.fn(), invalidateSize: jest.fn() };
jest.mock('react-leaflet', () => ({
  useMap: () => mockMap,
  Marker: ({ icon, children, interactive = true }) => <span data-testid={interactive ? 'aircraft-marker' : 'expected-position'}
    ref={node => { node?.appendChild(icon.options.html); }}>{children}</span>,
  Polyline: () => <span data-testid="spacing-line" />,
}));
jest.mock('../../components/map/LeafletMapBase', () => ({ children }) => <div>{children}</div>);
jest.mock('../../contexts/MapContext', () => ({ useMapContext: () => ({ provider: 'leaflet' }) }));
jest.mock('../../hooks/useFetch', () => () => ({ data: null }));
jest.mock('react-map-gl', () => ({}));

const aircraft = (id, latitude = 35, longitude = 51, current = true) => ({ id, label: `Aircraft ${id}`, position: { latitude, longitude, current } });
const router = (child) => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>{child}</MemoryRouter>;
const tree = (rows) => router(<FleetMap aircraft={rows} selectedIds={new Set(['1'])} onInspect={jest.fn()} />);

beforeEach(() => jest.clearAllMocks());

test('fits available aircraft once and uses the latest positions when Fit is requested', () => {
  const view = render(tree([]));
  expect(mockMap.fitBounds).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Fit aircraft' })).toBeDisabled();
  view.rerender(tree([aircraft('1'), aircraft('2', 35.00001)]));
  expect(mockMap.fitBounds).toHaveBeenCalledTimes(1);
  expect(mockMap.fitBounds.mock.calls[0][1]).toMatchObject({ maxZoom: 22, animate: false });
  view.rerender(tree([]));
  view.rerender(tree([aircraft('1', 35.01), aircraft('2', 35.02), aircraft('3', 0, 0, false)]));
  expect(mockMap.fitBounds).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Fit aircraft' }));
  expect(mockMap.fitBounds).toHaveBeenCalledTimes(2);
  const bounds = mockMap.fitBounds.mock.calls[1][0];
  expect(bounds.getSouth()).toBe(35.01);
  expect(bounds.getNorth()).toBe(35.02);
});

test.each([[ [aircraft('1')] ], [ [aircraft('1'), aircraft('2')] ]])('one or coincident point(s) fit at a sensible context zoom', (rows) => {
  render(tree(rows));
  expect(mockMap.fitBounds.mock.calls[0][1]).toMatchObject({ maxZoom: 17 });
});

test('opens Globe separately and links Layers to map settings', () => {
  render(tree([aircraft('1')]));
  const link = screen.getByRole('link', { name: '3D / Globe (new tab)' });
  expect(link).toHaveAttribute('href', '/globe-view');
  expect(link).toHaveAttribute('target', '_blank');
  fireEvent.click(screen.getByRole('button', { name: 'Layers' }));
  expect(screen.getByRole('link', { name: 'Map settings' })).toHaveAttribute('href', '/runtime-admin#maps');
  expect(screen.getByLabelText('Basemap')).toBeInTheDocument();
  expect(screen.getByLabelText('Paths')).not.toBeChecked();
  expect(screen.queryByRole('status')).toBeNull();
});

test('map context menu disambiguates overlapping aircraft by identity', () => {
  const onAction = jest.fn();
  render(router(<AircraftMenuProvider scope="map" members={[{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1' }]} onAction={onAction}>
    <FleetMap aircraft={[aircraft('1'), aircraft('2')]} selectedIds={new Set(['1'])} />
  </AircraftMenuProvider>));
  const markers = screen.getAllByRole('button', { name: /Inspect Aircraft/ });
  expect(markers[0]).toHaveClass('is-recipient');
  expect(markers[1]).not.toHaveClass('is-recipient');
  const previous = document.elementsFromPoint;
  document.elementsFromPoint = () => markers;
  try {
    fireEvent.contextMenu(markers[1], { clientX: 35, clientY: 51 });
    expect(screen.getByRole('menu', { name: 'Choose aircraft' })).toBeVisible();
    fireEvent.click(screen.getByRole('menuitem', { name: 'H1' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
    expect(onAction).toHaveBeenCalledWith('inspect', '1');
  } finally { document.elementsFromPoint = previous; }
});

test('spacing in Layers marks expected follower positions without adding an interactive marker', () => {
  const rows = [aircraft('1'), aircraft('2', 36)];
  const formationById = new Map([['1', { follow: '0' }], ['2', { follow: '1' }]]);
  const focusedCluster = { id: '1', drones: rows };
  const spacing = new Map([['2', { lat: 35.5, lon: 51, distanceM: 4.1 }]]);
  const onToggleSpacing = jest.fn();
  render(router(<FleetMap aircraft={rows} selectedIds={new Set()} formationById={formationById} focusedCluster={focusedCluster}
    spacing={spacing} showSpacing onToggleSpacing={onToggleSpacing} />));
  expect(screen.getAllByRole('button', { name: /Inspect Aircraft/ })).toHaveLength(2);
  expect(screen.getByTestId('expected-position')).toBeInTheDocument();
  expect(screen.getAllByTestId('spacing-line')).toHaveLength(2);
  fireEvent.click(screen.getByRole('button', { name: 'Layers' }));
  expect(screen.getByLabelText('Spacing')).toBeChecked();
  fireEvent.click(screen.getByLabelText('Spacing'));
  expect(onToggleSpacing).toHaveBeenCalledTimes(1);
});

test('fullscreen fallback scopes the map and returns it to Overview', () => {
  render(tree([aircraft('1')]));
  const map = screen.getByRole('region', { name: 'Aircraft map' });
  fireEvent.click(screen.getByRole('button', { name: 'Fullscreen' }));
  expect(map).toHaveClass('view-fullscreen');
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(map).not.toHaveClass('view-fullscreen');
});
