import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { AircraftMenuProvider } from './AircraftMenu';
import Globe from './Globe';

test('right-clicking an overlapping projected aircraft opens the identity chooser without inspecting it', async () => {
  const drones = ['1', '2'].map((hw_id) => ({ hw_id, position: [35, 51, 10] }));
  const members = [{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1' }];
  const onAction = jest.fn();
  const onSelect = jest.fn();
  render(<AircraftMenuProvider scope="globe" members={members} onAction={onAction}>
    <Globe drones={drones} onSelectDrone={onSelect} />
  </AircraftMenuProvider>);
  const first = await screen.findByRole('button', { name: 'H1' });
  const second = screen.getByRole('button', { name: 'H2' });
  const previous = document.elementsFromPoint;
  document.elementsFromPoint = () => [second, first];
  try {
    fireEvent.pointerDown(second, { button: 2, pointerType: 'mouse' });
    fireEvent.contextMenu(second, { clientX: 50, clientY: 50 });
    expect(screen.getByRole('menu', { name: 'Choose aircraft' })).toBeVisible();
    fireEvent.click(screen.getByRole('menuitem', { name: 'H1' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
    expect(onAction).toHaveBeenCalledWith('inspect', '1');
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(second);
    expect(onSelect).not.toHaveBeenCalled();
    expect(screen.getByRole('menu', { name: 'Choose aircraft' })).toBeVisible();
  } finally {
    document.elementsFromPoint = previous;
  }
});

test('unlocated aircraft keep their roster identity without fabricated 3D targets', async () => {
  const valid = { hw_id: '1', position: [35, 51, 10] };
  const lost = { hw_id: '2', position: [35, 51, 15], noMapFix: true };
  const scene = drones => <Globe drones={drones} onSelectDrone={jest.fn()} />;
  const { rerender } = render(scene([lost]));
  expect(screen.getByText('No current 3D positions')).toBeVisible();
  rerender(scene([valid, lost]));
  expect(await screen.findByRole('button', { name: 'H1' })).toBeVisible();
  expect(screen.queryByRole('button', { name: /H2/ })).not.toBeInTheDocument();
  rerender(scene([{ ...valid, noMapFix: true }, lost]));
  expect(screen.queryByRole('button', { name: /H1/ })).not.toBeInTheDocument();
});

test('renders the assigned origin and only uses the 2D fix in Top when MSL is missing', () => {
  const valid = { hw_id: '1', position: [35, 51, 10] };
  const horizontal = { hw_id: '2', position: [35.00005, 51, null] };
  render(<Globe drones={[valid, horizontal]} origin={{ lat: 35, lon: 51, alt: 10 }} />);
  expect(screen.getByRole('img', { name: 'Station origin' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'H2' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Top' }));
  expect(screen.getByRole('button', { name: 'H2' })).toBeVisible();
});
