// src/components/GlobeMapView.js
// 2D map view for drone visualization — dual-provider (Mapbox + Leaflet fallback)

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import PropTypes from 'prop-types';
import { FaCrosshairs } from 'react-icons/fa';
import { useMapContext } from '../contexts/MapContext';
import LeafletMapBase from './map/LeafletMapBase';
import MapFallbackBanner from './map/MapFallbackBanner';
import MapProviderToggle from './map/MapProviderToggle';
import { useAircraftMenu } from './AircraftMenu';
import { bindGlobeAircraftMarker, markerHits } from './map/globeAircraftMenu';
import { LEAFLET_DEFAULTS, MAP_PROVIDERS } from '../config/mapConfig';
import { FIELD_NAMES } from '../constants/fieldMappings';
import { Marker as LeafletMarker, Polyline as LeafletPolyline, useMap } from 'react-leaflet';
import L from 'leaflet';
import { aircraftName } from '../utilities/aircraftName';
import { getPlotThemeColors } from '../utilities/plotThemeColors';
import '../styles/GlobeView.css';

// Conditional Mapbox imports
let MapboxMap, MapboxMarker, MapboxNavigationControl, MapboxScaleControl, MapboxSource, MapboxLayer;
let mapboxAvailable = false;

try {
  const rgl = require('react-map-gl');
  MapboxMap = rgl.Map || rgl.default;
  MapboxMarker = rgl.Marker;
  MapboxNavigationControl = rgl.NavigationControl;
  MapboxScaleControl = rgl.ScaleControl;
  MapboxSource = rgl.Source;
  MapboxLayer = rgl.Layer;
  require('mapbox-gl/dist/mapbox-gl.css');
  mapboxAvailable = Boolean(MapboxMap);
} catch (e) {
  // Mapbox not available — Leaflet fallback will be used
}

// Note: divIcon HTML must use inline styles — Leaflet injects outside React's CSS scope
const DEFAULT_DRONE_MARKER_COLOR = 'dodgerblue';
const HEX_COLOR_PATTERN = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i;
const MENU_EVENTS = {
  contextmenu: 'onContextMenu', keydown: 'onKeyDown', click: 'onClickCapture',
  pointerdown: 'onPointerDownCapture', pointermove: 'onPointerMoveCapture',
  pointercancel: 'onPointerCancelCapture', pointerup: 'onPointerUpCapture',
};

const resolveMarkerColor = (candidate, fallback = DEFAULT_DRONE_MARKER_COLOR) => {
  const normalized = String(candidate || '').trim();
  return HEX_COLOR_PATTERN.test(normalized) ? normalized : fallback;
};

const createDroneIcon = (identityLabel, markerColor, selected = false, runtimeClass = '', themeColors = getPlotThemeColors()) => {
  const dimmed = runtimeClass === 'offline' || runtimeClass === 'never-seen';
  const borderStyle = runtimeClass === 'lost' || runtimeClass === 'never-seen' ? 'dashed' : 'solid';
  const fillColor = resolveMarkerColor(markerColor, themeColors.primary);
  const ringWidth = selected ? 5 : 0;
  const label = document.createElement('div');
  label.textContent = identityLabel;
  label.style.cssText = `width:max-content;margin-left:50%;transform:translateX(-50%);min-width:${selected ? 32 : 24}px;height:${selected ? 32 : 24}px;padding:0 7px;background:${fillColor};border-radius:999px;border:${selected ? 3 : 2}px ${borderStyle} ${themeColors.paper};display:flex;align-items:center;justify-content:center;font-size:11px;font-weight:600;white-space:nowrap;color:${themeColors.textInverse};opacity:${dimmed ? 0.42 : 1};filter:${dimmed ? 'grayscale(0.7)' : 'none'};box-shadow:0 0 0 ${ringWidth}px ${themeColors.surface},0 10px 22px ${themeColors.grid}`;
  return L.divIcon({
    html: label,
    className: 'globe-leaflet-marker',
    iconSize: selected ? [58, 32] : [48, 24],
    iconAnchor: selected ? [29, 16] : [24, 12],
  });
};

const LeafletInvalidateSize = () => {
  const map = useMap();

  useEffect(() => {
    const resize = () => map.invalidateSize(false);
    if (typeof ResizeObserver === 'function') {
      const observer = new ResizeObserver(resize);
      observer.observe(map.getContainer());
      return () => observer.disconnect();
    }
    const animationFrame = requestAnimationFrame(resize);
    const timeoutId = window.setTimeout(resize, 150);

    return () => {
      cancelAnimationFrame(animationFrame);
      window.clearTimeout(timeoutId);
    };
  }, [map]);

  return null;
};

function useMapCamera({ map, leaflet, valid, fitSignal, tracking, locate, active }) {
  const fitted = useRef(null);
  const handled = useRef(locate);
  useEffect(() => {
    if (!active || !map || !valid.length) return;
    if (fitted.current?.map !== map || fitted.current.signal !== fitSignal) {
      fitted.current = { map, signal: fitSignal };
      if (leaflet) {
        map.invalidateSize(false);
        map.fitBounds(L.latLngBounds(valid.map(d => d.position.slice(0, 2))), { padding: [72, 72], maxZoom: LEAFLET_DEFAULTS.maxZoom, animate: false });
      } else {
        const lats = valid.map(d => d.position[0]), lons = valid.map(d => d.position[1]);
        map.fitBounds?.([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]],
          { padding: 72, maxZoom: LEAFLET_DEFAULTS.maxZoom, duration: 0 });
      }
    }
    const requested = locate !== handled.current;
    handled.current = locate;
    const target = valid.find(d => d.hw_id === (requested ? locate?.id : tracking));
    if (target) {
      const [lat, lon] = target.position;
      if (leaflet) map.panTo([lat, lon], { animate: false });
      else map.jumpTo?.({ center: [lon, lat] });
    }
  }, [active, map, leaflet, valid, fitSignal, tracking, locate]);
}

function LeafletCamera(props) {
  const map = useMap();
  useMapCamera({ ...props, map, leaflet: true });
  return null;
}

function inspectAt(menu, id, event, onSelect) {
  const ids = markerHits(id, event);
  if (ids.length > 1) menu.open(ids, event);
  else onSelect(id);
}

const LeafletDroneMarker = ({ drone, selected, onSelect }) => {
  const menu = useAircraftMenu();
  const marker = useRef(null);
  const droneId = String(drone[FIELD_NAMES.HW_ID]);
  const identityLabel = (drone.displayName || aircraftName(drone)) + (drone.delayed ? ' · ' + drone.delayed : '');
  const themeColors = getPlotThemeColors();
  const icon = createDroneIcon(identityLabel, drone.marker_color, selected, drone.runtime_indicator_class, themeColors);
  const bindings = useRef();
  const handlers = bindGlobeAircraftMarker(menu, droneId);
  bindings.current = {
    ...handlers,
    onClickCapture: event => {
      handlers.onClickCapture?.(event);
      if (!event.defaultPrevented) inspectAt(menu, droneId, event, onSelect);
      event.stopPropagation();
    },
    onKeyDown: event => {
      handlers.onKeyDown?.(event);
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        event.stopPropagation();
        onSelect(droneId);
      }
    },
  };

  useEffect(() => {
    const element = marker.current?.getElement();
    if (!element) return undefined;
    element.dataset.globeAircraft = droneId;
    element.setAttribute('aria-label', `Open ${identityLabel} tactical card`);
    element.setAttribute('aria-keyshortcuts', 'Shift+F10');
    const events = Object.entries(MENU_EVENTS).map(([name, key]) => [name, (event) => bindings.current[key]?.(event)]);
    events.forEach(([name, listener]) => element.addEventListener(name, listener, true));
    return () => events.forEach(([name, listener]) => element.removeEventListener(name, listener, true));
  }, [droneId, identityLabel, icon]);

  return (
    <LeafletMarker
      ref={marker}
      position={[drone.position[0], drone.position[1]]}
      icon={icon}
      zIndexOffset={selected ? 1000 : 0}
    />
  );
};

LeafletDroneMarker.propTypes = {
  drone: PropTypes.object.isRequired,
  selected: PropTypes.bool.isRequired,
  onSelect: PropTypes.func.isRequired,
};

const GlobeMapView = ({ drones, selectedDroneId = null, onSelectDrone = () => {}, locate, tracking, onTrack, origin, spacing,
  trajectoryPaths = {}, showTrajectories = false, active = true }) => {
  const menu = useAircraftMenu();
  const { provider, isMapboxAvailable: ctxMapboxAvailable, mapboxToken } = useMapContext();
  const useLeaflet = provider === MAP_PROVIDERS.LEAFLET || !ctxMapboxAvailable || !mapboxAvailable || !mapboxToken;
  const [mapbox, setMapbox] = useState(null);
  const [fitSignal, setFitSignal] = useState(0);
  const themeColors = getPlotThemeColors();
  const validDrones = useMemo(() => drones.filter(d => !d.noMapFix && d.position.slice(0, 2).every(Number.isFinite)), [drones]);
  const [lat, lng] = validDrones[0]?.position || [0, 0];
  const camera = { fitSignal, tracking, locate, active, valid: validDrones.filter(d => !d.delayed) };
  useMapCamera({ ...camera, map: useLeaflet ? null : mapbox });
  const expected = validDrones.map(d => ({ id: d.hw_id, ...spacing?.get(d.hw_id) })).filter(row => Number.isFinite(row.distanceM));
  const overlays = [...(origin ? [{ ...origin, id: 'origin' }] : []), ...expected];
  const trajectoryFeatures = useMemo(() => Object.entries(trajectoryPaths)
    .map(([id, path]) => ({ id, color: resolveMarkerColor(drones.find(drone => String(drone.hw_id) === String(id))?.marker_color, themeColors.primary),
      path: Array.isArray(path) ? path.filter(point => Array.isArray(point) && point.slice(0, 2).every(Number.isFinite)) : [] }))
    .filter(row => row.path.length > 1), [drones, themeColors.primary, trajectoryPaths]);
  const trajectoryGeoJson = useMemo(() => ({ type: 'FeatureCollection', features: trajectoryFeatures.map(row => ({
    type: 'Feature', properties: { id: row.id, color: row.color }, geometry: { type: 'LineString', coordinates: row.path.map(point => [point[1], point[0]]) },
  })) }), [trajectoryFeatures]);
  const interrupt = () => { if (tracking) onTrack(null); };
  const mapSurface = useRef(null);
  useEffect(() => {
    if (!mapbox || useLeaflet || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(() => mapbox.resize?.());
    observer.observe(mapSurface.current);
    return () => observer.disconnect();
  }, [mapbox, useLeaflet]);

  const handleMapBackgroundClick = useCallback((event) => {
    if (!selectedDroneId) {
      return;
    }

    const target = event.target;
    if (
      target?.closest?.(
        '.fleet-map-inspector, .globe-drone-marker, .leaflet-marker-icon, .globe-map-ops-bar, .mapboxgl-ctrl, .leaflet-control'
      )
    ) {
      return;
    }

    onSelectDrone(null);
  }, [onSelectDrone, selectedDroneId]);

  return (
    <div
      className="globe-map-container"
      ref={mapSurface}
      onClick={handleMapBackgroundClick}
      onPointerDownCapture={interrupt} onWheelCapture={interrupt}
      onKeyDownCapture={e => { if (e.key.startsWith('Arrow') || ['+', '-', '='].includes(e.key)) interrupt(); }}
    >
      {useLeaflet && <MapFallbackBanner />}
      <div className="globe-map-ops-bar">
        <MapProviderToggle />
        <button
          type="button"
          className="globe-map-ops-bar__button"
          onClick={() => { interrupt(); setFitSignal(signal => signal + 1); }}
          disabled={!camera.valid.length}
          aria-label="Fit map to live fleet"
          data-help="Fit map to live fleet"
        >
          <FaCrosshairs aria-hidden="true" />
          <span>Fit</span>
        </button>
      </div>


      {!useLeaflet && mapboxAvailable ? (
        <MapboxMap
          ref={setMapbox}
          initialViewState={{
            latitude: lat,
            longitude: lng,
            zoom: validDrones.length > 0 ? 15 : 3,
          }}
          mapboxAccessToken={mapboxToken}
          mapStyle="mapbox://styles/mapbox/satellite-streets-v12"
          style={{ width: '100%', height: '100%' }}
          cooperativeGestures={true}
        >
          {MapboxNavigationControl && <MapboxNavigationControl position="bottom-right" visualizePitch />}
          {MapboxScaleControl && <MapboxScaleControl position="bottom-left" />}
          {showTrajectories && MapboxSource && MapboxLayer && <MapboxSource id="fleet-trajectories" type="geojson" data={trajectoryGeoJson}>
            <MapboxLayer id="fleet-trajectories-line" type="line" paint={{ 'line-color': ['get', 'color'], 'line-width': 2, 'line-opacity': .58 }} />
          </MapboxSource>}
          {overlays.map(point => <MapboxMarker key={`guide-${point.id}`} latitude={point.lat} longitude={point.lon} anchor="center">
            {point.id === 'origin' ? <span className="globe-origin"><span>Origin</span></span> : <span className="globe-slot">◯</span>}
          </MapboxMarker>)}
          {validDrones.map(drone => {
            const droneId = String(drone[FIELD_NAMES.HW_ID]);
            const selected = String(selectedDroneId || '') === droneId;
            const identityLabel = (drone.displayName || aircraftName(drone)) + (drone.delayed ? ' · ' + drone.delayed : '');
            return (
              <MapboxMarker
                key={droneId}
                latitude={drone.position[0]}
                longitude={drone.position[1]}
                anchor="center"
              >
                <div className="globe-map-marker-wrapper">
                  <button
                    type="button"
                    className={[
                      'globe-drone-marker',
                      selected ? 'selected' : '',
                      drone.runtime_indicator_class ? `runtime-${drone.runtime_indicator_class}` : '',
                    ].filter(Boolean).join(' ')}
                    style={{ '--mds-drone-marker-color': resolveMarkerColor(drone.marker_color, themeColors.primary) }}
                    onClick={(event) => {
                      event.stopPropagation();
                      inspectAt(menu, droneId, event, onSelectDrone);
                    }}
                    aria-label={`Open ${identityLabel} tactical card`}
                    aria-keyshortcuts="Shift+F10"
                    data-globe-aircraft={droneId}
                    {...bindGlobeAircraftMarker(menu, droneId)}
                  >
                    {identityLabel}
                  </button>
                </div>
              </MapboxMarker>
            );
          })}
        </MapboxMap>
      ) : (
        <LeafletMapBase
          center={[lat || 0, lng || 0]}
          zoomSnap={.25}
          zoom={validDrones.length > 0 ? 15 : 3}
          defaultLayer="esriSatellite"
          showLayerControl={true}
          style={{ width: '100%', height: '100%' }}
        >
          <LeafletInvalidateSize />
          <LeafletCamera {...camera} />
          {showTrajectories && trajectoryFeatures.map(row => <LeafletPolyline key={`trajectory-${row.id}`}
            positions={row.path.map(point => [point[0], point[1]])}
            pathOptions={{ color: row.color, weight: 2, opacity: .58 }} />)}
          {overlays.map(point => <LeafletMarker key={`guide-${point.id}`} position={[point.lat, point.lon]} interactive={false} keyboard={false} zIndexOffset={-1000}
            icon={L.divIcon({ className: point.id === 'origin' ? 'globe-origin' : 'globe-slot',
              html: point.id === 'origin' ? '<span>Origin</span>' : '◯', iconSize: point.id === 'origin' ? [12, 12] : [24, 24] })} />)}
          {validDrones.map(drone => (
            <LeafletDroneMarker
              key={drone[FIELD_NAMES.HW_ID]}
              drone={drone}
              selected={String(selectedDroneId || '') === String(drone[FIELD_NAMES.HW_ID])}
              onSelect={onSelectDrone}
            />
          ))}
        </LeafletMapBase>
      )}
    </div>
  );
};

GlobeMapView.propTypes = {
  drones: PropTypes.arrayOf(PropTypes.shape({
    hw_id: PropTypes.string.isRequired,
    pos_id: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
    position: PropTypes.arrayOf(PropTypes.number).isRequired,
    state: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
    stateLabel: PropTypes.string,
    altitude: PropTypes.number,
    marker_color: PropTypes.string,
  })).isRequired,
  selectedDroneId: PropTypes.oneOfType([PropTypes.number, PropTypes.string]),
  onSelectDrone: PropTypes.func,
};

export default GlobeMapView;
