import React, { useEffect, useState } from 'react';
import { FaCompressArrowsAlt, FaDotCircle } from 'react-icons/fa';
import { freshSwarmPosition, swarmDisplacement } from '../utilities/swarmOperationModel';
import { currentHeading } from '../utilities/swarmSpacing';
import { useBriefLossGraceByKey } from '../hooks/useBriefLossGrace';
import { AircraftSilhouette } from './SwarmAircraftSymbol';
import { useAircraftMenu } from './AircraftMenu';

function fit(positions) {
  const anchor = positions[0];
  if (!anchor) return null;
  const points = positions.map(p => swarmDisplacement(anchor, p));
  const bounds = axis => {
    const values = points.map(p => p[axis]);
    return [Math.min(...values), Math.max(...values)];
  };
  const [left, right] = bounds('x');
  const [top, bottom] = bounds('y');
  const scale = Math.min(20, 330 / (right - left), 166 / (bottom - top));
  return { anchor, scale, x: (left + right) / 2, y: (top + bottom) / 2 };
}

function project(camera, point) {
  const delta = swarmDisplacement(camera.anchor, point);
  return { x: 220 + (delta.x - camera.x) * camera.scale, y: 121 + (delta.y - camera.y) * camera.scale };
}

const outside = p => p.x < 32 || p.x > 408 || p.y < 30 || p.y > 223;
const compared = entry => Number.isFinite(entry?.distanceM);

export default function LiveFormation({ members, targets, inspected, onInspect, observedAt, sampleAt, statuses,
  branch, spacing, onToggleSpacing, scope }) {
  const menu = useAircraftMenu();
  const elapsed = Number.isFinite(observedAt) && Number.isFinite(sampleAt) ? Math.max(0, observedAt - sampleAt) : NaN;
  const entries = members.map(m => {
    const point = freshSwarmPosition(m, elapsed);
    return { key: m.hw_id, value: point && { ...point, stamp: sampleAt - m.global_position_age_ms }, missing: !point };
  });
  const visible = useBriefLossGraceByKey(entries, scope);
  const current = entries.filter(e => !e.missing).map(e => e.value);
  const expected = spacing ? [...spacing.values()].filter(compared) : [];
  const [camera, setCamera] = useState(null);
  const frame = camera || fit(current);
  const points = new Map();
  if (frame) for (const [id, row] of visible) {
    if (row.value) points.set(id, project(frame, row.value));
  }
  const clipped = [...points.values()].some(outside);
  // Follow a group travelling out of view. A disappearing peer never moves the camera.
  useEffect(() => {
    if (current.length && (!camera || (clipped && current.length === members.length))) setCamera(fit(current));
  }, [camera, clipped, current, members.length]);

  function hits(id, p) {
    return [...points.keys()].filter(key => key === id || Math.hypot(points.get(key).x - p.x, points.get(key).y - p.y) < 30);
  }
  const offscreen = frame && expected.some(p => outside(project(frame, p)));
  const selectedGap = spacing?.get(inspected);
  return <figure className="live-formation" aria-label="Live positions">
    <figcaption><span>Live · {current.length}/{members.length}</span><span>↑ N</span>
      {onToggleSpacing && <>
        <button type="button" className="operator-button operator-button--ghost" aria-pressed={Boolean(spacing)}
          title="Compare horizontal positions with the station formation" onClick={onToggleSpacing}>
          <FaDotCircle aria-hidden="true" /> {spacing ? 'Hide spacing' : 'Show spacing'}
        </button>
        <button type="button" className="operator-button operator-button--ghost" aria-label="Fit formation" title="Fit formation"
          disabled={!current.length} onClick={() => setCamera(fit([...current, ...expected]))}>
          <FaCompressArrowsAlt aria-hidden="true" /> Fit
        </button>
      </>}
    </figcaption>
    <svg viewBox="0 0 440 270" aria-label="North up" role="group" className="live-formation__plot">
      {frame && points.size > 1 && <g transform="translate(24 246)">
        <path stroke="currentColor" fill="none" d="M0 -4 V0 H60 V-4" />
        <text x="30" y="16">{(60 / frame.scale).toFixed(1)} m</text>
      </g>}
      {!points.size && <text x="220" y="140">Position unavailable</text>}
      {members.map(({ hw_id: id, follow }) => {
        const a = points.get(id), b = points.get(follow);
        if (!a || !b) return null;
        const fresh = !visible.get(id).retained && !visible.get(follow).retained;
        return <line key={id} data-tracking={fresh && statuses[id]?.tracking} data-branch={branch?.has(id) && branch.has(follow)}
          x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
      })}
      {members.map(m => {
        const id = m.hw_id;
        const p = points.get(id);
        if (!p) return null;
        const group = hits(id, p);
        const row = visible.get(id);
        const yaw = row.retained ? null : currentHeading(m, observedAt);
        const selected = targets.includes(id);
        const stale = row.retained && `Last seen ${Math.max(0, Math.floor((observedAt - row.value.stamp) / 1000))} s ago`;
        const handlers = menu.bind(group);
        const inspect = event => group.length > 1 ? menu.open(group, event, event.type === 'keydown') : onInspect(id);
        return <g key={id} transform={`translate(${p.x} ${p.y})`} role="button" tabIndex="0"
          data-tone={row.retained ? 'last' : statuses[id]?.tone} aria-pressed={inspected === id} data-target={selected}
          data-branch={branch?.has(id)} onClick={inspect} {...handlers}
          aria-label={`Inspect D${id}, ${selected ? 'recipient' : 'excluded'}, ${stale || (yaw != null ? Math.round(yaw) + ' degrees' : 'heading unknown')}`}
          onKeyDown={event => {
            handlers.onKeyDown?.(event);
            if (['Enter', ' '].includes(event.key)) { event.preventDefault(); inspect(event); }
          }}>
          <circle className="live-formation__ring" r="25" />
          {yaw != null ? <g transform={`rotate(${yaw})`}><AircraftSilhouette nose /></g> : <text y="5">?</text>}
          <text className="live-formation__label" y="43">
            {String(m.follow) === '0' && '★ '}D{id}{stale && ` · ${stale}`}
          </text>
        </g>;
      })}
      {frame && spacing && [...spacing].map(([id, entry]) => {
        if (!compared(entry) || !points.has(id)) return null;
        const p = points.get(id), q = project(frame, entry);
        return <g key={id} className="live-formation__slot" aria-hidden="true" data-inspected={inspected === id}>
          <path d={`M${p.x} ${p.y} L${q.x} ${q.y}`} />
          <circle cx={q.x} cy={q.y} r="23" />
        </g>;
      })}
    </svg>
    {spacing && <div className="live-formation__legend">
      <span>○ Expected follower positions · {expected.length}/{spacing.size}</span>
      <span>{offscreen ? 'Outside view · Fit' : selectedGap
        ? selectedGap.reason || `D${inspected} · ${selectedGap.distanceM.toFixed(2)} m off plan`
        : 'Horizontal spacing'}</span>
    </div>}
  </figure>;
}
