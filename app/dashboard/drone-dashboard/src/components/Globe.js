import React from 'react';
import { aircraftName } from '../utilities/aircraftName';
import LiveMetricScene from './LiveMetricScene';

export default function Globe({ drones, selectedDroneId, onSelectDrone, ...scene }) {
  const rows = drones.map(drone => {
    const [lat, lon, alt] = drone.noMapFix ? [] : drone.position;
    return {
      id: String(drone.hw_id), name: drone.displayName || aircraftName(drone, drones),
      lat, lon, alt, yaw: drone.heading, follow: String(drone.follow), target: drone.recipient, delayed: drone.delayed,
      color: drone.marker_color,
    };
  });
  return <LiveMetricScene {...scene} rows={rows} selected={selectedDroneId} onSelect={onSelectDrone} />;
}
