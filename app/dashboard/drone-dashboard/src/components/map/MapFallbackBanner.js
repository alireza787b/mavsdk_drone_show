import React from 'react';
import { Link } from 'react-router-dom';
import { useMapContext } from '../../contexts/MapContext';
import { MAP_PROVIDERS } from '../../config/mapConfig';

export default function MapFallbackBanner() {
  const { provider, selectedProvider, fallbackReason, mapboxToken } = useMapContext();
  if (provider !== MAP_PROVIDERS.LEAFLET || selectedProvider !== MAP_PROVIDERS.MAPBOX || !mapboxToken || !fallbackReason) return null;
  return <div className="mds-map-fallback-banner" role="status">
    <span>Mapbox unavailable · Free map</span>
    <Link to="/runtime-admin#maps">Map settings</Link>
  </div>;
}
