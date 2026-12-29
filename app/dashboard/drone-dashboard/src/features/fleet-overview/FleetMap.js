import React, { useEffect, useRef } from 'react';
import { CircleMarker, Polyline, Tooltip, useMap } from 'react-leaflet';
import L from 'leaflet';
import { Link } from 'react-router-dom';
import LeafletMapBase from '../../components/map/LeafletMapBase';
import { useAircraftMenu } from '../../components/AircraftMenu';
import { renderedFleetAircraft } from './fleetDisplay';
import { fleetFormationRole } from './fleetFormation';

const coordinates = (item) => [item.position.latitude, item.position.longitude];
const markerRadius = (selected) => selected ? 10 : 7;

function FitAircraft({ aircraft, fitSignal }) {
  const map = useMap();
  const latest = useRef(aircraft);
  latest.current = aircraft;
  const lastFit = useRef(null);
  const hasAircraft = aircraft.length > 0;
  useEffect(() => {
    if (!hasAircraft || lastFit.current === fitSignal) return;
    const bounds = L.latLngBounds(latest.current.map(coordinates));
    const coincident = bounds.getSouthWest().equals(bounds.getNorthEast());
    map.invalidateSize();
    map.fitBounds(bounds, { padding: [45, 45], maxZoom: coincident ? 17 : map.getMaxZoom(), animate: false });
    lastFit.current = fitSignal;
  }, [map, fitSignal, hasAircraft]);
  return null;
}

function FleetMapMarker({ item, mapped, selectedIds, follow, focused, onInspect }) {
  const map = useMap();
  const menu = useAircraftMenu();
  const marker = useRef(null);
  const latest = useRef(null);
  const selected = selectedIds.has(item.id);
  const role = fleetFormationRole(item.id, follow);
  const accessibleName = `Inspect ${item.label} · H${item.id}${role ? ` · ${role}` : ''}`;

  function aircraftAtPoint(point) {
    return mapped.filter((candidate) => candidate.id === item.id ||
      map.latLngToContainerPoint(coordinates(candidate)).distanceTo(point) <= markerRadius(selectedIds.has(candidate.id)) + 2)
      .map((candidate) => candidate.id);
  }

  latest.current = { menu, item, onInspect, aircraftAtPoint };
  useEffect(() => {
    const path = marker.current?.getElement();
    if (!path) return undefined;
    path.setAttribute('tabindex', '0');
    path.setAttribute('role', 'button');
    path.setAttribute('aria-keyshortcuts', 'Shift+F10');

    const pointIds = (event) => latest.current.aircraftAtPoint(map.mouseEventToContainerPoint(event));
    const contextMenu = (event) => latest.current.menu.open(pointIds(event), event);
    let pressBindings;
    const pointerDown = (event) => {
      pressBindings = latest.current.menu.bind(pointIds(event));
      pressBindings.onPointerDownCapture?.(event);
    };
    const keyDown = (event) => {
      const { item: currentItem, menu: currentMenu, onInspect: inspect } = latest.current;
      const ids = latest.current.aircraftAtPoint(map.latLngToContainerPoint(coordinates(currentItem)));
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        event.stopPropagation();
        if (ids.length > 1) currentMenu.open(ids, event, true);
        else inspect(currentItem.id);
      } else currentMenu.bind(ids).onKeyDown?.(event);
    };
    const listeners = {
      contextmenu: contextMenu,
      keydown: keyDown,
      pointerdown: pointerDown,
      pointermove: (event) => pressBindings?.onPointerMoveCapture?.(event),
      pointercancel: (event) => pressBindings?.onPointerCancelCapture?.(event),
      pointerup: (event) => pressBindings?.onPointerUpCapture?.(event),
      click: (event) => pressBindings?.onClickCapture?.(event),
    };
    Object.entries(listeners).forEach(([name, handler]) => path.addEventListener(name, handler, true));
    return () => Object.entries(listeners).forEach(([name, handler]) => path.removeEventListener(name, handler, true));
  }, [map]);

  useEffect(() => { marker.current?.getElement()?.setAttribute('aria-label', accessibleName); }, [accessibleName]);

  return <CircleMarker ref={marker} center={coordinates(item)} radius={markerRadius(selected)} bubblingMouseEvents={false}
    pathOptions={{ color: selected ? 'var(--color-primary)' : 'var(--color-text-primary)',
      weight: selected ? 3 : 2, dashArray: focused && !selected ? '3 2' : null,
      fillColor: item.attention ? 'var(--color-warning)' : 'var(--color-bg-primary)', fillOpacity: 1 }}
    eventHandlers={{ click: (event) => {
      const ids = aircraftAtPoint(event.containerPoint);
      if (ids.length > 1) menu.open(ids, event.originalEvent);
      else onInspect(item.id);
    } }}>
    <Tooltip permanent direction="top">{role || `${item.label} · H${item.id}`}</Tooltip>
  </CircleMarker>;
}

function MapSpacing({ spacing, mapped, formationById }) {
  const byId = new Map(mapped.map((item) => [item.id, item]));
  const guide = { color: 'var(--color-primary)', weight: 2, opacity: 0.6 };
  return mapped.map((item) => {
    const sample = spacing.get(item.id);
    if (!sample || !Number.isFinite(sample.distanceM)) return null;
    const expected = [sample.lat, sample.lon];
    const leader = byId.get(String(formationById.get(item.id)?.follow));
    return <React.Fragment key={item.id}>
      {leader && <Polyline interactive={false} positions={[coordinates(leader), expected]} pathOptions={{ ...guide, dashArray: '2 5' }} />}
      <Polyline interactive={false} positions={[coordinates(item), expected]} pathOptions={{ ...guide, dashArray: '6 4' }} />
      <CircleMarker interactive={false} center={expected} radius={13} pathOptions={{ ...guide, fill: false }} />
    </React.Fragment>;
  });
}

/** Read-only map: marker inspection and camera gestures never select targets. */
export default function FleetMap({ aircraft, selectedIds, onInspect, onShowUnmapped, formationById = new Map(),
  focusedCluster, highlightedIds, spacing, showSpacing, onToggleSpacing }) {
  const mapped = renderedFleetAircraft(aircraft, 'map');
  const [fitSignal, setFitSignal] = React.useState(0);
  const center = mapped.length ? coordinates(mapped[0]) : [0, 0];
  return <section className="fleet-map" aria-label="Aircraft map">
    <div className="fleet-map__tools"><button type="button" onClick={() => setFitSignal((value) => value + 1)} disabled={!mapped.length}>Fit aircraft</button>
      <Link to="/globe-view" target="_blank" rel="noopener noreferrer" className="fleet-map__globe">3D / Globe (new tab)</Link>
      {focusedCluster?.drones.length > 1 && <button type="button" aria-pressed={showSpacing}
        title="Show expected follower positions and horizontal spacing from the saved formation" onClick={onToggleSpacing}>{showSpacing ? 'Hide spacing' : 'Show spacing'}</button>}
      {mapped.length !== aircraft.length && <button type="button" onClick={onShowUnmapped}>{aircraft.length - mapped.length} without current position</button>}</div>
    <LeafletMapBase center={center} zoom={mapped.length ? 17 : 2} showLayerControl={false} style={{ height: '100%' }}>
      <FitAircraft aircraft={mapped} fitSignal={`${focusedCluster?.id || 'all'}:${fitSignal}`} />
      {spacing && <MapSpacing spacing={spacing} mapped={mapped} formationById={formationById} />}
      {mapped.map((item) => <FleetMapMarker key={item.id} item={item} mapped={mapped} selectedIds={selectedIds} focused={highlightedIds?.has(item.id)}
        follow={formationById.get(item.id)?.follow} onInspect={onInspect} />)}
    </LeafletMapBase>
  </section>;
}
