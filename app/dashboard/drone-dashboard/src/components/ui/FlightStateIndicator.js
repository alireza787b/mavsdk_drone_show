import React, { useEffect, useRef, useState } from 'react';
import Popper from '@mui/material/Popper';
import { FaCompressArrowsAlt, FaBroadcastTower, FaLink, FaHome, FaPause } from 'react-icons/fa';
import '../../styles/FlightStateIndicator.css';

const FORMATION_ICONS = {
  Joining: FaCompressArrowsAlt, Leading: FaBroadcastTower, Following: FaLink, Returning: FaHome, Holding: FaPause,
};
const FLIGHT_PHASES = { Grounded: 'grounded', Airborne: 'airborne', 'Taking off': 'taking-off', Landing: 'landing' };

export function hasFlightIcon(phase) {
  return Object.hasOwn(FLIGHT_PHASES, phase) || Object.hasOwn(FORMATION_ICONS, phase);
}

function Multirotor({ grounded }) {
  return <>
    <g transform={grounded ? 'translate(0 5)' : undefined}>
      <path d="M1 3h6m10 0h6M4 4v3l5 2m11-5v3l-5 2" />
      <path fill="currentColor" stroke="none" d="M7.5 6.5h9v4l-2 2h-5l-2-2Z" />
    </g>
    <path d={grounded ? 'M9 16l-2 4m8-4 2 4M2 21h20' : 'M6 14l-2 4m8-2v5m6-7 2 4'} />
  </>;
}

export function AircraftSymbol({ phase }) {
  const Icon = FORMATION_ICONS[phase];
  if (Icon) return <Icon aria-hidden="true" />;
  const state = FLIGHT_PHASES[phase] || 'unknown';
  return <svg viewBox="0 0 24 24" className={`fleet-aircraft-symbol fleet-state-symbol is-${state}`} data-state={state}
    fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" aria-hidden="true">
    {state === 'unknown' && <><path d="M5 5h14v14H5z" strokeDasharray="3 2" /><path d="M10 9a2 2 0 0 1 4 0c0 2-2 2-2 4M12 16v1" /></>}
    {state === 'grounded' && <Multirotor grounded />}
    {state === 'airborne' && <Multirotor />}
    {state === 'taking-off' && <path d="M12 18V4m-5 5 5-5 5 5M5 21h14" />}
    {state === 'landing' && <path d="M12 3v14m-5-5 5 5 5-5M5 21h14" />}
  </svg>;
}

// The containing aircraft button is the single keyboard and touch target.
export default function FlightStateIndicator({ phase }) {
  const marker = useRef(null);
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  useEffect(() => {
    const row = marker.current.closest('button');
    if (!row) return undefined;
    const show = () => setFocus(row.matches(':focus-visible'));
    const hide = () => setFocus(false);
    const dismiss = event => {
      if (event.key === 'Escape') {
        setHover(false);
        hide();
      }
    };
    row.addEventListener('focus', show);
    row.addEventListener('blur', hide);
    row.addEventListener('keydown', dismiss);
    return () => {
      row.removeEventListener('focus', show);
      row.removeEventListener('blur', hide);
      row.removeEventListener('keydown', dismiss);
    };
  }, []);
  const label = hasFlightIcon(phase) ? phase : 'Flight state unknown';
  return <span ref={marker} className="flight-state" data-phase={phase} role="img" aria-label={label} title=""
    onPointerEnter={event => { if (event.pointerType !== 'touch') setHover(true); }}
    onPointerLeave={() => setHover(false)}>
    <AircraftSymbol phase={phase} />
    {(hover || focus) && <Popper className="flight-state-hint" open container={document.fullscreenElement || undefined}
      anchorEl={marker.current} placement="top" role="tooltip">
      {label}
    </Popper>}
  </span>;
}
