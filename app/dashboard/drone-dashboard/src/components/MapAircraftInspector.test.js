import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { buildAircraftViewModel } from '../features/fleet-overview/fleetViewModel';
import MapAircraftInspector from './MapAircraftInspector';
jest.mock('./AircraftSoftwareStatus', () => () => 'Software');

function renderPanel(onClose) {
  const item = buildAircraftViewModel({ hw_id: '2', pos_id: '8' }, Date.now());
  const drone = { hw_id: '2', displayName: 'Wing', pos_id: '8', follow: '1', position: [null, null, null], noMapFix: true };
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <MapAircraftInspector {...{ item, drone, onClose }} parentName="Scout" />
  </MemoryRouter>);
}

test('one non-modal inspector owns map details and closes on Escape', () => {
  const onClose = jest.fn();
  renderPanel(onClose);
  const panel = screen.getByRole('complementary', { name: 'Aircraft inspector' });
  expect(screen.getByText('Follows Scout')).toBeVisible();
  expect(screen.getByText('H2 · P8')).toBeVisible();
  expect(screen.getByText('Wing')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Close aircraft details' })).toHaveFocus();
  fireEvent.keyDown(panel, { key: 'Escape' });
  expect(onClose).toHaveBeenCalledTimes(1);
});

test('an unmapped selected aircraft remains inspectable without an invented map marker', () => {
  renderPanel(jest.fn());
  expect(screen.getByText('No current trusted position')).toBeVisible();
  expect(screen.getByText('MSL unavailable')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Locate' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Track' })).toBeDisabled();
});
