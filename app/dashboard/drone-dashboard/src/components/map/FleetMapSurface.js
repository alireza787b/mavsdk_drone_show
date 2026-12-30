import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FaCompass, FaCrosshairs, FaLayerGroup, FaMinus, FaPlus } from 'react-icons/fa';
import { Link } from 'react-router-dom';
import { Polyline, useMap } from 'react-leaflet';
import L from 'leaflet';
import { useMapContext } from '../../contexts/MapContext';
import { DEFAULT_MAPBOX_STYLE, DEFAULT_MAPTILER_STYLE, getMapboxStyleUrl, getMapTilerStyleUrl, getUserTilePreference,
  MAPBOX_STYLES, MAPTILER_STYLES, MAP_PROVIDERS, setUserTilePreference, TILE_LAYERS } from '../../config/mapConfig';
import { getPlotThemeColors } from '../../utilities/plotThemeColors';
import LeafletMapBase from './LeafletMapBase';
import { FleetAircraftMarker, FleetGuideMarker, LeafletFleetMarker, fleetMarkerColor } from './FleetMapMarkers';
import FleetVectorMap from './FleetVectorMap';
import { initialFleetCamera, useFleetMapCamera } from './FleetMapCamera';
import '../../styles/FleetMap.css';

const EMPTY_PATHS = {};
const { MAPBOX, MAPTILER, LEAFLET } = MAP_PROVIDERS;

function LeafletCamera(props) {
  const map = useMap();
  useFleetMapCamera({ ...props, map, leaflet: true });
  useEffect(() => {
    if (!map.getContainer?.()) return undefined;
    const scale = L.control.scale({ imperial: false });
    scale.addTo(map);
    return () => scale.remove();
  }, [map]);
  return null;
}

function LeafletFleetMap({ camera, points, guides, lines, onInspect, layer, attempt, onTileStatus }) {
  const initial = useRef(initialFleetCamera(camera.memory, camera.current));
  const { latitude, longitude, zoom } = initial.current;
  return <LeafletMapBase center={[latitude, longitude]} zoom={zoom} zoomSnap={.25} zoomControl={false}
    defaultLayer={layer} layerAttempt={attempt} onTileStatus={onTileStatus} showLayerControl={false}
    onClick={() => onInspect?.(null)}>
    <LeafletCamera {...camera} />
    {lines.map(line => <Polyline key={line.id} positions={line.positions} interactive={false}
      pathOptions={{ color: line.color, weight: 2, opacity: .72, dashArray: line.dash === 'spacing' ? '6 4' : line.dash === 'reference' ? '2 6' : null }} />)}
    {guides.map(point => <LeafletFleetMarker key={point.id} point={point} interactive={false}>
      <FleetGuideMarker type={point.type} />
    </LeafletFleetMarker>)}
    {points.map(point => <LeafletFleetMarker key={point.id} point={point}>
      <FleetAircraftMarker point={point} onInspect={onInspect} bearing={0} />
    </LeafletFleetMarker>)}
  </LeafletMapBase>;
}

export default function FleetMapSurface({ points, fitScope = 'all', onInspect, locate, tracking, onTrack, origin, spacing,
  canShowSpacing, showSpacing, onToggleSpacing, paths = EMPTY_PATHS, showPaths, onTogglePaths, active = true,
  cameraMemory, fitLabel = 'Fit map to live fleet', children }) {
  const localMemory = useRef(null);
  const memory = cameraMemory || localMemory;
  const settings = useMapContext();
  const [providerFailure, setProviderFailure] = useState(null);
  const { provider, mapboxToken, maptilerToken } = settings;
  const maptiler = provider === MAPTILER;
  const token = maptiler ? maptilerToken : mapboxToken;
  const vectorAvailable = provider === MAPTILER ? settings.isMapTilerAvailable : provider === MAPBOX && settings.isMapboxAvailable;
  const vectorFailed = providerFailure?.provider === provider && providerFailure?.token === token;
  const vector = Boolean(vectorAvailable && token && !vectorFailed);
  const failProvider = useCallback(() => setProviderFailure({ provider, token }), [provider, token]);
  const [chosenStyles, setStyles] = useState({});
  const styles = maptiler ? MAPTILER_STYLES : MAPBOX_STYLES;
  const style = chosenStyles[provider] || (maptiler ? settings.maptilerStyle || DEFAULT_MAPTILER_STYLE
    : settings.mapboxStyle || DEFAULT_MAPBOX_STYLE);
  const styleUrl = maptiler ? getMapTilerStyleUrl(style, token) : getMapboxStyleUrl(style);
  const [terrain, setTerrain] = useState(false);
  const [terrainFailed, setTerrainFailed] = useState(false);
  const failTerrain = useCallback(() => { setTerrain(false); setTerrainFailed(true); }, []);
  const [requestedLayer, setLayer] = useState(null);
  const [savedLayer, setSavedLayer] = useState(() => getUserTilePreference(settings.defaultLayer));
  const [attempt, setAttempt] = useState(0);
  const [tileStatus, setTileStatus] = useState(null);
  const layer = requestedLayer || savedLayer;
  useEffect(() => setSavedLayer(getUserTilePreference(settings.defaultLayer)), [settings.defaultLayer]);
  const [open, setOpen] = useState(false);
  const [showOrigin, setShowOrigin] = useState(true);
  const [orientation, setOrientation] = useState({ bearing: 0, pitch: 0 });
  const onBearing = (bearing, pitch) => setOrientation(previous => previous.bearing === bearing && previous.pitch === pitch
    ? previous : { bearing, pitch });
  const [request, setRequest] = useState(null);
  const current = points.filter(point => !point.delayed);
  const camera = { active, memory, current, fitScope, request, locate, tracking, onTrack: onTrack || (() => {}), onBearing };
  const interruptCamera = () => {
    memory.current = { ...memory.current, fitOwned: false };
    if (tracking) onTrack?.(null);
  };
  const navigate = action => { interruptCamera(); setRequest({ action }); };
  const layerControls = useRef(null);
  const layerToggle = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    function closeOutside(event) {
      if (!layerControls.current?.contains(event.target)) setOpen(false);
    }
    function closeOnEscape(event) {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      layerToggle.current?.focus();
    }
    document.addEventListener('pointerdown', closeOutside);
    document.addEventListener('keydown', closeOnEscape, true);
    return () => {
      document.removeEventListener('pointerdown', closeOutside);
      document.removeEventListener('keydown', closeOnEscape, true);
    };
  }, [open]);
  const theme = getPlotThemeColors();
  const guides = [];
  const lines = [];
  if (showOrigin && origin) guides.push({ ...origin, id: 'origin', type: 'origin' });
  const byId = new Map(current.map(point => [point.id, point]));
  if (showSpacing) current.forEach(point => {
    const sample = spacing?.get(point.id);
    if (!sample || ![sample.lat, sample.lon, sample.distanceM].every(Number.isFinite)) return;
    guides.push({ ...sample, id: `expected-${point.id}`, type: 'expected' });
    const leader = byId.get(point.follow);
    const expected = [sample.lat, sample.lon];
    if (leader) lines.push({ id: `leader-${point.id}`, positions: [[leader.lat, leader.lon], expected], color: theme.primary, dash: 'reference' });
    lines.push({ id: `spacing-${point.id}`, positions: [[point.lat, point.lon], expected], color: theme.primary, dash: 'spacing' });
  });
  if (showPaths) Object.entries(paths).forEach(([id, path]) => {
    if (byId.has(id) && path.length > 1) lines.push({ id: `path-${id}`, positions: path,
      color: fleetMarkerColor(byId.get(id)?.color, theme.primary) });
  });
  const tileNotice = tileStatus?.request === layer && (tileStatus.failed ? 'Basemap tiles unavailable'
    : tileStatus.key !== layer ? `Using ${TILE_LAYERS[tileStatus.key]?.name}` : null);
  const preferred = settings.selectedProvider;
  const preferredName = preferred === MAPTILER ? 'MapTiler' : 'Mapbox';
  const preferredToken = preferred === MAPTILER ? maptilerToken : mapboxToken;
  const providerName = maptiler ? 'MapTiler' : 'Mapbox';
  const providerNotice = vectorFailed ? `${providerName} unavailable · Free map`
    : preferredToken && settings.fallbackReason && preferred !== LEAFLET ? `${preferredName} unavailable · Free map` : null;
  const notice = vector ? terrainFailed && 'Terrain unavailable' : tileNotice || providerNotice;
  const statusContent = notice && <><span>{notice}</span>
    {!vector && tileNotice && <button type="button" onClick={() => { setTileStatus(null); setAttempt(value => value + 1); }}>Retry tiles</button>}
  </>;
  const interrupt = event => {
    if (!event.target.closest?.('button, a, input, select, label, .fleet-map-controls')) interruptCamera();
  };
  return <div className="fleet-map-surface globe-map-container" onWheelCapture={interrupt} onDoubleClickCapture={interrupt}
    onTouchStartCapture={event => { if (event.touches.length > 1) interrupt(event); }} onKeyDownCapture={event => { if (event.key.startsWith('Arrow') || ['+', '-', '='].includes(event.key)) interrupt(event); }}>
    <div className="fleet-map-controls" role="group" aria-label="Map controls">
      <button type="button" aria-label={fitLabel} title={fitLabel} disabled={!current.length} onClick={() => navigate('fit')}>
        <FaCrosshairs aria-hidden="true" /><span>Fit</span>
      </button>
      <div className="fleet-map-layers" ref={layerControls}>
        <button ref={layerToggle} type="button" aria-expanded={open} aria-label="Layers" title="Map layers"
          onClick={() => setOpen(!open)}><FaLayerGroup aria-hidden="true" /><span>Layers</span></button>
        {open && <div className="fleet-map-layer-panel">
          <div className="fleet-map-layer-options">
            {((settings.isMapboxAvailable && mapboxToken) || (settings.isMapTilerAvailable && maptilerToken)) && <label>Provider
              <select value={vector ? provider : LEAFLET} onChange={event => {
                setProviderFailure(null); settings.setProvider(event.target.value);
              }}>
                <option value={LEAFLET}>Free map</option>
                {settings.isMapTilerAvailable && maptilerToken && <option value={MAPTILER}>MapTiler</option>}
                {settings.isMapboxAvailable && mapboxToken && <option value={MAPBOX}>Mapbox</option>}
              </select>
            </label>}
            {vector ? <>
              <label>Basemap<select value={style} onChange={event => setStyles({ ...chosenStyles, [provider]: event.target.value })}>
                {Object.entries(styles).map(([id, name]) => <option value={id} key={id}>{name}</option>)}
              </select></label>
              {settings.terrainAvailable !== false && <label><input type="checkbox" checked={terrain} onChange={event => {
                setTerrain(event.target.checked); setTerrainFailed(false);
                if (event.target.checked) navigate('terrain');
              }} /> 3D terrain</label>}
            </> : <label>Basemap<select value={layer} onChange={event => {
              setLayer(event.target.value); setUserTilePreference(event.target.value); setTileStatus(null);
            }}>
              {Object.entries(TILE_LAYERS).map(([id, entry]) => <option value={id} key={id}>{entry.name}</option>)}
            </select></label>}
            {origin && <label><input type="checkbox" checked={showOrigin} onChange={event => setShowOrigin(event.target.checked)} /> Origin</label>}
            {onTogglePaths && <label><input type="checkbox" checked={Boolean(showPaths)} onChange={onTogglePaths} /> Paths</label>}
            {canShowSpacing && <label><input type="checkbox"
              checked={Boolean(showSpacing)} onChange={onToggleSpacing} /> Spacing</label>}
          </div>
          <Link to="/runtime-admin#maps" onClick={() => {
            if (document.fullscreenElement) document.exitFullscreen?.();
          }}>Map settings</Link>
          {statusContent && <div className="fleet-map-layer-status" role="status">{statusContent}</div>}
        </div>}
      </div>
      {children}
    </div>
    <div className="fleet-map-navigation fleet-map-controls" role="group" aria-label="Map navigation">
      <button type="button" aria-label="Reset north and pitch" title="Reset north and pitch" disabled={!vector || (!orientation.bearing && !orientation.pitch)}
        onClick={() => navigate('north')}><FaCompass aria-hidden="true" style={{ transform: `rotate(${-orientation.bearing}deg)` }} /></button>
      <button type="button" aria-label="Zoom in" title="Zoom in" onClick={() => navigate('zoomIn')}><FaPlus aria-hidden="true" /></button>
      <button type="button" aria-label="Zoom out" title="Zoom out" onClick={() => navigate('zoomOut')}><FaMinus aria-hidden="true" /></button>
    </div>
    {!open && statusContent && <div className="fleet-map-status" role="status">{statusContent}</div>}
    <div className="fleet-map-canvas" data-provider={vector ? provider : LEAFLET}>
      {vector ? <FleetVectorMap key={`${provider}:${token}`} {...{ camera, points, guides, lines, onInspect, active, provider, token, styleUrl }}
        useTerrain={terrain && settings.terrainAvailable !== false} onFailure={failProvider} onTerrainFailure={failTerrain}
        bearing={orientation.bearing} /> : <LeafletFleetMap {...{ camera, points, guides, lines, onInspect, layer, attempt }} onTileStatus={setTileStatus} />}
    </div>
  </div>;
}
