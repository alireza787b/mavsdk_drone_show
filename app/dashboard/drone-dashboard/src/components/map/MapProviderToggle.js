import React from 'react';
import { useMapContext } from '../../contexts/MapContext';
import { MAP_PROVIDERS } from '../../config/mapConfig';

export default function MapProviderToggle() {
  const { provider, setProvider, isMapboxAvailable, mapboxToken } = useMapContext();
  if (!isMapboxAvailable || !mapboxToken) return null;
  return <label className="mds-provider-toggle">Provider
    <select value={provider === MAP_PROVIDERS.MAPBOX ? MAP_PROVIDERS.MAPBOX : MAP_PROVIDERS.LEAFLET} onChange={event => setProvider(event.target.value)}>
      <option value={MAP_PROVIDERS.MAPBOX}>Mapbox</option>
      <option value={MAP_PROVIDERS.LEAFLET}>Free map</option>
    </select>
  </label>;
}
