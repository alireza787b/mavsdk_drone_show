import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import FleetMap from './FleetMap';
import { AircraftMenuProvider } from '../../components/AircraftMenu';

const mockPoint = (x, y) => ({ x, y, distanceTo: (other) => Math.hypot(x - other.x, y - other.y) });
const mockMap = { fitBounds: jest.fn(), invalidateSize: jest.fn(), getMaxZoom: () => 22,
  latLngToContainerPoint: ([lat, lon]) => mockPoint(lat, lon), mouseEventToContainerPoint: ({ clientX, clientY }) => mockPoint(clientX, clientY) };
jest.mock('react-leaflet', () => {
  const React = require('react');
  return {
    useMap: () => mockMap,
    CircleMarker: React.forwardRef(({ children, interactive = true }, ref) => {
      const element = React.useRef();
      React.useImperativeHandle(ref, () => ({ getElement: () => element.current }));
      return <span ref={element} data-testid={interactive ? 'aircraft-marker' : 'expected-position'}>{children}</span>;
    }),
    Polyline: () => <span data-testid="spacing-line" />,
    Tooltip: ({ children }) => <span>{children}</span>,
  };
});
jest.mock('../../components/map/LeafletMapBase', () => ({ children }) => <div>{children}</div>);

const aircraft = (id, latitude = 35, longitude = 51, current = true) => ({ id, label: `Aircraft ${id}`, position: { latitude, longitude, current } });
const tree = (rows) => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <FleetMap aircraft={rows} selectedIds={new Set(['1'])} onInspect={jest.fn()} onShowUnmapped={jest.fn()} />
</MemoryRouter>;

beforeEach(() => jest.clearAllMocks());

test('fits available distinct coordinates at the map maximum; updates never refit unless explicitly requested', () => {
  const view = render(tree([]));
  expect(mockMap.fitBounds).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Fit aircraft' })).toBeDisabled();
  view.rerender(tree([aircraft('1'), aircraft('2', 35.00001)]));
  expect(mockMap.fitBounds).toHaveBeenCalledTimes(1);
  expect(mockMap.fitBounds.mock.calls[0][1]).toMatchObject({ maxZoom: 22, animate: false });
  view.rerender(tree([aircraft('1', 35.01), aircraft('2', 35.02), aircraft('3', 0, 0, false)]));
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
  expect(mockMap.fitBounds).toHaveBeenCalledTimes(1);
  expect(mockMap.fitBounds.mock.calls[0][1]).toMatchObject({ maxZoom: 17 });
});

test('opens the existing globe separately without replacing map state', () => {
  render(tree([aircraft('1')]));
  const link = screen.getByRole('link', { name: '3D / Globe (new tab)' });
  expect(link).toHaveAttribute('href', '/globe-view');
  expect(link).toHaveAttribute('target', '_blank');
});

test('map context menu disambiguates overlapping aircraft by identity', () => {
  const onAction = jest.fn();
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <AircraftMenuProvider scope="map" members={[{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1' }]} onAction={onAction}>
      <FleetMap aircraft={[aircraft('1'), aircraft('2')]} selectedIds={new Set(['1'])} />
    </AircraftMenuProvider>
  </MemoryRouter>);
  fireEvent.contextMenu(screen.getAllByRole('button', { name: /Inspect Aircraft/ })[1], { clientX: 35, clientY: 51 });
  expect(screen.getByRole('menu', { name: 'Choose aircraft' })).toBeVisible();
  fireEvent.click(screen.getByRole('menuitem', { name: 'H1' }));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
  expect(onAction).toHaveBeenCalledWith('inspect', '1');
});

test('spacing marks expected follower positions without adding an interactive marker', () => {
  const rows = [aircraft('1'), aircraft('2', 36)];
  const formationById = new Map([['1', { follow: '0' }], ['2', { follow: '1' }]]);
  const focusedCluster = { id: '1', drones: rows };
  const spacing = new Map([['2', { lat: 35.5, lon: 51, distanceM: 4.1 }]]);
  const onToggleSpacing = jest.fn();
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <FleetMap aircraft={rows} selectedIds={new Set()} formationById={formationById} focusedCluster={focusedCluster}
      spacing={spacing} showSpacing onToggleSpacing={onToggleSpacing} />
  </MemoryRouter>);
  expect(screen.getAllByRole('button', { name: /Inspect Aircraft/ })).toHaveLength(2);
  expect(screen.getByTestId('expected-position')).toBeInTheDocument();
  expect(screen.getAllByTestId('spacing-line')).toHaveLength(2);
  expect(screen.queryByText(/4.1 m/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Hide spacing', pressed: true }));
  expect(onToggleSpacing).toHaveBeenCalledTimes(1);
});
