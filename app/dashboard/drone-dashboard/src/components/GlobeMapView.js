import React from 'react';
import FleetMapSurface from './map/FleetMapSurface';
import { aircraftName } from '../utilities/aircraftName';

export default function GlobeMapView({ drones, selectedDroneId, onSelectDrone, trajectoryPaths, showTrajectories,
  onToggleTrajectories, ...camera }) {
  const points = drones.filter(drone => !drone.noMapFix && Number.isFinite(drone.position?.[0]) && Number.isFinite(drone.position?.[1])).map(drone => {
    const id = String(drone.hw_id);
    const label = drone.displayName || aircraftName(drone);
    return { id, lat: drone.position[0], lon: drone.position[1], label,
      accessibleName: `Open ${label} tactical card${drone.delayed ? ` · ${drone.delayed}` : ''}`,
      color: drone.marker_color, recipient: drone.recipient, selected: String(selectedDroneId) === id,
      attention: drone.runtime_indicator_class === 'lost', delayed: drone.delayed, heading: drone.heading,
      follow: drone.follow == null ? null : String(drone.follow) };
  });
  return <FleetMapSurface {...camera} points={points} onInspect={onSelectDrone}
    paths={trajectoryPaths} showPaths={showTrajectories} onTogglePaths={onToggleTrajectories} />;
}
