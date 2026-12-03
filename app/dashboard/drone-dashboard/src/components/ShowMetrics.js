import React, { useId, useState } from 'react';
import { MdCompareArrows, MdHeight, MdRoute, MdSpeed, MdStraighten, MdTimer } from 'react-icons/md';
import { AircraftSilhouette } from './SwarmAircraftSymbol';

const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const measured = value => typeof value === 'number' && Number.isFinite(value);
const quantity = (value, unit) => measured(value) ? `${number.format(value)} ${unit}` : '—';

export function formatShowDuration(seconds) {
  if (!measured(seconds) || seconds < 0) return '—';
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
}

// A package describes planned motion. Aircraft selection is supplied only by
// the operation view, which owns the selection and its freshness.
export default function ShowMetrics({ workspace, custom, selectedCount }) {
  const [expanded, setExpanded] = useState(null);
  const detailId = useId();
  const info = workspace?.package || {};
  const metrics = workspace?.metrics?.metrics || {};
  const pair = metrics.safety_metrics?.min_distance_details;
  const time = custom ? custom.elapsed_duration_sec : measured(info.duration_ms) ? info.duration_ms / 1000 : null;
  const height = custom ? custom.max_height_above_start_m : (metrics.basic_metrics?.max_altitude_m ?? info.max_altitude);
  const distance = custom ? custom.max_distance_from_start_m : metrics.basic_metrics?.max_distance_from_launch_m;
  const separation = custom ? null : metrics.safety_metrics?.min_inter_drone_distance_m;
  const speed = custom ? custom.max_speed_m_s : metrics.performance_metrics?.max_velocity_ms;
  const aircraft = <svg viewBox="-20 -20 40 40" aria-hidden="true"><AircraftSilhouette /></svg>;
  const items = [
    custom && selectedCount === undefined
      ? ['Paths', custom.path_count ?? '—', <MdRoute />, 'One local path is shared by the aircraft selected in Operate.']
      : [custom ? 'Selected aircraft' : 'Aircraft', custom ? (selectedCount ?? '—') : info.drone_count ?? '—', aircraft,
        custom ? 'Aircraft currently selected in Operate.' : 'Number of aircraft trajectories in this show.'],
    ['Show time', formatShowDuration(time), <MdTimer />, 'Planned duration in minutes and seconds.'],
    ['Peak height', quantity(height, 'm'), <MdHeight />, custom ? 'Highest point above the first path sample.' : 'Highest point above the show origin.'],
    ['Max distance', quantity(distance, 'm'), <MdStraighten />, 'Greatest straight-line distance from the first position on an aircraft’s path, including height.'],
    ['Min separation', quantity(separation, 'm'), <MdCompareArrows />,
      custom ? 'Spacing depends on the aircraft launch positions. A shared CSV contains one path.'
        : info.drone_count === 1 ? 'A pair of aircraft is needed to calculate separation.'
          : measured(separation) ? `Closest planned distance between two aircraft.${pair ? ` P${pair.drone_1} and P${pair.drone_2} at ${quantity(pair.time_s, 's')}.` : ''}`
            : 'A separation measurement is unavailable for this package.'],
    ['Max speed', quantity(speed, 'm/s'), <MdSpeed />, 'Peak magnitude of the planned three-dimensional velocity.'],
  ];
  const detail = items.find(([label]) => label === expanded);
  return <div className="show-instruments" role="group" aria-label="Planned show metrics"
    onKeyDown={event => { if (event.key === 'Escape') setExpanded(null); }}>
    <div className="show-instruments__strip">
      {items.map(([label, value, icon, explanation]) => <button type="button" key={label} title={explanation}
        aria-expanded={expanded === label} aria-controls={detailId}
        onClick={() => setExpanded(expanded === label ? null : label)}>
        <span className="show-instruments__glyph" aria-hidden="true">{icon}</span>
        <span className="show-instruments__reading"><span>{label}</span><strong>{value}</strong></span>
      </button>)}
    </div>
    <div id={detailId} hidden={!detail} className="show-instruments__detail">{detail?.[3]}</div>
  </div>;
}
