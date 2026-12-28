import React, { memo, useEffect, useId, useRef } from 'react';
import { Link } from 'react-router-dom';
import { FaExclamationTriangle, FaExclamationCircle, FaHourglassHalf, FaRegClock, FaUnlink, FaTimes, FaBatteryHalf, FaArrowsAltV, FaSatellite, FaBroadcastTower, FaRoute, FaWifi, FaEthernet, FaUsb } from 'react-icons/fa';
import { DRONE_MISSION_TYPES } from '../../constants/droneConstants';
import { normalizeRuntimeIp } from '../../utilities/missionIdentityUtils';
import { Px4ArmingDetails, usePx4Presentation } from '../../components/ui/Px4ArmingStatus';
import { BatteryGauge, WifiStrength } from './FleetStatusInstruments';
import DataSettingsPanel, { DataSettingsBadge } from '../../components/DataSettingsStatus';
import AircraftSoftwareStatus from '../../components/AircraftSoftwareStatus';
import { AircraftActions, useAircraftMenu } from '../../components/AircraftMenu';
import { classifyDataSettings } from '../../utilities/dataSettingsStatus';
import { fleetFormationRole } from './fleetFormation';

export function AircraftSymbol({ item }) {
  const state = ({ Grounded: 'grounded', Airborne: 'airborne', 'Taking off': 'taking-off', Landing: 'landing' })[item?.flightState] || 'unknown';
  return <svg viewBox="0 0 24 24" className={`fleet-aircraft-symbol fleet-state-symbol is-${state}`} data-state={state} aria-hidden="true">
    {state === 'unknown' ? <><path d="M5 5h14v14H5z" strokeDasharray="3 2" /><path d="M10 9a2 2 0 0 1 4 0c0 2-2 2-2 4M12 16v1" /></>
      : state === 'grounded' ? <><circle cx="12" cy="10" r="4" /><path d="M5 19h14M8 15v4M16 15v4" /></>
        : state === 'airborne' ? <path d="m12 3 8 15-8-4-8 4z" />
          : state === 'taking-off' ? <><path d="M12 18V4m-5 5 5-5 5 5M5 21h14" /></>
            : <path d="M12 3v14m-5-5 5 5 5-5M5 21h14" />}
  </svg>;
}

/** Front-profile schematic: intentionally does not depict a rotor count or heading. */
function AircraftPortrait({ item }) {
  const conditions = item.issues.filter((issue) => ['danger', 'warning'].includes(issue.tone));
  const warning = conditions.some((issue) => issue.tone === 'danger');
  const AlertIcon = warning ? FaExclamationCircle : FaExclamationTriangle;
  // Flight phase, runtime/link evidence and aircraft conditions occupy distinct
  // fixed slots. None changes command selection or acknowledges an alert.
  const status = item.current || item.linkAttention === 'pending' ? null
    : item.runtime.indicatorClass === 'lost'
      ? { key: 'lost', Icon: FaUnlink, label: 'Link lost', tone: 'warning' }
      : item.availability.label === 'Offline'
        ? { key: 'offline', Icon: FaUnlink, label: 'Heartbeat offline', tone: 'muted' }
        : item.boot.active
          ? { key: 'initializing', Icon: FaHourglassHalf, label: 'Initializing', tone: 'warning' }
          : item.availability.available
            ? { key: 'delayed', Icon: FaRegClock, label: 'Flight telemetry unavailable', tone: 'warning' }
            : null;
  const StatusIcon = status?.Icon;
  return <span className="fleet-aircraft__portrait" data-state={item.flightState.toLowerCase()}>
    <svg className="fleet-aircraft__schematic" viewBox="0 0 96 80" aria-hidden="true">
      <g className="fleet-aircraft__airframe">
        <path d="m17 34 18 8m26 0 18-8M17 27v8m62-8v8" />
        <ellipse cx="17" cy="23" rx="14" ry="3" /><ellipse cx="79" cy="23" rx="14" ry="3" />
        <path className="fleet-aircraft__body" d="m37 33 22 0 7 12-8 9H38l-8-9z" />
        <path d="m39 54-5 11H23m34-11 5 11h11M42 40h12" />
      </g>
    </svg>
    {status && <span className={`fleet-aircraft__status-badge tone-${status.tone}`} data-status={status.key} title={status.label} aria-label={status.label}>
      <StatusIcon aria-hidden="true" />
    </span>}
    {conditions.length > 0 && <span className={`fleet-aircraft__alert-badge tone-${warning ? 'danger' : 'warning'}`}
      title={`${conditions.length} aircraft conditions · ${warning ? 'warning' : 'caution'} · open aircraft details`}
      aria-label={`${warning ? 'Warning' : 'Caution'}: ${conditions.length} aircraft conditions`}>
      <AlertIcon aria-hidden="true" /><small>{conditions.length}</small>
    </span>}
    <span className="fleet-aircraft__phase-marker"><AircraftSymbol item={item} /></span>
  </span>;
}

const METRIC_ICONS = { battery: FaBatteryHalf, altitude: FaArrowsAltV, gnss: FaSatellite, link: FaBroadcastTower, mission: FaRoute };
const NETWORK_ICONS = { wifi: FaWifi, ethernet: FaEthernet, usb_modem: FaUsb };
function Metric({ kind, label, value, displayValue = value, stale = false, tone = '', icon, children, help }) {
  const Icon = icon || METRIC_ICONS[kind];
  const presentation = displayValue === 'Unknown' ? '—' : displayValue;
  return <span className={`fleet-aircraft__metric fleet-aircraft__metric--${kind}${tone ? ` tone-${tone}` : ''}`} data-stale={stale}
    title={help || `${kind === 'link' ? 'Heartbeat age / reported signal' : label}: ${value}${stale ? ' · Last known' : ''}`} aria-label={`${label}: ${value}${stale ? ', Last known' : ''}`}>
    <span>{children || <>{Icon && <Icon aria-hidden="true" />}<span className="fleet-aircraft__value">{presentation}</span></>}</span>
  </span>;
}

function altitudeReference(altitude) {
  return ({
    relative_home: 'Height above this aircraft’s PX4 home, not terrain or a shared fleet datum.',
    local_ned: 'Height relative to this aircraft’s local NED origin.',
    absolute_msl: 'Estimated elevation above mean sea level, shared by the fleet.',
    baro: 'Barometric altitude estimate.',
  })[altitude.source] || 'Altitude reference unknown.';
}

function altitudeText(altitude) {
  return altitude.value == null ? 'Unknown' : `${Number(altitude.value).toFixed(1)} m ${altitude.label}`;
}

function altitudeSourceText(sample, label = '') {
  return sample?.value == null ? 'Unavailable' : `${sample.value.toFixed(1)} m${label ? ` ${label}` : ''}${sample.stale ? ' · last known' : ''}`;
}

function compactAltitude(altitude) {
  if (altitude.value == null) return '—';
  const value = Number(altitude.value);
  return `${Math.abs(value) >= 100 ? Math.round(value) : Number(value.toFixed(1))}\u00a0m ${altitude.label}`;
}

function heartbeatText(availability) {
  return availability.ageSec == null ? 'Unknown' : `${availability.label} · ${Math.round(availability.ageSec)}s`;
}

export const AircraftTile = memo(function AircraftTile({ item, selected, inspected, onInspect, onToggle, selectionDisabled = false, list = false, parentName, follow, clusterFocused = false }) {
  const observation = item;
  item = item.presentation || item;
  const menu = useAircraftMenu();
  const role = fleetFormationRole(item.id, follow, parentName);
  const accessibleName = item.label.endsWith(`H${item.id}`) ? item.label : `${item.label} · H${item.id}`;
  const hintId = useId();
  const { verdict, retained } = usePx4Presentation(item.preflight, item.raw || null, item.id);
  const armingLabel = item.flightCondition
    ? `${item.flightCondition.retained ? 'Last reported · ' : ''}${item.flightCondition.label}`
    : verdict ? `${retained ? 'Last reported · ' : ''}${verdict.label} · ${verdict.mode}` : 'PX4 report unavailable';
  const issue = item.issues[0];
  const networkDetails = item.network.current ? ` · ${item.network.label}${item.network.percent !== null ? ` ${Math.round(item.network.percent)}%` : item.network.type === 'wifi' ? ' · signal unavailable' : ''}`
    : item.network.reportedPercent != null ? ` · Last reported Wi-Fi ${Math.round(item.network.reportedPercent)}%` : '';
  const linkText = `${heartbeatText(item.availability)}${networkDetails}`;
  const altitudeHelp = item.altitude.value == null ? 'Altitude unavailable'
    : `${altitudeText(item.altitude)}${item.altitude.stale ? ' · Last known' : ''} · ${altitudeReference(item.altitude)}`;
  const networkHelp = `${item.availability.label} heartbeat${networkDetails}${item.network.ssid ? ` · SSID ${item.network.ssid}${item.network.stale ? ' (last known)' : ''}` : ''}${item.network.interface ? ` · ${item.network.interface}` : ''}`;
  const batteryHelp = item.battery.available
    ? `${item.battery.text}${item.battery.stale ? ' · Last known' : ''} · ${item.battery.label}`
    : 'Battery unavailable';
  return <article className={`fleet-aircraft ${list ? 'fleet-aircraft--row' : ''} ${selected ? 'is-selected' : ''} ${inspected ? 'is-inspected' : ''}${clusterFocused ? ' is-cluster-focused' : ''}`}
    data-aircraft-id={item.id} data-current={observation.current} data-observed-availability={observation.availability.label.toLowerCase()} data-flight-state={item.flightState.toLowerCase()} data-readiness={item.readiness.status} data-availability={item.availability.label.toLowerCase()} data-link-attention={item.linkAttention}
    data-px4-arming={verdict ? (verdict.can_arm ? 'allowed' : 'denied') : 'unconfirmed'} data-px4-flight={item.flightCondition?.status}>
    <label className="fleet-aircraft__recipient" title={`${selected ? 'Remove from' : 'Add to'} command recipients`}>
      <input type="checkbox" checked={selected} disabled={selectionDisabled}
        aria-label={item.label === accessibleName ? `Include ${item.label}` : `Include ${item.label} (H${item.id})`} onChange={() => onToggle(item.id)} />
      {selected && <span className="fleet-visually-hidden" aria-label={`Command recipient: ${accessibleName}`}>Included</span>}
    </label>
    <AircraftActions id={item.id} />
    <button type="button" className="fleet-aircraft__inspect" title={armingLabel} onClick={() => onInspect(item.id)} aria-label={`Inspect ${accessibleName}`}
      aria-describedby={hintId} {...menu.bind(item.id)}>
      <span className="fleet-aircraft__identity"><span><strong title={item.label}>{item.label}</strong>
        {role && <small className="fleet-aircraft__formation-role">{role}</small>}
        {item.identity.alias && <small>H{item.id}{item.identity.posId ? ` · P${item.identity.posId}` : ''}</small>}</span>
        <DataSettingsBadge compact status={observation.dataSettings || classifyDataSettings(null, false)} /></span>
      <span className="fleet-aircraft__flight">
        <AircraftPortrait item={item} />
        <span className="fleet-aircraft__state">
          <strong>{item.flightState === 'Unknown' ? 'Flight state unknown' : item.flightState}</strong>
          <small className="fleet-aircraft__mode" data-stale={item.flightMode.stale}
            aria-label={`Flight mode: ${item.flightMode.label}${item.flightMode.stale ? ', Last known' : ''}`}>
            {item.flightMode.label}</small>
          {item.mission.known && item.mission.value !== DRONE_MISSION_TYPES.NONE && <Metric kind="mission" label="Mission" value={item.mission.label} stale={item.mission.stale} />}
        </span>
      </span>
      <span className="fleet-aircraft__instruments">
        <Metric kind="gnss" label="GNSS" value={`${item.gps.label} · ${item.gps.satellites ?? '—'} sats`}
          displayValue={item.gps.label} stale={item.gps.stale} />
        <Metric kind="altitude" label="Altitude" value={altitudeText(item.altitude)} displayValue={compactAltitude(item.altitude)} stale={item.altitude.stale} help={altitudeHelp} />
        <Metric kind="link" label="Link" value={linkText} displayValue={null} help={networkHelp} icon={NETWORK_ICONS[item.network.type]}>
          {item.network.type === 'wifi' && <WifiStrength percent={item.network.reportedPercent} />}
        </Metric>
        <Metric kind="battery" label="Battery" value={item.battery.text}
          stale={item.battery.stale} tone={item.battery.current ? item.battery.tone : 'muted'} help={batteryHelp}><BatteryGauge battery={item.battery} /></Metric>
      </span>
      <span id={hintId} className="fleet-aircraft__focus-help fleet-visually-hidden">
        {role && `${role}. `}
        {item.flightState}. Flight mode: {item.flightMode.label}{item.flightMode.stale ? ', last known' : ''}.
        {` ${armingLabel}.`}
        {issue ? ` ${issue.label}.` : ''} {altitudeHelp} {item.battery.available ? `Battery: ${batteryHelp}` : batteryHelp}. Link: {networkHelp}.
      </span>
    </button>
  </article>;
});

const MISSION_ROUTES = { [DRONE_MISSION_TYPES.DRONE_SHOW_FROM_CSV]: '/drone-show',
  [DRONE_MISSION_TYPES.SMART_SWARM]: '/swarm-design', [DRONE_MISSION_TYPES.CUSTOM_CSV_DRONE_SHOW]: '/custom-show',
  [DRONE_MISSION_TYPES.SWARM_TRAJECTORY]: '/swarm-trajectory', [DRONE_MISSION_TYPES.QUICKSCOUT]: '/quickscout' };

export function AircraftInspector({ item, onClose, onMove, onAction, onMore, refreshTelemetry, parentName, follow, spacing }) {
  const dialog = useRef(null);
  const NetworkIcon = NETWORK_ICONS[item.network.type] || FaBroadcastTower;
  useEffect(() => {
    const element = dialog.current;
    const previous = document.activeElement;
    if (element.showModal) element.showModal();
    else element.setAttribute('open', '');
    return () => { element.close?.(); if (previous?.isConnected) previous.focus({ preventScroll: true }); };
  }, []);
  const mission = item.mission.value;
  const presentation = item.presentation || item;
  const role = fleetFormationRole(item.id, follow, parentName);
  const additionalAltitudeSources = Object.entries(item.altitudeSources).filter(([source, sample]) =>
    !['absolute_msl', 'local_ned'].includes(source) && !(source === 'relative_home' && sample.reference_status === 'verified'));
  const detailedIssues = Array.from(new Map([...(item.rawIssues || []), ...item.issues].map(issue => [issue.key, issue])).values());
  return <dialog ref={dialog} className="fleet-inspector" aria-labelledby="fleet-inspector-title"
    onCancel={(event) => { event.preventDefault(); onClose(); }} onClick={(event) => { if (event.target === event.currentTarget) onClose(); }}>
    <div className="fleet-inspector__body">
      <header><div><small>AIRCRAFT · H{item.id}{item.raw.pos_id != null ? ` · P${item.raw.pos_id}` : ''}</small><h2 id="fleet-inspector-title">{item.label}</h2></div>
        <button type="button" onClick={onClose} aria-label="Close aircraft details"><FaTimes /></button></header>
      <div className="fleet-inspector__state"><AircraftSymbol item={presentation} /><div><strong>{presentation.flightState === 'Unknown' ? 'Flight state unknown' : presentation.flightState}</strong>
        <p>{item.current ? 'Live telemetry' : item.presentation ? 'Last known · reconnecting' : `${item.runtime.label} · current flight state unavailable`}</p></div></div>
      {item.lastKnown && !item.presentation && <p className="fleet-inline-warning">Measurements below are last known, not current.</p>}
      <AircraftSoftwareStatus hwId={item.id} online={item.raw.data_settings_feed_current === true
        && item.raw.data_settings_heartbeat?.online === true} />
      <DataSettingsPanel key={item.id} hwId={item.id} status={item.dataSettings || classifyDataSettings(null, false)} />
      {!!detailedIssues.length && <section aria-label="Aircraft alerts"><h3 className="fleet-inspector__alert-title">Aircraft alerts <small>{detailedIssues.length}</small></h3>
        <ul className="fleet-inspector__issues">{detailedIssues.map((issue) => <li className={`tone-${issue.tone}`} key={issue.key}><FaExclamationTriangle aria-hidden="true" />{issue.label}</li>)}</ul></section>}
      {!presentation.flightCondition && <section className="fleet-inspector__px4" aria-label="PX4 arming report">
        <Px4ArmingDetails hwId={item.id} verdict={item.preflight} observation={item.raw || null} refresh={refreshTelemetry} />
      </section>}
      <dl className="fleet-inspector__facts">
        {presentation.flightCondition && <><dt>PX4 state</dt><dd>
          {presentation.flightCondition.retained ? 'Last reported · ' : ''}{presentation.flightCondition.label}
        </dd></>}
        {role && <><dt>Formation</dt><dd>{role}</dd></>}
        {spacing && <><dt>Horizontal spacing</dt><dd title="Distance between the observed position and the expected position from the saved offset">{
          Number.isFinite(spacing.distanceM) ? `${spacing.distanceM.toFixed(1)} m from expected` : `Unavailable · ${spacing.reason}`}</dd></>}
        <dt>Configured IP</dt><dd><code>{normalizeRuntimeIp(item.raw.ip) || 'Unknown'}</code></dd>
        <dt>Telemetry age</dt><dd>{item.runtime.telemetryAgeSec == null ? 'Never seen' : `${item.runtime.telemetryAgeSec}s ago`}</dd>
        <dt>Heartbeat</dt><dd>{heartbeatText(item.availability)}</dd>
        <dt>Arming</dt><dd>{item.armed === null ? 'Unknown' : item.armed ? 'Armed' : 'Disarmed'}</dd>
        <dt>Battery</dt><dd>{item.battery.available ? item.battery.text : 'Battery unavailable'}{item.battery.stale ? ' · last known' : ''}</dd>
        <dt>Altitude</dt><dd>{altitudeText(item.altitude)}{item.altitude.stale ? ' · last known' : ''}
          {item.altitude.value != null && <div>{altitudeReference(item.altitude)}</div>}</dd>
        <dt>Own-home height (REL)</dt><dd title="Relative to this aircraft’s PX4 home, not ground clearance">{item.altitudeSources.relative_home?.reference_status === 'verified'
          ? altitudeSourceText(item.altitudeSources.relative_home, 'REL') : 'Reference unknown'}</dd>
        <dt>Local altitude (LCL)</dt><dd title="Relative to this aircraft’s PX4 local NED origin, not ground clearance">{altitudeSourceText(item.altitudeSources.local_ned, 'LCL')}</dd>
        <dt>Ground clearance</dt><dd>Unavailable · no independent measurement</dd>
        <dt>GPS</dt><dd>{item.gps.label}{item.gps.fixedSeconds != null && ` · observed for ${item.gps.fixedSeconds} s`}{item.gps.stale ? ' · last known' : ''}</dd>
        <dt>Satellites</dt><dd>{item.gps.satellites ?? 'Unknown'}{item.gps.stale ? ' · last known' : ''}</dd>
        <dt>Position</dt><dd>{item.position.latitude == null ? 'Unavailable' : `${item.position.latitude.toFixed(6)}, ${item.position.longitude.toFixed(6)}${item.position.stale ? ' · last known' : ''}`}</dd>
        <dt>Flight mode</dt><dd>{item.flightMode.label}{item.flightMode.stale ? ' · last known' : ''}</dd>
        <dt>Mission</dt><dd>{item.mission.label}{item.mission.stale ? ' · last known' : ''}</dd>
        <dt>Network</dt><dd title={item.network.interface || undefined}><NetworkIcon aria-hidden="true" />{' '}{item.network.label}{item.network.percent !== null ? ` · ${Math.round(item.network.percent)}%` : ''}{item.network.stale ? ' · last known' : ''}</dd>
        {item.network.ssid && <><dt>SSID</dt><dd>{item.network.ssid}{item.network.stale ? ' · last known' : ''}</dd></>}
      </dl>
      {MISSION_ROUTES[mission] && <Link className="fleet-workspace-link" to={MISSION_ROUTES[mission]} onClick={onClose}>{item.mission.label} workspace →</Link>}
      <section className="fleet-inspector__actions" aria-label={`Actions for ${item.label} · H${item.id}`}>
        <button type="button" onClick={() => onAction('TAKE_OFF', item)}>Takeoff</button>
        <button type="button" onClick={() => onAction('HOLD', item)}>Hold</button>
        <button type="button" onClick={() => onAction('LAND', item)}>Land</button>
        <button type="button" onClick={() => onAction('RETURN_RTL', item)}>Return</button>
        <button type="button" disabled={!item.current || item.flightState !== 'Airborne'} onClick={() => onMove(item)}>Move</button>
        {onMore && <button type="button" onClick={() => onMore(item)}>More</button>}
      </section>
      {!!additionalAltitudeSources.length && <details><summary>Additional altitude sources</summary><dl className="fleet-inspector__facts">
        {additionalAltitudeSources.map(([source, sample]) => <React.Fragment key={source}>
          <dt>{source === 'relative_home' && sample.reference_status !== 'verified' ? 'Relative field · reference unknown' : sample.label}</dt>
          <dd>{altitudeSourceText(sample)}</dd>
        </React.Fragment>)}
      </dl></details>}
      <details><summary>Diagnostics</summary><dl className="fleet-inspector__facts">
        <dt>Heartbeat age</dt><dd>{heartbeatText(item.availability)}</dd>
        <dt>Network interface</dt><dd>{item.network.interface || 'Unknown'}{item.network.stale ? ' · last known' : ''}</dd>
        <dt>HDOP / VDOP</dt><dd>{item.gps.hdop ?? '—'} / {item.gps.vdop ?? '—'}</dd>
        <dt>Link evidence</dt><dd>{item.runtime.tooltip}</dd>
        <dt>Battery source</dt><dd>{item.battery.help}</dd>
        <dt>Flight mode code</dt><dd>{item.raw.flight_mode == null ? 'Unknown' : String(item.raw.flight_mode)}</dd>
        <dt>Flight controller status code</dt><dd>{item.systemStatusCode === 0
          ? '0 · Flight controller status unknown' : item.systemStatusCode ?? 'Unavailable'}</dd>
        <dt>MDS observation</dt><dd>{item.readiness.summary || 'Unknown'}</dd>
        <dt>Companion</dt><dd><Link to="/fleet-ops" onClick={onClose}>Fleet operations →</Link></dd>
      </dl></details>
    </div>
  </dialog>;
}
