import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { useMapContext } from '../contexts/MapContext';
import { MAP_PROVIDERS } from '../config/mapConfig';
import { AircraftMenuProvider } from './AircraftMenu';
import GlobeMapView from './GlobeMapView';

jest.mock('../contexts/MapContext', () => ({ useMapContext: jest.fn() }));
jest.mock('./map/MapFallbackBanner', () => () => null);
jest.mock('./map/MapProviderToggle', () => () => null);
jest.mock('./map/LeafletMapBase', () => ({ children }) => <div>{children}</div>);
jest.mock('./MapAircraftInspector', () => () => null);
jest.mock('react-map-gl', () => ({
  Map: require('react').forwardRef(({ children }, ref) => <div ref={ref}>{children}</div>),
  Marker: ({ children }) => <div>{children}</div>,
}));
jest.mock('react-leaflet', () => {
  const React = require('react');
  const map = { invalidateSize: jest.fn(), fitBounds: jest.fn() };
  return {
    useMap: () => map,
    Marker: React.forwardRef((_props, ref) => {
      const element = React.useRef();
      React.useImperativeHandle(ref, () => ({ getElement: () => element.current }));
      return <button ref={element} type="button" />;
    }),
  };
});

const drones = ['1', '2'].map((hw_id) => ({ hw_id, operator_alias: hw_id === '2' ? 'Piper' : '', position: [35, 51, 10] }));
const members = [{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1' }];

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
