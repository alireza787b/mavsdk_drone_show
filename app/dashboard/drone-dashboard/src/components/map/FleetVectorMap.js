import React, { useEffect, useMemo, useRef, useState } from 'react';
import { MAP_PROVIDERS } from '../../config/mapConfig';
import { initialFleetCamera, vectorCamera, MAP_MAX_ZOOM, useFleetMapCamera } from './FleetMapCamera';
import { FleetAircraftMarker, FleetGuideMarker } from './FleetMapMarkers';

function loadRenderer(maptiler) {
  try {
    if (maptiler) return require('./mapLibreRenderer');
    return { ...require('react-map-gl'), mapLib: require('./mapboxRuntime').default };
  } catch (_) {
    return null;
  }
}

const TERRAIN_SOURCE = 'mds-fleet-terrain';

function useMapTerrain(map, enabled, maptiler, token, styleUrl, onTerrainFailure) {
  useEffect(() => {
    if (!map || !enabled) return undefined;
    function apply() {
      map.off('idle', apply);
      try {
        if (!map.getSource(TERRAIN_SOURCE)) {
          map.addSource(TERRAIN_SOURCE, maptiler ? {
            type: 'raster-dem', url: `https://api.maptiler.com/tiles/terrain-rgb-v2/tiles.json?key=${encodeURIComponent(token)}`,
            encoding: 'mapbox',
          } : { type: 'raster-dem', url: 'mapbox://mapbox.mapbox-terrain-dem-v1', tileSize: 512, maxzoom: 14 });
        }
        map.setTerrain({ source: TERRAIN_SOURCE, exaggeration: 1 });
      } catch (_) { onTerrainFailure(); }
    }
    map.on('style.load', apply);
    if (map.isStyleLoaded()) apply();
    // style.load can precede this click while the initial source tiles are still loading.
    else map.on('idle', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
      if (map.getStyle() && map.getSource(TERRAIN_SOURCE)) {
        if (map.getTerrain()?.source === TERRAIN_SOURCE) map.setTerrain(null);
        map.removeSource(TERRAIN_SOURCE);
      }
    };
  }, [map, enabled, maptiler, token, styleUrl, onTerrainFailure]);
}

export default function FleetVectorMap({ camera, provider, token, styleUrl, useTerrain, onFailure, onTerrainFailure, points,
  guides, lines, onInspect, bearing, active }) {
  const maptiler = provider === MAP_PROVIDERS.MAPTILER;
  const renderer = useMemo(() => loadRenderer(maptiler), [maptiler]);
  const VectorMap = renderer?.Map || renderer?.default;
  const { Marker, Source, Layer, ScaleControl } = renderer || {};
  const [map, setMap] = useState(null);
  const loaded = useRef(false);
  const previousStyle = useRef(null);
  const tileFailures = useRef(0);
  const initial = useRef(vectorCamera(initialFleetCamera(camera.memory, camera.current)));
  useFleetMapCamera({ ...camera, map });
  useMapTerrain(map?.getMap?.(), useTerrain, maptiler, token, styleUrl, onTerrainFailure);
  useEffect(() => {
    if (previousStyle.current !== styleUrl) {
      previousStyle.current = styleUrl;
      loaded.current = false;
      tileFailures.current = 0;
    }
    if (!active) return undefined;
    if (!VectorMap) { onFailure(); return undefined; }
    const timer = setTimeout(() => { if (!loaded.current) onFailure(); }, 12000);
    return () => clearTimeout(timer);
  }, [active, styleUrl, onFailure, VectorMap]);
  const data = useMemo(() => ({ type: 'FeatureCollection', features: lines.map(line => ({
    type: 'Feature', properties: { color: line.color, dash: line.dash || 'solid' },
    geometry: { type: 'LineString', coordinates: line.positions.map(([lat, lon]) => [lon, lat]) },
  })) }), [lines]);
  if (!VectorMap) return null;
  // These are interactive telemetry overlays, not ground-level 3D objects.
  const markerProps = maptiler ? { opacityWhenCovered: '1' } : {};
  const providerProps = maptiler ? { mapLib: renderer.mapLib, attributionControl: { compact: false } }
    : { mapLib: renderer.mapLib, mapboxAccessToken: token, projection: 'mercator' };
  return <>
    <VectorMap {...providerProps} ref={setMap} initialViewState={initial.current} mapStyle={styleUrl}
      minZoom={1} maxZoom={MAP_MAX_ZOOM - 1} renderWorldCopies={false} onClick={event => {
        if (!event.originalEvent?.target?.closest?.('.fleet-map-aircraft')) onInspect?.(null);
      }} onLoad={() => { loaded.current = true; }} onStyleData={event => {
        if (event.target.isStyleLoaded()) loaded.current = true;
      }} onIdle={() => { loaded.current = true; }} onSourceData={event => {
        if (event.coord && event.sourceDataType === 'content' && event.sourceId !== TERRAIN_SOURCE) tileFailures.current = 0;
      }} onError={event => {
        if (!active) return;
        if (event.sourceId === TERRAIN_SOURCE || /terrain-rgb-v2|mapbox-terrain-dem/.test(event.error?.url || '')) {
          onTerrainFailure();
        } else if (!event.target || [401, 403].includes(event.error?.status) || (!loaded.current && !event.sourceId)) onFailure();
        else if (event.tile && ++tileFailures.current >= 4) onFailure();
      }}>
      {ScaleControl && <ScaleControl position="bottom-left" unit="metric" />}
      {lines.length > 0 && Source && Layer && <Source id="fleet-overlays" type="geojson" data={data}>
        {['solid', 'spacing', 'reference'].map(dash => <Layer key={dash} id={`fleet-lines-${dash}`} type="line"
          filter={['==', ['get', 'dash'], dash]} paint={{ 'line-color': ['get', 'color'], 'line-width': 2, 'line-opacity': .72,
            ...(dash === 'solid' ? {} : { 'line-dasharray': dash === 'spacing' ? [3, 2] : [1, 3] }) }} />)}
      </Source>}
      {guides.map(point => <Marker {...markerProps} key={point.id} latitude={point.lat} longitude={point.lon} anchor="center" style={{ pointerEvents: 'none' }}>
        <FleetGuideMarker type={point.type} />
      </Marker>)}
      {points.map(point => <Marker {...markerProps} key={point.id} latitude={point.lat} longitude={point.lon} anchor="center"
        style={{ zIndex: point.selected ? 2 : 1 }}>
        <FleetAircraftMarker {...{ point, onInspect, bearing }} />
      </Marker>)}
    </VectorMap>
    {maptiler && <a className="fleet-map-vendor-logo" href="https://www.maptiler.com/" target="_blank" rel="noreferrer">
      <img src="https://api.maptiler.com/resources/logo.svg" alt="MapTiler" />
    </a>}
  </>;
}
