import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaNetworkWired, FaTimes, FaTools } from 'react-icons/fa';
import DataSettingsPanel from '../../components/DataSettingsStatus';
import InfoHint from '../../components/InfoHint';
import useFetch from '../../hooks/useFetch';
import useObservationClock from '../../hooks/useObservationClock';
import { GCS_ROUTE_KEYS, unwrapFleetTelemetryPayload } from '../../services/gcsApiService';
import AircraftConnectionsDialog from './AircraftConnectionsDialog';
import { hasCamera } from '../cameraStatus';
import AircraftCameraSetup from './AircraftCameraSetup';
import AircraftRecoveryDialog from './AircraftRecoveryDialog';
import AircraftConfigurationStatus, { configurationEvidenceFromHeartbeat } from './AircraftConfigurationStatus';
import { telemetryPathLabel } from './telemetryConnection';

export function managesAircraft(hwId, mode) {
  return ['real', 'sitl'].includes(mode) && /^[1-9]\d*$/.test(hwId);
}

export default function AircraftDetail({ row, inspection, heartbeat, heartbeatError, connectionMode, operatorId, allowCredentialChange,
  onConnectionsSaved, onClose }) {
  const [dialog, setDialog] = useState(null);
  const telemetry = useFetch(GCS_ROUTE_KEYS.fleetTelemetry);
  const now = useObservationClock();
  const telemetryRow = unwrapFleetTelemetryPayload(telemetry?.data)?.[row.hwId];
  const telemetryCurrent = !telemetry?.error && telemetryRow?.telemetry_available === true;
  const path = telemetryPathLabel(telemetryRow?.connection, telemetryCurrent, telemetry?.meta, now);
  const configurationEvidence = configurationEvidenceFromHeartbeat(heartbeat);
  const dataSettings = row.dataSettings || { state: 'unknown', label: 'Unknown', tone: 'muted', detail: 'No data and settings evidence.' };
  const configurationCurrent = !heartbeatError && heartbeat?.presence?.heartbeat_recent === true;
  const canManage = managesAircraft(row.hwId, connectionMode);
  useEffect(() => {
    if (canManage && inspection?.action === 'connections') setDialog('connections');
  }, [canManage, inspection]);
  const closeButton = useRef(null);
  useLayoutEffect(() => {
    const previous = document.activeElement;
    closeButton.current?.focus();
    return () => { if (previous?.isConnected) previous.focus(); };
  }, []);
  const diagnostics = [['Access', row.auth], ['MAVLink', row.mavlink], ['Wi-Fi', row.connectivity]]
    .filter(([, item]) => item.state === 'local' || item.tone === 'warning' || item.tone === 'danger');
  const section = diagnostics.some(([name]) => name !== 'Access') ? 'sidecars' : 'access';
  const lastCheck = Number(row.gitStatus?.last_check);
  const facts = [
    ['Hardware', `H${row.hwId}`],
    ['Connection', row.presence.label, row.presence.detail, row.presence.tone],
    ...(path ? [['Telemetry path', path]] : []),
    [row.online ? 'Software' : 'Last known software', row.sync.label, row.branchOnly ? '' : row.sync.detail, row.online ? row.sync.tone : 'muted'],
    ['Revision', <code>{row.shortCommit}</code>],
    ['Update branch', row.branch, row.branchOnly && 'Same revision as GCS. The aircraft follows a different update branch.'],
    ['Last checked', lastCheck > 0 ? new Date(lastCheck).toLocaleString() : 'Unknown'],
    ...[['Startup', row.boot], ['Last update', row.nodeSyncRuntime], ...diagnostics]
      .filter(([, item]) => item.state !== 'unknown')
      .map(([name, item]) => [name, item.label, item.detail, item.tone]),
  ];
  return <aside className="fleet-aircraft-detail" aria-label={`Details for aircraft ${row.posId}`}
    onKeyDown={event => {
      if (event.key === 'Escape' && !dialog && !event.target.closest('[role="dialog"]')
        && !event.currentTarget.querySelector('[role="tooltip"]')) onClose();
    }}>
    <header><h2>{row.callsign || 'Aircraft ' + row.posId}</h2><button className="fleet-tool-icon" type="button" ref={closeButton} aria-label="Close aircraft details" title="Close details" onClick={onClose}><FaTimes /></button></header>
    <dl>
      {hasCamera(heartbeat) && <AircraftCameraSetup hwId={row.hwId} name={row.callsign || 'Aircraft ' + row.posId}
        runtimeMode={canManage ? connectionMode : null} requested={inspection?.action === 'camera' ? inspection : null} />}
      {facts.map(([name, value, detail, tone = '']) => <div key={name}>
        <dt>{name}{detail && <InfoHint hoverable placement="bottom" label={`About ${name.toLowerCase()}`} content={detail} />}</dt>
        <dd data-tone={tone}>{value}
          {name === 'Connection' && canManage && <button type="button" className="operator-button operator-button--ghost"
            onClick={() => setDialog('connections')}><FaNetworkWired aria-hidden="true" /> Manage addresses</button>}
        </dd>
      </div>)}
    </dl>
    <DataSettingsPanel key={row.hwId} hwId={row.hwId} expandRequest={inspection?.action === 'data' ? inspection : null} status={dataSettings} canResync={canManage} onRefresh={onConnectionsSaved} />
    {configurationEvidence && <AircraftConfigurationStatus evidence={configurationEvidence} current={configurationCurrent}
      onRecover={canManage ? () => setDialog('recovery') : undefined} />}
    {dialog === 'connections' && canManage && <AircraftConnectionsDialog hwId={row.hwId} runtimeMode={connectionMode}
      telemetryRow={telemetryRow} telemetryCurrent={telemetryCurrent} telemetryClock={telemetry?.meta}
      onClose={() => setDialog(null)} onSaved={onConnectionsSaved} />}
    {dialog === 'recovery' && canManage && <AircraftRecoveryDialog hwId={row.hwId} runtimeMode={connectionMode}
      operatorId={operatorId} allowCredentialChange={allowCredentialChange}
      repairEvidence={configurationCurrent ? configurationEvidence : null}
      onClose={() => setDialog(null)} onSaved={onConnectionsSaved} />}
    <Link to={'/maintenance?section=' + section + '&hw_id=' + encodeURIComponent(row.hwId)}><FaTools aria-hidden="true" /> Maintenance</Link>
  </aside>;
}
