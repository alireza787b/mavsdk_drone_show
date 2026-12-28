import React, { useState, useMemo } from 'react';
import { FaExclamationTriangle, FaGlobeAmericas, FaRedoAlt, FaSatelliteDish } from 'react-icons/fa';
import { useNavigate } from 'react-router-dom';

import Globe from '../components/Globe';
import GlobeMapView from '../components/GlobeMapView';
import { AircraftActions, AircraftMenuProvider, useAircraftMenu } from '../components/AircraftMenu';
import IdentityDoctrineStrip from '../components/IdentityDoctrineStrip';
import ViewModeToggle, { VIEW_MODES } from '../components/map/ViewModeToggle';
import {
  ActionIconButton,
  EmptyState,
  PageShell,
  StatusBadge,
} from '../components/ui';
import '../styles/GlobeView.css';

import useFleetResources from '../features/fleet-overview/useFleetResources';
import { buildGlobeDroneViewModels } from '../utilities/globeTelemetryViewModel';
import { globeAircraftLabel, normalizeComparableId } from '../utilities/missionIdentityUtils';
import { getPlotThemeColors } from '../utilities/plotThemeColors';

function GlobeAircraftStrip({ drones, selectedDroneId, onSelectDrone }) {
  const menu = useAircraftMenu();
  return (
    <div className="globe-tactical-strip" aria-label="Live drone selection strip">
      <div className="globe-tactical-strip__drones">
        {drones.map((drone) => {
          const droneId = String(drone.hw_id);
          const selected = String(selectedDroneId || '') === droneId;
          const label = globeAircraftLabel(drone);
          return (
            <div className="globe-tactical-strip__aircraft" key={droneId}>
              <button
                type="button"
                className={[
                  'globe-tactical-strip__chip',
                  selected ? 'selected' : '',
                  drone.runtime_indicator_class ? `runtime-${drone.runtime_indicator_class}` : '',
                ].filter(Boolean).join(' ')}
                style={{ '--mds-drone-marker-color': drone.marker_color || getPlotThemeColors().primary }}
                onClick={() => onSelectDrone(selected ? null : droneId)}
                aria-label={`Select ${label} on the active view`}
                {...menu.bind(droneId)}
              >
                {label}
              </button>
              <AircraftActions id={droneId} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

const GlobeView = () => {
  const resources = useFleetResources();
  const navigate = useNavigate();
  const [viewMode, setViewMode] = useState(VIEW_MODES.SCENE_3D);
  const [selectedDroneId, setSelectedDroneId] = useState(null);
  const drones = useMemo(() => buildGlobeDroneViewModels(
    Object.fromEntries(resources.drones.map(row => [String(row.hw_id ?? row.hw_ID), row])),
    resources.config.response?.data || [], resources.nowMs,
  ), [resources.drones, resources.config.response, resources.nowMs]);
  const byId = new Map(drones.map((drone) => [String(drone.hw_id), drone]));
  const members = useMemo(() => {
    const assignments = new Map(resources.swarm.map((row) => [normalizeComparableId(row.hw_id), row]));
    return drones.map((drone) => ({
      hw_id: String(drone.hw_id),
      follow: assignments.get(normalizeComparableId(drone.hw_id))?.follow ?? null,
      callsign: drone.operator_alias || drone.callsign,
    }));
  }, [drones, resources.swarm]);
  const isLoading = resources.loading;
  const error = !resources.telemetry.response && resources.telemetry.error
    ? 'Aircraft updates are unavailable. Reconnecting.' : null;
  const fetchDrones = () => { resources.telemetry.refresh(); resources.config.refresh(); };
  const onAircraftAction = (action, id) => {
    if (!byId.has(id)) return;
    if (action === 'inspect') setSelectedDroneId(id);
    else navigate('/swarm-design', { state: { aircraftIntent: { id, action } } });
  };

  const renderChrome = (content, { showStrip = drones.length > 0 } = {}) => (
    <PageShell
      className="globe-view-container"
      eyebrow="Live visualization"
      title="Fleet Map"
      icon={<FaGlobeAmericas />}
      docsRoute="/globe-view"
      status={(
        <StatusBadge tone={resources.telemetry.error ? 'warning' : 'info'}>
          {resources.telemetry.error ? 'Updates delayed' : `${drones.length} aircraft`}
        </StatusBadge>
      )}
    >
      <AircraftMenuProvider scope={`globe:${viewMode}`} members={members} onAction={onAircraftAction}
        canJog={(id) => byId.get(id)?.flightState === 'Airborne'}>
        <IdentityDoctrineStrip surface="globe-view" className="globe-view-doctrine" />
        <div className="globe-view-toolbar">
          <ViewModeToggle viewMode={viewMode} onChange={setViewMode} />
          {showStrip && <GlobeAircraftStrip drones={drones} selectedDroneId={selectedDroneId} onSelectDrone={setSelectedDroneId} />}
        </div>
        {content}
      </AircraftMenuProvider>
    </PageShell>
  );

  if (isLoading) {
    return renderChrome(
      <EmptyState
        className="globe-view-state"
        icon={<span className="globe-view-state__radar"><FaSatelliteDish /></span>}
        title="Loading telemetry"
        detail="Connecting to the fleet stream and mission configuration."
      />,
      { showStrip: false },
    );
  }

  if (error) {
    return renderChrome(
      <EmptyState
        className="globe-view-state"
        icon={<FaExclamationTriangle />}
        title="Telemetry unavailable"
        detail={error}
        action={(
          <ActionIconButton icon={<FaRedoAlt />} label="Retry fleet telemetry load" onClick={fetchDrones}>
            Retry
          </ActionIconButton>
        )}
      />,
      { showStrip: false },
    );
  }

  if (drones.length === 0) {
    return renderChrome(
      <EmptyState
        className="globe-view-state"
        icon={<FaSatelliteDish />}
        title="No telemetry targets"
        detail="No configured or live drones are available for the current runtime."
      />,
      { showStrip: false },
    );
  }

  return renderChrome(
    <>
      {viewMode === VIEW_MODES.SCENE_3D ? (
        <Globe drones={drones} selectedDroneId={selectedDroneId} onSelectDrone={setSelectedDroneId} />
      ) : (
        <GlobeMapView drones={drones} selectedDroneId={selectedDroneId} onSelectDrone={setSelectedDroneId} />
      )}
    </>,
  );
};

export default GlobeView;
