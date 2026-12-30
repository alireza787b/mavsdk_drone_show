import React, { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Marker } from 'react-leaflet';
import L from 'leaflet';
import { FaExclamationTriangle, FaLocationArrow } from 'react-icons/fa';
import { useAircraftMenu } from '../AircraftMenu';
import { bindGlobeAircraftMarker, markerHits } from './globeAircraftMenu';

const HEX_COLOR = /^#(?:[\da-f]{3}|[\da-f]{6})$/i;
export const fleetMarkerColor = (color, fallback) => HEX_COLOR.test(String(color || '').trim()) ? color.trim() : fallback;

export function FleetAircraftMarker({ point, onInspect, bearing }) {
  const menu = useAircraftMenu();
  const classes = ['fleet-map-aircraft', point.recipient && 'is-recipient', point.focused && 'is-focused',
    point.selected && 'is-inspected', point.delayed && 'is-delayed', point.attention && 'needs-attention'];
  const description = [point.accessibleName, point.recipient && 'Command recipient', point.attention && 'Needs attention'].filter(Boolean).join(' · ');
  return <button type="button" className={classes.filter(Boolean).join(' ')} aria-label={description}
    data-globe-aircraft={point.id} aria-keyshortcuts="Shift+F10" title={description}
    style={{ '--fleet-aircraft-color': fleetMarkerColor(point.color) }}
    {...bindGlobeAircraftMarker(menu, point.id)} onClick={event => {
      event.stopPropagation();
      const ids = markerHits(point.id, event);
      if (ids.length > 1) menu.open(ids, event);
      else onInspect?.(point.id);
    }}>
    {Number.isFinite(point.heading) && <FaLocationArrow aria-hidden="true"
      style={{ transform: `rotate(${point.heading - bearing - 45}deg)` }} />}
    <span>{point.label}</span>
    {point.attention && <FaExclamationTriangle className="fleet-map-aircraft__attention" aria-hidden="true" />}
    {point.delayed && <span className="fleet-map-aircraft__delayed">Delayed</span>}
  </button>;
}

export function FleetGuideMarker({ type }) {
  return type === 'origin' ? <span className="fleet-map-origin" aria-label="Station origin"><span>Origin</span></span>
    : <span className="fleet-map-expected" aria-hidden="true" />;
}

export function LeafletFleetMarker({ point, children, interactive = true }) {
  const [host] = useState(() => document.createElement('span'));
  const icon = useMemo(() => L.divIcon({ html: host, className: 'fleet-map-leaflet-marker', iconSize: [0, 0] }), [host]);
  useEffect(() => {
    // Leaflet binds pointer listeners above the marker. Keep incidental map clicks out of marker actions.
    L.DomEvent.disableClickPropagation(host);
    return () => L.DomEvent.off(host);
  }, [host]);
  return <Marker position={[point.lat, point.lon]} icon={icon} keyboard={false} interactive={interactive}
    zIndexOffset={point.selected ? 1000 : interactive ? 0 : -1000}>
    {createPortal(children, host)}
  </Marker>;
}
