import React, { useId } from 'react';
import SwarmAircraftSync from './SwarmAircraftSync';
import { AircraftActions, useAircraftMenu } from './AircraftMenu';
import { swarmDiagramRows } from '../utilities/swarmDiagramModel';
import { FaUnlink } from 'react-icons/fa';
import useBriefLossGrace from '../hooks/useBriefLossGrace';
import { memberLabel } from '../utilities/swarmOperationModel';

function FlightRow({ revision, pending, member, status, link, selected, depth, relay, highlighted, onInspect }) {
  const description = useId();
  const menu = useAircraftMenu();
  const { value, retained } = useBriefLossGrace({ member, status }, member.available === false, member.hw_id);
  const { available, relative_altitude_m: height, battery_remaining: battery } = value.member;
  const leader = String(member.follow) === '0';
  const linkIssue = !leader && ['delayed', 'missing'].includes(link?.state);
  const altitude = available && Number.isFinite(height) ? Number(height.toFixed(1)).toFixed(1) : null;
  return <li data-branch={highlighted} data-retained={retained}>
    <button {...menu.bind(member.hw_id)} className="swarm-flight-row" type="button" aria-label={memberLabel(member)}
      aria-describedby={description} aria-pressed={selected} onClick={() => onInspect(member.hw_id)}>
      <span className="swarm-flight-row__identity" style={{ paddingInlineStart: `${Math.min(depth, 3) * 8}px` }}>
        <strong>{leader && <span aria-hidden="true">★ </span>}{member.callsign || `D${member.hw_id}`}</strong>
        <small>{leader ? 'Leader' : `${relay ? 'Relay · ' : ''}Follows D${member.follow}`}</small>
      </span>
      <span id={description} data-tone={retained ? 'neutral' : value.status.tone}>
        {linkIssue && <FaUnlink aria-label={`Link ${link.state}`} />} {retained ? `Last seen · ${value.status.label}` : value.status.label}
      </span>
      <span aria-label="Relative altitude">{altitude === null ? '—' : `${altitude} m`}</span>
      <span aria-label="Battery">{available && Number.isFinite(battery) ? `${Math.round(battery)}%` : '—'}</span>
    </button>
    <SwarmAircraftSync id={member.hw_id} revision={revision} pending={pending} />
    <AircraftActions id={member.hw_id} />
  </li>;
}

export default function SwarmFlightRows({ revision, nodes, members, statuses, links, inspected, branch, onInspect }) {
  const parents = new Set(members.map(m => String(m.follow)));
  return <div className="swarm-roster">
    <div className="swarm-roster__head" aria-hidden="true">
      <span>Aircraft</span><span>Status</span><span>Rel. alt</span><span>Battery</span><span className="swarm-roster__settings">Settings</span>
    </div>
    <ul className="swarm-flight-rows" aria-label="Cluster aircraft">
    {swarmDiagramRows(members).map(({ member, depth }) => <FlightRow depth={depth}
      revision={revision} pending={nodes?.[member.hw_id]?.has_session && !nodes[member.hw_id].stale
        && nodes[member.hw_id].report && nodes[member.hw_id].report.applied_revision !== revision}
      relay={parents.has(member.hw_id)} highlighted={branch?.has(member.hw_id)} key={member.hw_id} member={member} selected={inspected === member.hw_id}
      status={statuses[member.hw_id]} link={links[member.hw_id]} onInspect={onInspect} />)}
    </ul>
  </div>;
}
