import React, { useId } from 'react';
import { FaUnlink } from 'react-icons/fa';
import useBriefLossGrace from '../hooks/useBriefLossGrace';
import { memberLabel } from '../utilities/swarmOperationModel';

function FlightRow({ member, status, link, selected, onInspect }) {
  const description = useId();
  const { value } = useBriefLossGrace({ member, status }, member.available === false, member.hw_id);
  const { available, relative_altitude_m: height, battery_remaining: battery } = value.member;
  const leader = String(member.follow) === '0';
  const linkIssue = !leader && ['delayed', 'missing'].includes(link?.state);
  const altitude = available && Number.isFinite(height) ? Number(height.toFixed(1)).toFixed(1) : null;
  return <li>
    <button className="swarm-flight-row" type="button" aria-label={memberLabel(member)}
      aria-describedby={description} aria-pressed={selected} onClick={() => onInspect(member.hw_id)}>
      <span className="swarm-flight-row__identity">
        <strong>{member.callsign || `D${member.hw_id}`}</strong>
        <small>{leader ? 'Leader' : `Follower · D${member.follow}`}</small>
      </span>
      <span id={description} data-tone={value.status.tone}>
        {linkIssue && <FaUnlink aria-label={`Link ${link.state}`} />} {value.status.label}
      </span>
      <span aria-label="Relative altitude">{altitude === null ? '—' : `${altitude} m`}</span>
      <span aria-label="Battery">{available && Number.isFinite(battery) ? `${Math.round(battery)}%` : '—'}</span>
    </button>
  </li>;
}

export default function SwarmFlightRows({ members, statuses, links, inspected, onInspect }) {
  return <ul className="swarm-flight-rows" aria-label="Cluster aircraft">
    {members.map(member => <FlightRow key={member.hw_id} member={member} selected={inspected === member.hw_id}
      status={statuses[member.hw_id]} link={links[member.hw_id]} onInspect={onInspect} />)}
  </ul>;
}
