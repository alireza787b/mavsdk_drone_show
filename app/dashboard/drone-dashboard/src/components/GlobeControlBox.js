import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import { AltitudeToggle, AltitudeValue } from './ui/AltitudeToggle';
import { FaChevronRight, FaLayerGroup, FaList, FaPaperPlane, FaStepBackward } from 'react-icons/fa';
import { DISPLAY_FILTERS } from '../features/fleet-overview/fleetDisplay';
import { ALL_CLUSTERS } from '../features/fleet-overview/fleetFormation';
import FlightStateIndicator from './ui/FlightStateIndicator';
import { AircraftActions, useAircraftMenu } from './AircraftMenu';
import '../styles/GlobeControlBox.css';

export function GlobeDisplayControls({ display, onDisplay, clusters, focused, expanded, onExpand, map }) {
  const { query, filter, grouped, clusterFocus, showSpacing, showTrajectories } = display;
  return <>
    <input type="search" aria-label="Find aircraft" placeholder="Find aircraft" value={query} onChange={event => onDisplay({ query: event.target.value })} />
    <select aria-label="Show aircraft" value={filter} onChange={event => onDisplay({ filter: event.target.value })}>
      {Object.entries(DISPLAY_FILTERS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select>
    {(clusters.length > 0 || clusterFocus !== ALL_CLUSTERS) && <select aria-label="Focus cluster" value={clusterFocus}
      onChange={event => onDisplay({ clusterFocus: event.target.value, showSpacing: false })}>
      <option value={ALL_CLUSTERS}>All clusters</option>
      {clusters.map(group => <option key={group.id} value={group.id}>{group.label}</option>)}
      {!focused && clusterFocus !== ALL_CLUSTERS && <option value={clusterFocus}>H{clusterFocus} unavailable</option>}
    </select>}
    {clusters.length > 1 && !focused && <button type="button" aria-label="Group by cluster" title="Group by cluster"
      aria-pressed={grouped} onClick={() => onDisplay({ grouped: !grouped })}><FaLayerGroup /></button>}
    {!map && focused && <button type="button" aria-pressed={showSpacing} onClick={() => onDisplay({ showSpacing: !showSpacing })}>
      {showSpacing ? 'Hide spacing' : 'Show spacing'}
    </button>}
    {!map && <button type="button" aria-pressed={showTrajectories} onClick={() => onDisplay({ showTrajectories: !showTrajectories })}
      title="Show the recent path of each visible aircraft">
      {showTrajectories ? 'Hide paths' : 'Show paths'}
    </button>}
    <button type="button" aria-expanded={expanded} onClick={onExpand}><FaList aria-hidden="true" /> Aircraft</button>
  </>;
}

export default function GlobeControlBox({ groups, byId, selected, onSelect, heightRequired }) {
  const menu = useAircraftMenu();
  const rosterId = useId();
  const [msl, setMsl] = useState(false);
  const frame = useRef(null);
  const scrollport = useRef(null);
  const [scroll, setScroll] = useState({ overflow: false, end: false });
  const updateScroll = useCallback(() => {
    const list = scrollport.current;
    if (!list || !frame.current) return;
    const overflow = list.scrollWidth > frame.current.clientWidth + 1;
    const end = list.scrollLeft + list.clientWidth >= list.scrollWidth - 1;
    setScroll(previous => previous.overflow === overflow && previous.end === end ? previous : { overflow, end });
  }, []);
  useEffect(updateScroll, [groups, updateScroll]);
  useEffect(() => {
    const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(updateScroll) : null;
    observer?.observe(frame.current);
    observer?.observe(scrollport.current);
    return () => observer?.disconnect();
  }, [updateScroll]);
  const scrollLabel = scroll.end ? 'First aircraft' : 'More aircraft';
  return <section className="globe-roster-frame" aria-label="Aircraft roster" ref={frame}>
    <div className="globe-roster" ref={scrollport} onScroll={updateScroll}>
    <AltitudeToggle msl={msl} onChange={setMsl} />
    {groups.map(group => <React.Fragment key={group.id}>
      {group.label && <strong>{group.label}</strong>}
      {group.aircraft.map(item => {
        const drone = byId.get(item.id);
        if (!drone) return null;
        const sample = item.altitudeSources?.[msl ? 'absolute_msl' : 'relative_home'];
        const reading = sample ? !sample.stale && sample.value : msl ? drone.position[2] : item.raw?.relative_altitude_m;
        const parent = byId.get(String(drone.follow));
        const formationRole = String(drone.follow) === '0' ? 'Leader' : parent ? `Follows ${parent.displayName}` : '';
        const reason = drone.noMapFix ? item.position.reason || 'No current position'
          : heightRequired && !Number.isFinite(drone.position[2]) ? 'MSL unavailable' : null;
        return <div key={item.id}>
          <button type="button" aria-label={`Select ${drone.displayName} on the active view`}
            aria-describedby={`${rosterId}-phase-${item.id}`} aria-pressed={selected === item.id} data-recipient={drone.recipient} {...menu.bind(item.id)}
            onClick={() => onSelect(selected === item.id ? null : item.id)}>
            {drone.recipient && <FaPaperPlane className="globe-roster__recipient" title="Overview recipient" aria-label="Overview recipient" />}
            <span id={`${rosterId}-phase-${item.id}`} hidden>{item.flightState}</span>
            <FlightStateIndicator phase={item.flightState} /> {drone.displayName} <AltitudeValue msl={msl} reading={item.current ? reading : null} />
            {reason ? <small>{reason} · {drone.ageText}</small> : formationRole && <small>{formationRole}</small>}
          </button>
          <AircraftActions id={item.id} />
        </div>;
      })}
    </React.Fragment>)}
    </div>
    {scroll.overflow && <button className="globe-roster-scroll" type="button" aria-label={scrollLabel} title={scrollLabel} onClick={() => {
      const list = scrollport.current;
      if (scroll.end) list.scrollTo({ left: 0 });
      else list.scrollBy({ left: list.clientWidth * .75 });
    }}>{scroll.end ? <FaStepBackward aria-hidden="true" /> : <FaChevronRight aria-hidden="true" />}</button>}
  </section>;
}
