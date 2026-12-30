import React, { useEffect, useId, useRef, useState } from 'react';
import { MapContainer, TileLayer, useMapEvents } from 'react-leaflet';
import {
  LEAFLET_DEFAULTS,
  getUserTilePreference,
  setUserTilePreference,
  getLeafletTileLayerConfig,
  resolveTileLayerKey,
  TILE_LAYERS,
} from '../../config/mapConfig';

const LeafletMapEventBridge = ({ eventHandlers }) => {
  useMapEvents(eventHandlers);
  return null;
};

export default function LeafletMapBase({
  center = [35.6895, 139.6917], zoom = 13, style, children, showLayerControl = true, defaultLayer,
  onClick, className = '', layerAttempt = 0, onTileStatus, eventHandlers = {}, ...mapContainerProps
}) {
  const selectId = useId();
  const [pickedLayer, setPickedLayer] = useState(null);
  const chosen = pickedLayer?.defaultLayer === defaultLayer ? pickedLayer?.key : null;
  const request = resolveTileLayerKey(chosen || defaultLayer || getUserTilePreference());
  const requestId = `${request}:${layerAttempt}`;
  const [fallbackId, setFallbackId] = useState(null);
  const [failedId, setFailedId] = useState(null);
  const active = getLeafletTileLayerConfig(fallbackId === requestId ? 'osm' : request);
  const tileId = `${requestId}:${active.key}`;
  const counts = useRef({});
  const timeout = useRef(null);
  const failed = failedId === tileId;

  useEffect(() => {
    onTileStatus?.({ key: active.key, request, failed });
  }, [active.key, request, failed, onTileStatus]);
  useEffect(() => () => {
    if (timeout.current?.id === tileId) clearTimeout(timeout.current.timer);
  }, [tileId]);

  const initCounts = () => { counts.current = { id: tileId, errors: 0, successes: 0 }; };
  const reportFailure = () => {
    if (active.key !== 'osm') setFallbackId(requestId);
    else setFailedId(tileId);
  };
  const stopTimer = () => clearTimeout(timeout.current?.timer);
  const tileEvents = {
    loading: () => {
      initCounts();
      stopTimer();
      timeout.current = { id: tileId, timer: setTimeout(reportFailure, 12000) };
    },
    tileload: () => {
      if (counts.current.id !== tileId) initCounts();
      counts.current.successes += 1;
      stopTimer();
      if (failed) setFailedId(null);
    },
    tileerror: () => {
      if (counts.current.id !== tileId) initCounts();
      counts.current.errors += 1;
    },
    load: () => {
      stopTimer();
      const { id, errors, successes } = counts.current;
      if (id === tileId && errors && !successes) reportFailure();
    },
  };
  const chooseLayer = event => {
    const next = event.target.value;
    setFallbackId(null);
    setFailedId(null);
    setPickedLayer({ key: next, defaultLayer });
    setUserTilePreference(next);
  };

  return <div className={`mds-map-container ${className}`} style={style}>
    {showLayerControl && <div className="mds-map-overlay mds-tile-layer-control">
      <label htmlFor={selectId}>Tile Layer</label>
      <select id={selectId} value={request} onChange={chooseLayer}>
        {Object.entries(TILE_LAYERS).map(([key, cfg]) => <option key={key} value={key}>{cfg.name}</option>)}
      </select>
    </div>}
    {!onTileStatus && (failed || active.key !== request) && <div className="mds-map-overlay mds-tile-fallback-notice" role="status">
      {failed ? 'Basemap tiles unavailable' : `Using ${active.name}`}
    </div>}
    <MapContainer center={center} zoom={zoom} minZoom={LEAFLET_DEFAULTS.minZoom} maxZoom={LEAFLET_DEFAULTS.maxZoom}
      maxBounds={LEAFLET_DEFAULTS.maxBounds} maxBoundsViscosity={LEAFLET_DEFAULTS.maxBoundsViscosity} worldCopyJump={LEAFLET_DEFAULTS.worldCopyJump}
      scrollWheelZoom style={{ width: '100%', height: '100%' }} {...mapContainerProps}>
      <LeafletMapEventBridge eventHandlers={onClick ? { ...eventHandlers, click: onClick } : eventHandlers} />
      <TileLayer key={tileId} url={active.url} attribution={active.attribution} subdomains={active.subdomains}
        referrerPolicy={active.key === 'osm' ? 'strict-origin-when-cross-origin' : false} maxNativeZoom={active.maxNativeZoom} maxZoom={LEAFLET_DEFAULTS.maxZoom} noWrap eventHandlers={tileEvents} />
      {children}
    </MapContainer>
  </div>;
}
