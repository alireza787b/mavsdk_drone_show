import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { AircraftMenuProvider } from './AircraftMenu';
import Globe from './Globe';

jest.mock('@react-three/fiber', () => {
  const React = require('react');
  const { Matrix4 } = require('three');
  const camera = { matrixWorldInverse: new Matrix4(), projectionMatrix: new Matrix4() };
  return {
    Canvas: ({ children }) => React.Children.toArray(children).filter((child) => child.props.onScreenAnchors),
    useThree: () => ({ camera, size: { width: 100, height: 100 } }),
    useFrame: (frame) => React.useEffect(() => { frame(); }, [frame]),
  };
});
jest.mock('@react-three/drei', () => ({ OrbitControls: () => null, Stars: () => null }));
jest.mock('./Environment', () => () => null);
jest.mock('./GlobeControlBox', () => () => null);
jest.mock('./MapAircraftInspector', () => () => null);
jest.mock('../useElevation', () => () => null);
jest.mock('../utilities/utilities', () => ({ getElevation: () => Promise.resolve(0), llaToLocal: () => [0, 0, 0] }));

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
    fireEvent.click(screen.getByRole('menuitem', { name: 'D1' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
    expect(onAction).toHaveBeenCalledWith('inspect', '1');
    expect(onSelect).not.toHaveBeenCalled();
    fireEvent.click(second);
    expect(onSelect).toHaveBeenCalledWith('2');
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
