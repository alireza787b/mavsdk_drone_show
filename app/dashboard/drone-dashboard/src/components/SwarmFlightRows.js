import React, { useId, useState } from 'react';
import { AltitudeToggle, AltitudeValue } from './ui/AltitudeToggle';
import FlightStateIndicator, { hasFlightIcon } from './ui/FlightStateIndicator';
import SwarmAircraftSync from './SwarmAircraftSync';
import { AircraftActions, useAircraftMenu } from './AircraftMenu';
import { swarmDiagramRows } from '../utilities/swarmDiagramModel';
import { FaUnlink, FaChevronDown, FaChevronRight } from 'react-icons/fa';
import useBriefLossGrace from '../hooks/useBriefLossGrace';
import { memberLabel } from '../utilities/swarmOperationModel';
import { BatteryGauge } from '../features/fleet-overview/FleetStatusInstruments';
import { getBatteryPresentation } from '../utilities/batteryPresentation';
import { FaExclamationTriangle } from 'react-icons/fa';

function FlightRow({ simulated, msl, label, parentName, expanded, toggle, revision, pending, member, status, link, selected, depth, relay, highlighted, onInspect }) {
  const description = useId();
  const menu = useAircraftMenu();
  const { value, retained } = useBriefLossGrace({ member, status }, member.available === false, member.hw_id);
  const { available, battery_remaining: battery, altitude_report: report } = value.member;
  const power = getBatteryPresentation({ ...value.member, battery_remaining_percent: available ? battery : null });
  const powerCurrent = !retained && available && power.ageMs != null && power.ageMs >= 0 && power.ageMs < 5000;
  const powerText = `${simulated ? 'Simulation resets on landing · ' : ''}Battery ${power.detailText}${powerCurrent ? '' : ' · last reported'} · ${power.help}`;
  const source = report?.sources?.[msl ? 'absolute_msl' : 'relative_home'];
  const height = report?.sources
    ? source?.valid && source.fresh && !source.stale ? source.value_m : null
    : msl ? value.member.position_alt : value.member.relative_altitude_m;
  const leader = String(member.follow) === '0';
  const phase = value.status.label;
  const compact = !retained && hasFlightIcon(phase) && !['danger', 'warning'].includes(value.status.tone);
  const linkIssue = !leader && ['delayed', 'missing'].includes(link?.state);
  return <li data-depth={depth} data-branch={highlighted} data-retained={retained}>
    {relay && <button className="swarm-tree-toggle" type="button" aria-expanded={expanded}
      aria-label={`Followers of ${label}`} onClick={toggle}>
      {expanded ? <FaChevronDown /> : <FaChevronRight />}
    </button>}
    <button {...menu.bind(member.hw_id)} className="swarm-flight-row" type="button" aria-label={label}
      aria-describedby={description} title={leader ? undefined : `Follows ${parentName}`} aria-pressed={selected} onClick={() => onInspect(member.hw_id)}>
      <span className="swarm-flight-row__identity" style={{ '--indent': `${Math.min(depth, 3) * 12}px` }}>
        <strong>{leader && <span className="swarm-flight-row__star" aria-hidden="true">★ </span>}{label}</strong>
        <small>{leader ? 'Leader' : depth === 0 ? <span title={`Follows ${parentName}`}>
          {relay ? 'Relay · ' : ''}↳ {parentName}
        </span> : relay ? 'Relay' : null}</small>
      </span>
      <span id={description} data-tone={retained ? 'neutral' : value.status.tone}>
        {!leader && <span className="swarm-visually-hidden">Follows {parentName}. </span>}
        <span className="swarm-visually-hidden">{powerText} </span>
        {linkIssue && <FaUnlink aria-label={`Link ${link.state}`} />}
        {compact ? <><FlightStateIndicator phase={phase} /><span className="swarm-visually-hidden">{phase}</span></> : retained ? `Last seen · ${phase}` : phase}
      </span>
      <AltitudeValue msl={msl} reading={available && value.member.global_position_valid !== false ? height : null} />
      <span className="swarm-flight-row__battery" title={powerText}><BatteryGauge battery={{ ...power, current: powerCurrent }} />
        {power.tone === 'danger' && <small><FaExclamationTriangle aria-hidden="true" /> Battery {power.label}</small>}</span>
    </button>
    <SwarmAircraftSync name={label} id={member.hw_id} revision={revision} pending={pending} />
    <AircraftActions id={member.hw_id} />
  </li>;
}

function pendingLiveUpdate(node, revision) {
  if (!node?.has_session || node.stale || !node.report) return false;
  // Loss of controller authority can clear the live revision without a
  // settings change. Only a known mismatch overrides the station receipt.
  const applied = node.report.applied_revision;
  return applied != null && applied !== revision;
}

export default function SwarmFlightRows({ simulated, revision, nodes, members, statuses, links, inspected, branch, onInspect }) {
  const [msl, setMsl] = useState(false);
  const [collapsed, setCollapsed] = useState([]);
  const labels = new Map(members.map(m => [String(m.hw_id), memberLabel(m, members)]));
  const hidden = new Set();
  const rows = swarmDiagramRows(members).filter(({ member }) => {
    const parent = String(member.follow);
    if (!collapsed.includes(parent) && !hidden.has(parent)) return true;
    hidden.add(String(member.hw_id));
    return false;
  });
  const parents = new Set(members.map(m => String(m.follow)));
  return <div className="swarm-roster">
    <div className="swarm-roster__head">
      <span>Aircraft</span><span>Status</span><AltitudeToggle msl={msl} onChange={setMsl} /><span title={simulated ? 'Simulated battery reported by PX4. It can reset after landing.' : undefined}>{simulated ? 'Sim batt.' : 'Battery'}</span><span className="swarm-roster__settings">Settings</span>
    </div>
    <ul className="swarm-flight-rows" aria-label="Cluster aircraft">
    {rows.map(({ member, depth }) => <FlightRow simulated={simulated} msl={msl} depth={depth} label={labels.get(String(member.hw_id))}
      parentName={labels.get(String(member.follow)) || `H${member.follow}`}
      expanded={!collapsed.includes(member.hw_id)}
      toggle={() => setCollapsed(previous => previous.includes(member.hw_id)
        ? previous.filter(id => id !== member.hw_id) : [...previous, member.hw_id])}
      revision={revision} pending={pendingLiveUpdate(nodes?.[member.hw_id], revision)}
      relay={parents.has(member.hw_id)} highlighted={branch?.has(member.hw_id)} key={member.hw_id} member={member} selected={inspected === member.hw_id}
      status={statuses[member.hw_id]} link={links[member.hw_id]} onInspect={onInspect} />)}
    </ul>
  </div>;
}
