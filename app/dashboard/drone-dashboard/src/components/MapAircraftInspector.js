import React, { useEffect, useRef } from 'react';
import { FaCrosshairs, FaTimes } from 'react-icons/fa';
import AircraftSoftwareStatus from './AircraftSoftwareStatus';
import DataSettingsPanel from './DataSettingsStatus';
import { AircraftActions, useAircraftMenu } from './AircraftMenu';
import '../styles/MapAircraftInspector.css';

const stale = measurement => measurement.stale ? ' · last known' : '';

export default function MapAircraftInspector({ drone, onClose, item, onLocate, onTrack, tracking, canLocate, parentName, spacing }) {
  const menu = useAircraftMenu();
  const closeButton = useRef(null);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const trigger = document.activeElement;
    closeButton.current.focus({ preventScroll: true });
    return () => { if (trigger?.isConnected) trigger.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => {
    const escape = event => {
      if (event.key !== 'Escape' || menu.active || event.defaultPrevented) return;
      event.preventDefault();
      close.current();
    };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [menu.active]);
  const { id, raw, position, runtime, battery, flightMode, network, gps } = item;
  const age = runtime.telemetryAgeSec;
  const height = drone.position[2];
  return <aside className="fleet-map-inspector" aria-label="Aircraft inspector">
    <header>
      <div><small>H{id}{drone.pos_id && ` · P${drone.pos_id}`}</small><h2>{drone.displayName}</h2></div>
      <AircraftActions id={id} />
      <button ref={closeButton} type="button" onClick={onClose} aria-label="Close aircraft details" title="Close aircraft details"><FaTimes /></button>
    </header>
    <div className="fleet-map-inspector__summary">
      <strong>{String(drone.follow) === '0' ? 'Leader' : parentName ? `Follows ${parentName}` : 'No formation role'}</strong>
      <span>{item.flightState} · {flightMode.label}{stale(flightMode)}</span>
      <span>{Number.isFinite(height) && !drone.noMapFix ? `${height.toFixed(1)} m MSL` : 'MSL unavailable'}</span>
      <span>{age == null ? 'No telemetry' : `${item.current ? 'Updated' : 'Last seen'} ${age} s ago`}</span>
    </div>
    {!position.current && <p className="fleet-map-inspector__note">{position.reason || 'No current map position'}</p>}
    <div className="fleet-map-inspector__camera">
      <button type="button" disabled={!canLocate} onClick={onLocate}><FaCrosshairs aria-hidden="true" /> Locate</button>
      <button type="button" disabled={!canLocate} aria-pressed={tracking} onClick={onTrack}>{tracking ? 'Stop tracking' : 'Track'}</button>
    </div>
    <dl>
      <dt>Battery</dt><dd>{battery.text}{stale(battery)}</dd>
      <dt>Home</dt><dd>{position.current && Number.isFinite(drone.distance_to_home_m)
        ? drone.distance_to_home_m.toFixed(1) + ' m' : 'Unavailable'}</dd>
      {spacing && <><dt>Horizontal spacing</dt><dd>{spacing.reason || spacing.distanceM.toFixed(2) + ' m off plan'}</dd></>}
    </dl>
    <AircraftSoftwareStatus hwId={id} online={raw.data_settings_feed_current === true && raw.data_settings_heartbeat?.online === true} />
    <DataSettingsPanel hwId={id} status={item.dataSettings} />
    <details><summary>Details</summary><dl>
      <dt>GNSS</dt><dd>{gps.label}{stale(gps)}</dd>
      <dt>Satellites</dt><dd>{gps.satellites ?? 'Unknown'}{stale(gps)}</dd>
      <dt>Position</dt><dd>{position.current ? `${position.latitude.toFixed(6)}, ${position.longitude.toFixed(6)}` : 'Unavailable'}</dd>
      <dt>Network</dt><dd>{network.label} {network.interface}{stale(network)}</dd>
      <dt>Configured IP</dt><dd>{drone.ip || 'Unknown'}</dd>
      <dt>Hardware</dt><dd>H{id}</dd>
      <dt>Position slot</dt><dd>{drone.pos_id ? 'P' + drone.pos_id : 'Unknown'}</dd>
      <dt>Last position</dt><dd>{raw.global_position_timestamp_ms > 0
        ? new Date(raw.global_position_timestamp_ms).toLocaleString() : 'Unknown'}</dd>
    </dl></details>
  </aside>;
}
