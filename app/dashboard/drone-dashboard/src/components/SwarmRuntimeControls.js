import React from 'react';
import SwarmOperations from './SwarmOperations';

// The dedicated workspace owns the authoritative saved-cluster control flow.
export default function SwarmRuntimeControls({ aircraftIntent, onAircraftIntentConsumed, onDesignAction }) {
  return <SwarmOperations aircraftIntent={aircraftIntent} onAircraftIntentConsumed={onAircraftIntentConsumed}
    onDesignAction={onDesignAction} />;
}
