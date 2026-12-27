import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { AircraftSilhouette } from './SwarmAircraftSymbol';
import { formationViewLabels, moveAssignmentInPlane, projectFormationPoint, resolveFormationPositions } from '../utilities/swarmFormationGeometry';
import '../styles/SwarmFormationCanvas.css';

const WIDTH = 760, HEIGHT = 480;
const EMPTY = {};
const clampScale = (value) => Math.max(0.02, Math.min(500, value));
function fitCamera(points, width = WIDTH, height = HEIGHT) {
  const xs = points.map((p) => p.x), ys = points.map((p) => p.y);
  const minX = Math.min(-3, ...xs), maxX = Math.max(3, ...xs);
  const minY = Math.min(-3, ...ys), maxY = Math.max(3, ...ys);
  return { x: (minX + maxX) / 2, y: (minY + maxY) / 2, scale: clampScale(Math.min(Math.max(80, width - 120) / (maxX - minX), Math.max(80, height - 120) / (maxY - minY))) };
}

export default function SwarmFormationCanvas({ assignments, configData = [], clusterId, selectedId, onSelect, onAssignmentChange, previewHeadings = EMPTY, plane = 'top', onEditBegin, onEditEnd, viewFrame = 'ned', viewHeading = 0, aircraftLabels = EMPTY, compact = false, sharedViewportControls = false, linkedViews = false, viewportCommand = null, onViewportCommand, readOnly = false, overlayPositions = [], showFormation = true, labelPolicy = 'all' }) {
  const svgRef = useRef(null), gesture = useRef(null), cameras = useRef({});
  const [viewport, setViewport] = useState({ width: WIDTH, height: HEIGHT });
  const { width, height } = viewport;
  const patternId = useId().replace(/:/g, '');
  const [camera, setCamera] = useState({ x: 0, y: 0, scale: 30 });
  const [tool, setTool] = useState(readOnly ? 'pan' : 'select');
  const [moving, setMoving] = useState(null);
  const editCallbacks = useRef({ onAssignmentChange, onEditEnd });
  editCallbacks.current = { onAssignmentChange, onEditEnd };
  useEffect(() => () => {
    const active = gesture.current;
    if (active?.kind === 'move') {
      editCallbacks.current.onAssignmentChange?.(active.id, { offset_x: active.original.offset_x, offset_y: active.original.offset_y, offset_z: active.original.offset_z });
      editCallbacks.current.onEditEnd?.({ cancelled: true });
    }
  }, []);
  const scene = useMemo(() => {
    try { return { positions: resolveFormationPositions(assignments, previewHeadings), error: null }; }
    catch (error) { return { positions: {}, error: error.message }; }
  }, [assignments, previewHeadings]);
  const roots = [...new Set(Object.values(scene.positions).map((p) => p.root))];
  const root = clusterId && clusterId !== 'all' ? String(clusterId) : roots[0];
  const entries = assignments.filter((entry) => scene.positions[String(entry.hw_id)]?.root === root);
  const points = entries.map((entry) => ({ ...entry, id: String(entry.hw_id), ...projectFormationPoint(scene.positions[String(entry.hw_id)], plane, viewFrame, viewHeading) }));
  const overlays = overlayPositions.map(point => ({ ...point, ...projectFormationPoint(point, plane, viewFrame, viewHeading) }));
  const fitPoints = [...(showFormation ? points : []), ...overlays];
  const scopeKey = `${root || ''}:${plane}:${viewFrame}`;
  const latestPoints = useRef(fitPoints); latestPoints.current = fitPoints;
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg || typeof ResizeObserver === 'undefined') return undefined;
    let measured = false;
    const observer = new ResizeObserver(([entry]) => {
      const bounds = entry.contentRect;
      if (bounds.width > 0 && bounds.height > 0) {
        setViewport({ width: bounds.width, height: bounds.height });
        if (!measured) setCamera(fitCamera(latestPoints.current, bounds.width, bounds.height));
        measured = true;
      }
    });
    observer.observe(svg);
    return () => observer.disconnect();
  // A deliberate Single/Four-view transition needs a fit at its new size.
  // Normal edits and later resizes retain the operator's camera.
  }, [scene.error, compact]);
  const executeViewportCommand = (action) => {
    if (action === 'fit') setCamera(fitCamera(fitPoints, width, height));
    if (action === 'focus' && selected) setCamera((current) => ({ ...current, x: selected.x, y: selected.y }));
    if (action === 'zoom-in') setCamera((current) => ({ ...current, scale: clampScale(current.scale * 1.25) }));
    if (action === 'zoom-out') setCamera((current) => ({ ...current, scale: clampScale(current.scale * 0.8) }));
  };
  // View commands are events. Use the current geometry without replaying an
  // already-issued Fit/Focus whenever the draft or viewport size changes.
  const viewportExecutorRef = useRef(executeViewportCommand);
  viewportExecutorRef.current = executeViewportCommand;
  useEffect(() => {
    if (!viewportCommand?.sequence) return;
    viewportExecutorRef.current(viewportCommand.action);
  }, [viewportCommand?.sequence, viewportCommand?.action]);
  const viewportRef = useRef(viewport); viewportRef.current = viewport;
  useEffect(() => { setCamera(cameras.current[scopeKey] || fitCamera(latestPoints.current, viewportRef.current.width, viewportRef.current.height)); }, [scopeKey]);
  const activeScope = useRef(scopeKey);
  useEffect(() => {
    if (activeScope.current === scopeKey) cameras.current[scopeKey] = camera;
    activeScope.current = scopeKey;
  }, [camera, scopeKey]);
  const toScreen = (point) => ({ x: width / 2 + (point.x - camera.x) * camera.scale, y: height / 2 - (point.y - camera.y) * camera.scale });
  const pointFromEvent = (event) => {
    const svg = svgRef.current;
    const matrix = svg?.getScreenCTM?.();
    if (!matrix) return null;
    const point = svg.createSVGPoint(); point.x = event.clientX; point.y = event.clientY;
    return point.matrixTransform(matrix.inverse());
  };
  const finish = (cancelled = false) => {
    const active = gesture.current;
    if (!active) return;
    gesture.current = null; setMoving(null);
    if (active.kind === 'move') {
      if (cancelled) onAssignmentChange?.(active.id, { offset_x: active.original.offset_x, offset_y: active.original.offset_y, offset_z: active.original.offset_z });
      onEditEnd?.({ cancelled });
    } else if (cancelled) setCamera(active.camera);
  };
  const begin = (event, entry) => {
    if (event.button !== 0 || gesture.current) return;
    const start = pointFromEvent(event); if (!start) return;
    event.preventDefault(); event.stopPropagation();
    const id = entry && String(entry.hw_id);
    if (id) onSelect?.(id);
    if (!readOnly && tool === 'select' && entry && String(entry.follow) !== '0') {
      gesture.current = { kind: 'move', id, original: { ...entry }, start, camera: { ...camera }, heading: previewHeadings[String(entry.follow)] || 0, plane, viewFrame, viewHeading };
      setMoving(id); onEditBegin?.();
    } else if (!entry || tool === 'pan') gesture.current = { kind: 'pan', start, camera: { ...camera } };
    if (gesture.current) svgRef.current?.setPointerCapture?.(event.pointerId);
  };
  const move = (event) => {
    const active = gesture.current, point = pointFromEvent(event);
    if (!active || !point) return;
    const dx = (point.x - active.start.x) / active.camera.scale;
    const dy = -(point.y - active.start.y) / active.camera.scale;
    if (active.kind === 'pan') setCamera({ ...active.camera, x: active.camera.x - dx, y: active.camera.y - dy });
    else onAssignmentChange?.(active.id, moveAssignmentInPlane(active.original, dx, dy, active.plane, active.heading, active.viewFrame, active.viewHeading));
  };
  const zoom = (factor) => { if (!gesture.current) setCamera((current) => ({ ...current, scale: clampScale(current.scale * factor) })); };
  const nudge = (event, entry) => {
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect?.(String(entry.hw_id)); return; }
    const directions = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
    const direction = directions[event.key];
    if (readOnly || !direction || String(entry.follow) === '0' || gesture.current) return;
    event.preventDefault(); event.stopPropagation();
    const step = event.shiftKey ? 1 : 0.1;
    onSelect?.(String(entry.hw_id)); onEditBegin?.();
    onAssignmentChange?.(String(entry.hw_id), moveAssignmentInPlane(entry, direction[0] * step, direction[1] * step, plane, previewHeadings[String(entry.follow)], viewFrame, viewHeading));
    onEditEnd?.({ cancelled: false });
  };
  const spacing = Math.pow(10, Math.floor(Math.log10(60 / camera.scale)));
  const grid = spacing * camera.scale;
  const origin = toScreen({ x: 0, y: 0 });
  const byId = Object.fromEntries(points.map((point) => [point.id, point]));
  const selected = points.find((point) => point.id === String(selectedId));
  const descendants = new Set();
  points.forEach((point) => {
    let parent = String(point.follow);
    const visited = new Set();
    while (byId[parent] && !visited.has(parent)) {
      if (parent === String(selectedId)) { descendants.add(point.id); break; }
      visited.add(parent); parent = String(byId[parent].follow);
    }
  });
  const labelFor = (entry) => {
    const config = configData.find((item) => String(item.hw_id) === String(entry.hw_id));
    return aircraftLabels[String(entry.hw_id)] || config?.callsign || config?.alias || entry.callsign || `Drone ${entry.hw_id}`;
  };
  const axes = formationViewLabels(viewFrame);
  return <div className={`swarm-formation-canvas ${compact ? 'is-compact' : ''} ${readOnly ? 'is-readonly' : ''}`} onKeyDown={(event) => { if (event.key === 'Escape' && gesture.current) { event.preventDefault(); finish(true); } }}>
    <div className="swarm-formation-canvas__toolbar" role="toolbar" aria-label="Formation canvas tools">
      {!readOnly && <><button type="button" aria-pressed={tool === 'select'} onClick={() => setTool('select')}>Select</button>
      <button type="button" aria-pressed={tool === 'pan'} onClick={() => setTool('pan')}>Pan</button></>}
      {!readOnly && <span className="swarm-formation-canvas__tool-divider" />}
      {!sharedViewportControls && <><button type="button" aria-label="Zoom out" onClick={() => linkedViews ? onViewportCommand?.('zoom-out') : zoom(0.8)}>−</button>
      <button type="button" aria-label="Zoom in" onClick={() => linkedViews ? onViewportCommand?.('zoom-in') : zoom(1.25)}>+</button>
      <button type="button" onClick={() => linkedViews ? onViewportCommand?.('fit') : (!gesture.current && executeViewportCommand('fit'))}>Fit</button>
      <button type="button" disabled={!selected} onClick={() => linkedViews ? onViewportCommand?.('focus') : (!gesture.current && executeViewportCommand('focus'))}>Focus</button></>}
      <span className="swarm-formation-canvas__scale">{spacing.toPrecision(1)} m grid · {plane === 'top' ? `${axes.axis1} ↑ / ${axes.axis2} →` : `Up ↑ / ${plane === 'north-up' ? axes.axis1 : axes.axis2} →`}</span>
    </div>
    {scene.error ? <div role="status" className="swarm-formation-canvas__empty">Fix the follow chain to preview this formation.</div> : <svg ref={svgRef} viewBox={`0 0 ${width} ${height}`} role="group" aria-label={`${readOnly ? 'Capture' : 'Editable swarm'} ${plane === 'top' ? 'top' : plane === 'east-up' ? 'front' : 'side'} view`} tabIndex={0}
      onPointerDown={(event) => begin(event, null)} onPointerMove={move} onPointerUp={() => finish(false)} onPointerCancel={() => finish(true)} onLostPointerCapture={() => finish(true)}>
      <defs><pattern id={patternId} width={grid} height={grid} x={origin.x} y={origin.y} patternUnits="userSpaceOnUse"><path d={`M ${grid} 0 L 0 0 0 ${grid}`} fill="none" stroke="currentColor" strokeOpacity=".3" /></pattern></defs>
      <rect width={width} height={height} fill={`url(#${patternId})`} />
      <line className="swarm-formation-canvas__axis" x1={origin.x} x2={origin.x} y1={0} y2={height} />
      <line className="swarm-formation-canvas__axis" x1={0} x2={width} y1={origin.y} y2={origin.y} />
      {showFormation && points.map((point) => {
        const parent = byId[String(point.follow)]; if (!parent) return null;
        const a = toScreen(parent), b = toScreen(point);
        return <line key={`edge-${point.id}`} className="swarm-formation-canvas__link" x1={a.x} y1={a.y} x2={b.x} y2={b.y} />;
      })}
      {showFormation && points.map((point) => {
        const position = toScreen(point), leader = String(point.follow) === '0';
        return <g key={point.id} role="button" tabIndex={0} aria-label={`${labelFor(point)}, ${leader ? 'leader origin' : 'formation position'}`} aria-pressed={point.id === String(selectedId)}
          className={`swarm-formation-canvas__node ${leader ? 'is-leader' : ''} ${point.id === String(selectedId) ? 'is-selected' : ''} ${descendants.has(point.id) ? 'is-descendant' : ''} ${moving === point.id ? 'is-moving' : ''}`}
          transform={`translate(${position.x} ${position.y})`} onPointerDown={(event) => begin(event, point)} onClick={() => onSelect?.(point.id)} onKeyDown={(event) => nudge(event, point)}>
          <circle className="swarm-formation-canvas__hit" r={23} />
          <AircraftSilhouette />
          {(labelPolicy === 'all' || point.id === String(selectedId)) && <text y={-31} textAnchor="middle">{leader ? '★ ' : ''}{labelFor(point)}</text>}
        </g>;
      })}
      {overlays.map(point => {
        const position = toScreen(point);
        return <g key={`live-${point.id}`} className={`swarm-formation-canvas__live ${point.stale ? 'is-stale' : ''}`}
          transform={`translate(${position.x} ${position.y})`} role="img"
          aria-label={`${aircraftLabels[point.id] || `H${point.id}`}, ${point.stale ? 'delayed' : 'live'} estimated position`}>
          <circle r={17} />
          {!showFormation && <text y={-25} textAnchor="middle">{aircraftLabels[point.id] || `H${point.id}`}</text>}
        </g>;
      })}
    </svg>}
  </div>;
}
