import React from 'react';
import { currentHeading } from '../utilities/swarmSpacing';
import { relativeToWorld } from '../utilities/swarmFormationGeometry';
import { memberLabel, swarmDisplacement } from '../utilities/swarmOperationModel';

const point = p => Number.isFinite(p?.latitude) && Number.isFinite(p?.longitude)
  && Math.abs(p.latitude) <= 90 && Math.abs(p.longitude) <= 180 ? { lat: p.latitude, lon: p.longitude } : null;

// An estimate at the reviewed leader launch, using the applied formation and
// current parent headings. Never change the reviewed plan or command payload.
export function landingEstimates(plan, members, now) {
  const home = point(plan.leader_destination);
  const roster = new Map(members.map(m => [String(m.hw_id), m]));
  const targets = new Set(plan.target_drone_ids);
  const slots = Array.isArray(plan.slots) && new Map(plan.slots.map(slot => [slot.hw_id, slot]));
  const estimates = new Map([[plan.leader_hw_id, { x: 0, y: 0 }]]);
  function resolve(id, path) {
    if (estimates.has(id)) return estimates.get(id);
    const m = roster.get(id);
    if (!m || !targets.has(id) || path.has(id) || !['body', 'ned'].includes(m.frame)
        || ![m.offset_x, m.offset_y].every(Number.isFinite)) return null;
    path.add(id);
    const parent = roster.get(String(m.follow));
    const yaw = m.frame === 'body' ? parent?.available && currentHeading(parent, now) : 0;
    if (!Number.isFinite(yaw)) return null;
    const anchor = resolve(String(m.follow), path);
    if (!anchor) return null;
    const delta = relativeToWorld(m, yaw);
    const target = { x: anchor.x + delta.east, y: anchor.y - delta.north };
    estimates.set(id, target);
    return target;
  }
  return plan.target_drone_ids.map(id => {
    const m = roster.get(id) || { hw_id: id };
    const slot = slots && slots.get(id);
    // Only older stations lack the reviewed slot list. A missing slot stays unknown.
    const position = !slots ? resolve(id, new Set()) : slot && [slot.north_m, slot.east_m].every(Number.isFinite)
      ? { x: slot.east_m, y: -slot.north_m } : null;
    const launch = point(m.launch_position);
    const mark = home && launch && swarmDisplacement(home, launch);
    return { id, name: memberLabel(m, members), position, mark,
      difference: slots ? slot?.launch_delta_m ?? null : mark && position ? Math.hypot(position.x - mark.x, position.y - mark.y) : null };
  });
}

export default function ReturnFootprint({ plan, members, now, onLayout, onTiming }) {
  const rows = landingEstimates(plan, members, now);
  const radius = Math.max(2, ...rows.flatMap(r => [r.mark, r.position]).filter(Boolean)
    .map(p => Math.max(Math.abs(p.x), Math.abs(p.y))));
  const scale = 66 / radius;
  const leader = rows.find(row => row.id === plan.leader_hw_id);
  const marks = rows.some(row => row.mark);
  return <figure className="return-footprint">
    <figcaption>
      {plan.captured_available && onLayout && <label className="return-footprint__layout">Land in
        <select value={plan.layout} onChange={event => onLayout(event.target.value)}>
          <option value="captured">Captured layout</option>
          <option value="current">Current formation</option>
        </select>
      </label>}
      {onTiming && plan.target_drone_ids.length > 1 && <label className="return-footprint__layout">Landing timing
        <select value={plan.landing_timing} onChange={event => onTiming(event.target.value)}>
          <option value="best_effort">Best effort</option>
          <option value="independent">Independent</option>
        </select>
      </label>}
      <strong>{leader?.name} home → Land in place</strong>
      <small>Projected landing · North up{marks && ' · ○ Launch'}</small>
    </figcaption>
    <div>
      <svg viewBox="-88 -88 176 176" role="img" aria-label="Estimated landing positions">
        <path d="M-80 0 H80 M0 -80 V80" stroke="currentColor" opacity=".18" />
        {rows.map(({ mark, position, id, name }, index) => <g key={id}>
          {mark && <circle cx={mark.x * scale} cy={mark.y * scale} r="9" stroke="currentColor" fill="none" />}
          {position && mark && <line x1={mark.x * scale} y1={mark.y * scale}
            x2={position.x * scale} y2={position.y * scale} stroke="currentColor" strokeDasharray="2 3" />}
          {position && <g transform={`translate(${position.x * scale} ${position.y * scale})`}>
            <title>{name}</title><circle r="7" fill="currentColor" />
            <text textAnchor="middle" y="3.3" fontSize="10" fontWeight="bold">{index + 1}</text>
          </g>}
        </g>)}
      </svg>
      <ol>{rows.map(row => <li key={row.id}>{row.name}
        <small>{!row.position ? 'Estimate unavailable' : row.difference != null
          ? row.difference < 0.05 ? 'At launch mark' : `${row.difference.toFixed(1)} m from launch`
          : row === leader ? 'Home' :
            `${(-row.position.y).toFixed(1)} N · ${row.position.x.toFixed(1)} E (m)`}</small></li>)}</ol>
    </div>
    <small>If followers lag, wait up to {plan.recovery_sec ?? 20} s then land in place.</small>
  </figure>;
}
