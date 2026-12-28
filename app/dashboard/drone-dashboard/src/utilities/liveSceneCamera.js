import { projectPreviewPoint } from './formationPreviewCamera';
import { swarmDisplacement } from './swarmOperationModel';

export const SCENE_VIEWS = { top: 'Top', front: 'Front', side: 'Side', '3d': '3D' };
export const HOME_ORBIT = { azimuth: 0.53, elevation: -0.62 };

export function localPoint(anchor, point) {
  const offset = swarmDisplacement(anchor, point);
  return { east: offset.x, north: -offset.y, up: point.alt };
}

export function canPlace(point, view) {
  return point && Number.isFinite(point.lat) && Number.isFinite(point.lon)
    && Math.abs(point.lat) <= 90 && Math.abs(point.lon) <= 180
    && (view === 'top' || Number.isFinite(point.alt));
}

// Orthographic basis in East, North, Up. Its transpose maps screen pan back to
// metres so an orbit or projection change keeps the same physical pivot.
export function axes(camera) {
  const project = p => projectPreviewPoint(p, camera.view, camera);
  return {
    east: project({ east: 1, north: 0, up: 0 }),
    north: project({ east: 0, north: 1, up: 0 }),
    up: project({ east: 0, north: 0, up: 1 }),
  };
}

function shift(camera, x, y) {
  const basis = axes(camera);
  const pivot = { ...camera.pivot };
  for (const [axis, v] of Object.entries(basis)) pivot[axis] += v.x * x + v.y * y;
  return { ...camera, pivot };
}

export function projectLocal(camera, p) {
  return projectPreviewPoint({
    east: p.east - camera.pivot.east, north: p.north - camera.pivot.north,
    up: Number.isFinite(p.up) ? p.up - camera.pivot.up : 0,
  }, camera.view, camera);
}

export function centerOn(camera, target) {
  const point = localPoint(camera.anchor, target);
  return { ...camera, pivot: { ...point, up: point.up ?? camera.pivot.up } };
}

export function fitScene(camera, points, size, tracked) {
  const valid = points.filter(p => canPlace(p, camera.view));
  if (!valid.length) return camera;
  const anchor = camera.anchor || valid[0];
  const heights = valid.map(p => p.alt).filter(Number.isFinite);
  const plane = camera.plane ?? (heights.length ? Math.floor(Math.min(...heights)) - 1 : null);
  const frame = centerOn({ ...camera, anchor, plane, pivot: { up: heights[0] ?? 0 } }, tracked || valid[0]);
  const projected = valid.map(p => projectLocal(frame, localPoint(anchor, p)));
  const bounds = axis => {
    const values = projected.map(p => p[axis]);
    const low = Math.min(...values), high = Math.max(...values);
    const center = tracked ? 0 : (low + high) / 2;
    return { center, span: 2 * Math.max(1, center - low, high - center) };
  };
  const x = bounds('x'), y = bounds('y');
  const scale = Math.min(42, Math.max(48, size.width - 170) / x.span, Math.max(48, size.height - 138) / y.span);
  return { ...shift(frame, x.center, y.center), scale };
}

export function adjustScene(camera, dx, dy, zoom, orbit) {
  if (!camera.anchor) return camera;
  const moved = orbit && camera.view === '3d'
    ? { ...camera, azimuth: camera.azimuth + dx / 140, elevation: Math.max(-1.5, Math.min(-0.06, camera.elevation - dy / 140)) }
    : shift(camera, -dx / camera.scale, dy / camera.scale);
  return { ...moved, scale: Math.max(0.000001, Math.min(1500, moved.scale * zoom)) };
}

export function metricStep(scale) {
  const unit = 10 ** Math.floor(Math.log10(80 / scale));
  return unit * [1, 2, 5, 10].find(n => n * unit * scale >= 45);
}
