import { useEffect, useRef } from 'react';
import L from 'leaflet';
import { LEAFLET_DEFAULTS } from '../../config/mapConfig';

export const MAP_MAX_ZOOM = LEAFLET_DEFAULTS.maxZoom;
const SINGLE_POSITION_ZOOM = 17;
const MAPBOX_ZOOM_OFFSET = 1; // Mapbox uses 512 px tiles; Leaflet's scale is 256 px.

export function initialFleetCamera(memory, current) {
  return memory.current?.view || {
    latitude: current[0]?.lat ?? 0,
    longitude: current[0]?.lon ?? 0,
    zoom: current.length ? SINGLE_POSITION_ZOOM : 2,
    bearing: 0,
    pitch: 0,
  };
}

export function vectorCamera(view) {
  return { ...view, zoom: view.zoom - MAPBOX_ZOOM_OFFSET };
}

function fitFleet(map, leaflet, current) {
  const bounds = L.latLngBounds(current.map(point => [point.lat, point.lon]));
  const coincident = bounds.getSouthWest().equals(bounds.getNorthEast(), 1e-10);
  const maxZoom = coincident ? SINGLE_POSITION_ZOOM : MAP_MAX_ZOOM;
  const container = map.getContainer?.();
  const padding = Math.max(12, Math.min(64, (container?.clientWidth || 320) / 5, (container?.clientHeight || 320) / 5));
  if (leaflet) {
    map.fitBounds(bounds, { padding: [padding, padding], maxZoom, animate: false });
  } else {
    map.fitBounds?.([[bounds.getWest(), bounds.getSouth()], [bounds.getEast(), bounds.getNorth()]],
      { padding, maxZoom: maxZoom - MAPBOX_ZOOM_OFFSET, duration: 0 });
  }
}

export function useFleetMapCamera({ map, leaflet, active, memory, current, fitScope, request, locate, tracking, onTrack, onBearing }) {
  const handled = useRef({ request: null, locate: null });
  const latest = useRef({ onTrack, onBearing, current });
  latest.current = { onTrack, onBearing, current };

  useEffect(() => {
    if (!map || !active) return undefined;
    function remember() {
      const center = map.getCenter?.();
      const zoom = map.getZoom?.();
      if (!center || !Number.isFinite(zoom)) return;
      const bearing = leaflet ? memory.current?.view?.bearing || 0 : (map.getBearing?.() ?? 0);
      const pitch = leaflet ? memory.current?.view?.pitch || 0 : (map.getPitch?.() ?? 0);
      memory.current = { ...memory.current, view: {
        latitude: center.lat, longitude: center.lng, zoom: zoom + (leaflet ? 0 : MAPBOX_ZOOM_OFFSET), bearing, pitch,
      } };
      latest.current.onBearing(leaflet ? 0 : bearing, leaflet ? 0 : pitch);
    }
    function interrupt(event) {
      if (leaflet || event.originalEvent) {
        memory.current = { ...memory.current, fitOwned: false };
        latest.current.onTrack(null);
      }
    }
    const rememberEvents = ['moveend', 'zoomend', ...(leaflet ? [] : ['rotateend', 'pitchend'])];
    const gestureEvents = ['dragstart', ...(leaflet ? ['boxzoomstart'] : ['movestart', 'rotatestart', 'pitchstart'])];
    rememberEvents.forEach(name => map.on?.(name, remember));
    gestureEvents.forEach(name => map.on?.(name, interrupt));
    const container = map.getContainer?.();
    const resize = () => {
      const width = container?.clientWidth;
      const height = container?.clientHeight;
      const previous = memory.current?.size;
      if (leaflet) map.invalidateSize({ animate: false, debounceMoveend: true });
      else map.resize?.();
      if (!width || !height || (width === previous?.width && height === previous?.height)) return;
      memory.current = { ...memory.current, size: { width, height } };
      if (previous && memory.current.fitOwned && latest.current.current.length) fitFleet(map, leaflet, latest.current.current);
    };
    resize();
    remember();
    const observer = container && typeof ResizeObserver === 'function' ? new ResizeObserver(resize) : null;
    observer?.observe(container);
    return () => {
      observer?.disconnect();
      rememberEvents.forEach(name => map.off?.(name, remember));
      gestureEvents.forEach(name => map.off?.(name, interrupt));
    };
  }, [map, leaflet, active, memory]);

  useEffect(() => {
    if (!map || !active) return;
    const action = request !== handled.current.request ? request?.action : null;
    handled.current.request = request;
    if (current.length && (action === 'fit' || memory.current?.fittedScope !== fitScope)) {
      memory.current = { ...memory.current, fittedScope: fitScope, fitOwned: true };
      fitFleet(map, leaflet, current);
      if (action === 'fit') return;
    }
    if (action === 'north' && !leaflet) map.jumpTo?.({ bearing: 0, pitch: 0 });
    if (action === 'terrain' && !leaflet && (map.getPitch?.() || 0) < 35) map.jumpTo?.({ pitch: 45 });
    if (action === 'zoomIn' || action === 'zoomOut') map[action]?.();
    const requested = locate && locate !== handled.current.locate;
    handled.current.locate = locate;
    const target = current.find(point => point.id === (requested ? locate?.id : tracking));
    if (target) memory.current = { ...memory.current, fitOwned: false };
    const center = map.getCenter?.();
    if (target && (target.lat !== center?.lat || target.lon !== center?.lng)) {
      if (leaflet) map.panTo?.([target.lat, target.lon], { animate: false });
      else map.jumpTo?.({ center: [target.lon, target.lat] });
    }
  }, [map, leaflet, active, memory, current, fitScope, request, locate, tracking]);
}
