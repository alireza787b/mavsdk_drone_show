import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { FaCompressArrowsAlt, FaCrosshairs, FaMinus, FaPlus } from 'react-icons/fa';
import { adjustScene, axes, canPlace, centerOn, fitScene, HOME_ORBIT, localPoint, metricStep,
  projectLocal, SCENE_VIEWS } from '../utilities/liveSceneCamera';
import useSceneGestures from '../hooks/useSceneGestures';
import { AircraftSilhouette } from './SwarmAircraftSymbol';
import { useAircraftMenu } from './AircraftMenu';
import '../styles/Globe.css';

function Segment({ a, b, ...props }) {
  return <line x1={a.x} y1={a.y} x2={b.x} y2={b.y} {...props} />;
}

function ReferenceGrid({ camera, size, screen }) {
  const { pivot, plane, view, scale } = camera;
  const step = metricStep(scale);
  const vectors = axes(camera);
  const side = view === 'side', vertical = side || view === 'front';
  const span = Math.ceil(Math.hypot(size.width, size.height) / (step * scale));
  const indices = Array.from({ length: 2 * span + 1 }, (_, index) => index - span);
  const snap = n => Math.round(n / step) * step;
  const x = snap(side ? pivot.north : pivot.east), y = snap(vertical ? pivot.up : pivot.north);
  const at = (i, j) => screen({ east: side ? pivot.east : x + i * step,
    north: side ? x + i * step : vertical ? pivot.north : y + j * step, up: vertical ? y + j * step : plane });
  return <g className="metric-scene__grid" aria-hidden="true">
    {indices.map(i => <g key={i}>
      <Segment a={at(i, -span)} b={at(i, span)} />
      <Segment a={at(-span, i)} b={at(span, i)} />
    </g>)}
    {vertical && <Segment className="metric-scene__plane" a={at(-span, (plane - y) / step)} b={at(span, (plane - y) / step)} />}
    <g className="metric-scene__compass" transform={`translate(48 ${size.height - 44})`}>
      {Object.entries(vectors).map(([axis, v]) => Math.hypot(v.x, v.y) < .15 ? null :
        <g key={axis}><line x2={v.x * 26} y2={-v.y * 26} /><text x={v.x * 37} y={4 - v.y * 37}>
          {{ north: 'N', east: 'E', up: 'Up' }[axis]}</text></g>)}
    </g>
    <g transform={`translate(${size.width - step * scale - 18} ${size.height - 14})`}>
      <path d={`M0 -5 V0 H${step * scale} V-5`} />
      <text x={step * scale / 2} y="-10">{Number(step.toPrecision(3))} m</text>
    </g>
  </g>;
}

function AircraftPoint({ row, point, ids, selected, label, onSelect, camera }) {
  const menu = useAircraftMenu();
  const handlers = menu.bind(ids);
  const activate = event => {
    event.stopPropagation();
    if (ids.length > 1) menu.open(ids, event, event.type === 'keydown');
    else onSelect(row.id);
  };
  const angle = row.yaw * Math.PI / 180;
  const { north, east } = axes(camera);
  const dx = north.x * Math.cos(angle) + east.x * Math.sin(angle);
  const dy = north.y * Math.cos(angle) + east.y * Math.sin(angle);
  const heading = Number.isFinite(row.yaw) && Math.hypot(dx, dy) > .05;
  return <g className="metric-scene__aircraft" role="button" tabIndex="0"
    transform={`translate(${point.x} ${point.y})`} data-globe-aircraft={row.id}
    aria-label={row.accessible || row.name} aria-pressed={selected} aria-keyshortcuts="Shift+F10"
    data-target={row.target} data-branch={row.branch} data-tone={row.delayed ? 'last' : row.tone}
    {...handlers} onClick={activate} onKeyDown={event => {
      handlers.onKeyDown?.(event);
      if (['Enter', ' '].includes(event.key)) { event.preventDefault(); activate(event); }
    }}>
    <title>{row.name} · {row.alt == null ? 'Height unavailable' : row.alt.toFixed(1) + ' m MSL'}{row.delayed && ' · ' + row.delayed}</title>
    <circle className="metric-scene__hit" r="22" />
    <g transform={`rotate(${heading ? Math.atan2(dx, dy) * 180 / Math.PI : 0}) scale(.83)`}><AircraftSilhouette nose={heading} /></g>
    {ids.length > 1 && <g className="metric-scene__count"><circle cx="18" cy="-16" r="10" /><text x="18" y="-12">{ids.length}</text></g>}
    {label && <text x={label.x - point.x} y={label.y - point.y}>{label.text}</text>}
  </g>;
}

/** Targets and spacing are display data. Camera changes never edit either. */
export default function LiveMetricScene({ rows, origin, selected, onSelect, spacing, controls, locate, tracking, onTrack,
  initialView = '3d', onView, formation = false, trajectoryPaths = {}, showTrajectories = false }) {
  const svg = useRef(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [camera, setCamera] = useState({ ...HOME_ORBIT, view: initialView });
  const { view } = camera;
  const placed = rows.filter(row => canPlace(row, view));
  const fresh = placed.filter(row => !row.delayed);
  const target = fresh.find(row => row.id === tracking);
  const inspected = fresh.find(row => row.id === selected);
  const ghosts = fresh.map(row => ({ ...spacing?.get(row.id), id: row.id })).filter(p => canPlace(p, view));
  const fit = () => {
    if (!formation && tracking) onTrack(null);
    setCamera(fitScene(camera, [...fresh, ...ghosts], size, formation ? target : null));
  };
  const adjust = (dx, dy, zoom, orbit) => {
    const panning = (dx || dy) && !(view === '3d' && orbit);
    if (tracking && (!formation || panning)) onTrack(null);
    setCamera(current => adjustScene(current, dx, dy, zoom, orbit));
  };
  const gestures = useSceneGestures(svg, adjust, fit);
  useLayoutEffect(() => {
    const element = svg.current;
    const resize = () => {
      const width = element.clientWidth, height = element.clientHeight;
      if (width && height) setSize({ width, height });
    };
    if (typeof ResizeObserver === 'undefined') { setSize({ width: 600, height: 330 }); return undefined; }
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const handled = useRef(locate);
  useLayoutEffect(() => {
    if (!size.width) return;
    if (!camera.anchor && fresh.length) {
      setCamera(fitScene(camera, fresh, size, target));
      return;
    }
    const requested = locate !== handled.current;
    handled.current = locate;
    const focus = requested ? fresh.find(row => row.id === locate?.id) : target;
    if (focus && camera.anchor) {
      const next = centerOn(camera, focus);
      if (Object.keys(next.pivot).some(k => next.pivot[k] !== camera.pivot[k])) setCamera(next);
    }
  }, [camera, fresh, target, locate, size]);
  useEffect(() => {
    if (tracking && !target && !formation) onTrack(null);
  }, [target, tracking, onTrack, formation]);
  const changeView = next => {
    const change = { ...camera, view: next };
    // Top can be used before any common vertical datum becomes available.
    setCamera(next !== 'top' && change.plane == null ? { ...change, anchor: null } : change);
    onView?.(next);
  };
  const screen = local => {
    const point = projectLocal(camera, local);
    return { x: size.width / 2 + camera.scale * point.x, y: size.height / 2 - camera.scale * point.y, depth: point.depth };
  };
  const project = p => screen(localPoint(camera.anchor, p));
  const points = camera.anchor ? placed.map(row => ({ row, point: project(row) })) : [];
  const trajectoryLines = showTrajectories && camera.anchor ? Object.entries(trajectoryPaths).map(([id, path]) => ({
    id, points: (Array.isArray(path) ? path : []).filter(point => Array.isArray(point)
      && canPlace({ lat: point[0], lon: point[1], alt: point[2] }, view))
      .map(point => project({ lat: point[0], lon: point[1], alt: point[2] })),
    color: rows.find(row => String(row.id) === String(id))?.color,
  })).filter(row => row.points.length > 1) : [];
  const byId = new Map(points.map(({ row, point }) => [row.id, point]));
  const outside = p => p.x < 22 || p.x > size.width - 22 || p.y < 22 || p.y > size.height - 22;
  const clipped = points.some(p => outside(p.point)) || (camera.anchor && ghosts.some(p => outside(project(p))));
  const showOrigin = camera.anchor && canPlace(origin, view);
  const labelBounds = showOrigin ? [{ x: project(origin).x, y: project(origin).y - 50, half: 25 }] : [];
  const markers = points.sort((a, b) => Number(b.row.id === selected) - Number(a.row.id === selected)
    || Number(b.row.follow === '0') - Number(a.row.follow === '0') || a.point.depth - b.point.depth)
    .map(({ row, point }) => {
      const ids = points.filter(item => Math.hypot(item.point.x - point.x, item.point.y - point.y) < 30).map(item => item.row.id);
      const label = (row.follow === '0' ? '★ ' : '') + row.name + (row.delayed ? ' · ' + row.delayed : '');
      const half = label.length * 3.8;
      const x = Math.max(half, Math.min(point.x, size.width - half));
      const y = [37, -30, 55, -48].map(offset => point.y + offset).find(baseline =>
        baseline >= 14 && baseline < size.height - 4
        && !labelBounds.some(p => Math.abs(p.x - x) < half + p.half && Math.abs(p.y - baseline) < 18)
        && !points.some(p => Math.abs(p.point.x - x) < half + 20 && Math.abs(p.point.y - (baseline - 5)) < 28));
      const placement = y && !outside(point) ? { x, y, half, text: label } : null;
      if (placement) labelBounds.push(placement);
      return <AircraftPoint key={row.id} row={row} point={point} ids={ids} label={placement}
        camera={camera} selected={selected === row.id} onSelect={onSelect} />;
    }).reverse();

  return <div className="metric-scene">
    <div className="metric-scene__tools">
      <div role="group" aria-label="Projection">{Object.entries(SCENE_VIEWS).map(([id, name]) =>
        <button key={id} type="button" aria-pressed={view === id} onClick={() => changeView(id)}>{name}</button>)}</div>
      {!formation && <span className="metric-scene__hint">{view === '3d' ? 'Drag to rotate · Shift-drag to pan' : 'Drag to pan'}</span>}
      <div role="group" aria-label="Camera">
        <button type="button" aria-label={formation ? 'Fit formation' : 'Fit all'} title="Fit positioned aircraft (F)" onClick={fit}
          disabled={!fresh.length}><FaCompressArrowsAlt aria-hidden="true" /> Fit</button>
        <button type="button" aria-label="Zoom out" title="Zoom out (−)" onClick={() => adjust(0, 0, .8)}><FaMinus /></button>
        <button type="button" aria-label="Zoom in" title="Zoom in (+)" onClick={() => adjust(0, 0, 1.25)}><FaPlus /></button>
        {formation && <button type="button" disabled={!inspected} aria-label="Locate inspected aircraft" title="Locate inspected aircraft"
          onClick={() => { onTrack(null); setCamera(centerOn(camera, inspected)); }}><FaCrosshairs /></button>}
        {controls}
      </div>
    </div>
    <svg ref={svg} role="group" tabIndex="0" aria-label={view === 'top' ? 'North up' : SCENE_VIEWS[view] + ' view'}
      className="metric-scene__plot" {...gestures} onClick={() => !formation && onSelect(null)}>
      <title>Drag or use arrows to orbit in 3D. Hold Shift to pan. Pinch or use + and − to zoom. F fits positions.</title>
      {camera.anchor && <>
        <ReferenceGrid camera={camera} size={size} screen={screen} />
        {showOrigin && <g className="metric-scene__origin" role="img" aria-label="Station origin"
          transform={`translate(${project(origin).x} ${project(origin).y})`}>
          <path d="M-9 0 L0 -9 L9 0 L0 9 Z M-14 0 H14 M0 -46 V14" /><text y="-50">Origin</text>
        </g>}
        {trajectoryLines.map(row => <polyline key={`trajectory-${row.id}`} className="metric-scene__trajectory"
          points={row.points.map(point => `${point.x},${point.y}`).join(' ')} style={row.color ? { stroke: row.color } : undefined}
          aria-label={`Recent path for aircraft ${row.id}`} />)}
        {points.map(({ row, point }) => {
          const parent = byId.get(row.follow);
          const base = screen({ ...localPoint(camera.anchor, row), up: camera.plane });
          return <g key={row.id} className="metric-scene__guides">
            {view !== 'top' && <><Segment a={base} b={point} /><ellipse cx={base.x} cy={base.y} rx="9" ry="4" /></>}
            {parent && (formation || spacing) && <Segment className="metric-scene__link" a={point} b={parent}
              data-tracking={row.tracking} data-branch={row.branch} />}
          </g>;
        })}
        {ghosts.map(ghost => {
          const p = project(ghost);
          return <g key={ghost.id} className="metric-scene__ghost" role="img" aria-label={`Expected ${rows.find(r => r.id === ghost.id).name}`}>
            <Segment a={p} b={byId.get(ghost.id)} /><circle cx={p.x} cy={p.y} r="25" />
            <g transform={`translate(${p.x} ${p.y})`}><AircraftSilhouette ghost /></g>
          </g>;
        })}
        {markers}
      </>}
      {!placed.length && <text x="50%" y="50%">{view === 'top' ? 'Position unavailable' : 'No current 3D positions'}</text>}
    </svg>
    <div className="metric-scene__status">
      <span>{view === 'top' ? 'North up' : camera.plane != null ? `Plane · ${camera.plane} m MSL` : 'MSL unavailable'}</span>
      {formation && <span>{view === '3d' ? 'Drag to rotate · Shift-drag to pan' : 'Drag to pan'}</span>}
      {formation && tracking && !target && <span>Leader unavailable</span>}
      {clipped && <span>Outside view · Fit</span>}
      {fresh.length < rows.length && <span>{rows.length - fresh.length} excluded from fit</span>}
      {showOrigin && outside(project(origin)) && <button type="button" onClick={() => {
        onTrack?.(null); setCamera(centerOn(camera, origin));
      }}>Locate origin</button>}
    </div>
  </div>;
}
