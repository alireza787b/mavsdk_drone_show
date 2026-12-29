import { adjustScene, canPlace, fitScene, HOME_ORBIT, localPoint, projectLocal } from './liveSceneCamera';

const anchor = { lat: 0, lon: 12, alt: 100 };
const other = { lat: 4 / 111195, lon: 12 + 6 / 111195, alt: 102 };
const size = { width: 900, height: 600 };

test.each([['top', 6, 4], ['front', 6, 2], ['side', 4, 2]])('%s has equal metre axes', (view, x, y) => {
  const camera = fitScene({ view, ...HOME_ORBIT }, [anchor, other], size, anchor);
  const point = projectLocal(camera, localPoint(anchor, other));
  expect(point.x).toBeCloseTo(x);
  expect(point.y).toBeCloseTo(y);
  expect(canPlace({ ...anchor, alt: null }, view)).toBe(view === 'top');
});

test('3D orbit preserves the pivot, pan is in pixels and a distant refit preserves orbit', () => {
  const camera = fitScene({ view: '3d', ...HOME_ORBIT }, [anchor, other], size, anchor);
  const orbit = adjustScene(camera, 25, -10, 1, true);
  expect(orbit.pivot).toEqual(camera.pivot);
  expect(orbit.azimuth).not.toEqual(camera.azimuth);
  const moved = adjustScene(orbit, 70, 50, 1, false);
  const p = projectLocal(moved, localPoint(anchor, anchor));
  expect(p.x * moved.scale).toBeCloseTo(70);
  expect(p.y * moved.scale).toBeCloseTo(-50);
  const refit = fitScene(moved, [anchor, { ...other, lat: .5 }], size);
  expect(refit.azimuth).toBe(moved.azimuth);
  expect(refit.scale).toBeLessThan(moved.scale);
});
