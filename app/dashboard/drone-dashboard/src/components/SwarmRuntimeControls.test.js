import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import SwarmRuntimeControls from './SwarmRuntimeControls';
jest.mock('./SwarmOperations', () => ({ showMap, aircraftIntent, onAircraftIntentConsumed, onDesignAction }) => (
  <div>
    {showMap ? 'Shared operations with live map' : 'Shared operations'}
    {aircraftIntent && <button onClick={onAircraftIntentConsumed}>{`${aircraftIntent.action} D${aircraftIntent.id}`}</button>}
    {onDesignAction && <button onClick={() => onDesignAction('follow', '2')}>Follow in Design</button>}
  </div>
));
test('the dedicated page shares the operator workflow rather than design selection', () => {
  render(<SwarmRuntimeControls selectedDroneId="2" selectedClusterId="all" />);
  expect(screen.getByText('Shared operations')).toBeInTheDocument();
  expect(screen.queryByText('Shared operations with live map')).not.toBeInTheDocument();
});


test('the runtime entry forwards only the explicit aircraft action to the shared workspace', () => {
  const consume = jest.fn(), openDesign = jest.fn();
  render(<SwarmRuntimeControls aircraftIntent={{ action: 'jog', id: '2' }}
    onAircraftIntentConsumed={consume} onDesignAction={openDesign} />);
  fireEvent.click(screen.getByRole('button', { name: 'jog D2' }));
  expect(consume).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Follow in Design' }));
  expect(openDesign).toHaveBeenCalledWith('follow', '2');
});
