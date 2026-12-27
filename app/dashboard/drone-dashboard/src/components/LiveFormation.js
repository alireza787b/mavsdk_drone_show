import React from 'react';
import { AircraftSilhouette } from './SwarmAircraftSymbol';

function locations(members, elapsed) {
  const valid = members.filter(m => m.available && m.global_position_valid === true
    && Number.isFinite(m.position_lat) && Number.isFinite(m.position_long)
    && Number.isFinite(m.global_position_age_ms) && m.global_position_age_ms >= 0 && m.global_position_age_ms + elapsed < 5000);
  if (!valid.length) return { points: {} };
  const anchor = valid[0];
  const points = valid.map(m => ({
    id: m.hw_id,
    x: ((m.position_long - anchor.position_long + 540) % 360 - 180) * 111195 * Math.cos(anchor.position_lat * Math.PI / 180),
    y: (anchor.position_lat - m.position_lat) * 111195,
  }));
  const bounds = axis => {
    const values = points.map(p => p[axis]);
    return [Math.min(...values), Math.max(...values)];
  };
  const [left, right] = bounds('x');
  const [top, bottom] = bounds('y');
  const scale = Math.min(20, 330 / (right - left), 166 / (bottom - top));
  return { scale, points: Object.fromEntries(points.map(p => [p.id, {
    x: 220 + (p.x - (left + right) / 2) * scale,
    y: 121 + (p.y - (top + bottom) / 2) * scale,
  }])) };
}

export default function LiveFormation({ members, targets, inspected, onInspect, observedAt, sampleAt, statuses }) {
  const { points, scale } = locations(members, Math.max(0, observedAt - sampleAt));
  const count = Object.keys(points).length;
  return <figure className="live-formation" aria-label="Live positions">
    <figcaption>Live · {count}/{members.length} <span>↑ N</span></figcaption>
    <svg viewBox="0 0 440 270" aria-label="North up" role="group">
      {count > 1 && <g transform="translate(24 246)">
        <path stroke="currentColor" fill="none" d="M0 -4 V0 H60 V-4" />
        <text x="30" y="16">{(60 / scale).toFixed(1)} m</text>
      </g>}
      {!count && <text x="220" y="140">Position unavailable</text>}
      {members.map(({ hw_id: id, follow }) => {
        const a = points[id], b = points[follow];
        return a && b && <line key={id} x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
      })}
      {members.map(m => {
        const id = m.hw_id;
        const p = points[id];
        if (!p) return null;
        const known = Number.isFinite(m.yaw) && observedAt >= m.attitude_timestamp_ms
          && observedAt - m.attitude_timestamp_ms < 5000;
        const selected = targets.includes(id);
        return <g key={id} transform={`translate(${p.x} ${p.y})`} role="button" tabIndex="0"
          data-tone={statuses[id]?.tone} aria-pressed={inspected === id} data-target={selected} onClick={() => onInspect(id)}
          aria-label={`Inspect D${id}, ${selected ? 'recipient' : 'excluded'}, ${known ? Math.round(m.yaw) + ' degrees' : 'heading unknown'}`}
          onKeyDown={event => {
            if (['Enter', ' '].includes(event.key)) { event.preventDefault(); onInspect(id); }
          }}>
          <circle className="live-formation__ring" r="26" />
          {known ? <g transform={`rotate(${m.yaw})`}><AircraftSilhouette nose /></g> : <text y="5">?</text>}
          <text className="live-formation__label" y="43">D{id}{String(m.follow) === '0' ? ' · Leader'
            : statuses[id]?.tone !== 'neutral' && ` · ${statuses[id]?.label}`}</text>
        </g>;
      })}
    </svg>
  </figure>;
}
