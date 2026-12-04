import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import FleetMap from './FleetMap';

const mockMap = { fitBounds: jest.fn(), invalidateSize: jest.fn(), getMaxZoom: () => 22 };
jest.mock('react-leaflet', () => ({ useMap: () => mockMap, CircleMarker: ({ children }) => <span>{children}</span>, Tooltip: ({ children }) => <span>{children}</span> }));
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
