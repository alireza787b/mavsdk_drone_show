import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaExternalLinkAlt } from 'react-icons/fa';
import FleetMapSurface from '../../components/map/FleetMapSurface';
import useFleetMapPaths from '../../components/map/useFleetMapPaths';
import MapAircraftInspector from '../../components/MapAircraftInspector';
import ViewFullscreen from '../../components/ViewFullscreen';
import useFetch from '../../hooks/useFetch';
import { GCS_ROUTE_KEYS } from '../../services/gcsApiService';
import { canPlace } from '../../utilities/liveSceneCamera';
import { currentHeading } from '../../utilities/swarmSpacing';
import { getDroneReferenceNowMs } from '../../utilities/droneRuntimeStatus';
import { renderedFleetAircraft } from './fleetDisplay';
import { fleetFormationRole } from './fleetFormation';

function mapPosition(item) {
  const { latitude, longitude } = item.position;
  return [latitude, longitude, item.altitude?.trustedForMap ? item.altitude.value : null];
}

/** Read-only spatial view of the same fleet and command-recipient set. */
export default function FleetMap({ aircraft, selectedIds, onInspect, onShowUnmapped, inspected, formationById = new Map(),
  focusedCluster, highlightedIds, spacing, showSpacing, onToggleSpacing, cameraMemory, nowMs }) {
  const mapped = renderedFleetAircraft(aircraft, 'map');
  const root = useRef(null);
  const [locate, setLocate] = useState(null);
  const [tracking, setTracking] = useState(null);
  const [showPaths, setShowPaths] = useState(false);
  const { data: originData, error: originError } = useFetch(GCS_ROUTE_KEYS.origin);
  const origin = !originError && canPlace(originData, 'top') ? originData : null;
  const canLocate = mapped.some(item => item.id === inspected?.id);
  const inspectionId = inspected?.id;
  useEffect(() => { setTracking(null); setLocate(null); }, [inspectionId]);
  useEffect(() => { if (!canLocate) setTracking(null); }, [canLocate]);
  const paths = useFleetMapPaths(mapped.map(item => ({ id: item.id, position: mapPosition(item) })));
  const points = mapped.map(item => {
    const follow = formationById.get(item.id)?.follow;
    const role = fleetFormationRole(item.id, follow);
    const raw = item.raw;
    return { id: item.id, lat: item.position.latitude, lon: item.position.longitude, label: item.label,
      accessibleName: `Inspect ${item.label} · H${item.id}${role ? ` · ${role}` : ''}`,
      color: raw?.marker_color, attention: item.attention, selected: inspectionId === item.id,
      heading: raw && currentHeading(raw, getDroneReferenceNowMs(raw, nowMs)),
      recipient: selectedIds.has(item.id), focused: highlightedIds?.has(item.id), follow: follow == null ? null : String(follow) };
  });
  const follow = formationById.get(inspectionId)?.follow;
  const inspectorDrone = inspected && { displayName: inspected.label, position: mapPosition(inspected), noMapFix: !inspected.position.current,
    pos_id: inspected.raw.pos_id, ip: inspected.raw.ip, distance_to_home_m: inspected.raw.distance_to_home_m, follow };
  return <section className="fleet-map" ref={root} aria-label="Aircraft map">
    <div className="fleet-map-stage">
      <FleetMapSurface {...{ points, locate, tracking, origin, spacing, showSpacing, onToggleSpacing, paths, showPaths, cameraMemory }}
        fitScope={focusedCluster?.id || 'all'} fitLabel="Fit aircraft" onInspect={onInspect}
        onTrack={setTracking} onTogglePaths={() => setShowPaths(value => !value)} canShowSpacing={focusedCluster?.drones.length > 1}>
        <ViewFullscreen container={root} />
        <Link to="/globe-view" target="_blank" rel="noopener noreferrer" title="3D / Globe (new tab)" aria-label="3D / Globe (new tab)">
          <FaExternalLinkAlt aria-hidden="true" /><span>3D / Globe</span>
        </Link>
        {mapped.length !== aircraft.length && <button className="fleet-map-unmapped" type="button" onClick={onShowUnmapped}
          title={`${aircraft.length - mapped.length} without current position`}>{aircraft.length - mapped.length} without position</button>}
      </FleetMapSurface>
      {inspected && <MapAircraftInspector key={inspected.id} drone={inspectorDrone} item={inspected} canLocate={canLocate}
        onClose={() => onInspect(null)} onLocate={() => setLocate({ id: inspected.id })}
        onTrack={() => setTracking(tracking ? null : inspected.id)} tracking={tracking === inspected.id}
        spacing={spacing?.get(inspected.id)} parentName={follow != null && String(follow) !== '0'
          ? aircraft.find(item => item.id === String(follow))?.label || `H${follow}` : null} />}
    </div>
  </section>;
}
