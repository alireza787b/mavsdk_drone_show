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

export function AircraftSymbol({ phase }) {
  const Icon = FORMATION_ICONS[phase];
  if (Icon) return <Icon aria-hidden="true" />;
  const state = FLIGHT_PHASES[phase] || 'unknown';
  return <svg viewBox="0 0 24 24" className={`fleet-aircraft-symbol fleet-state-symbol is-${state}`} data-state={state} aria-hidden="true">
    {state === 'unknown' ? <><path d="M5 5h14v14H5z" strokeDasharray="3 2" /><path d="M10 9a2 2 0 0 1 4 0c0 2-2 2-2 4M12 16v1" /></>
      : state === 'grounded' ? <><circle cx="12" cy="10" r="4" /><path d="M5 19h14M8 15v4M16 15v4" /></>
        : state === 'airborne' ? <path d="m12 3 8 15-8-4-8 4z" />
          : state === 'taking-off' ? <><path d="M12 18V4m-5 5 5-5 5 5M5 21h14" /></>
            : <path d="M12 3v14m-5-5 5 5 5-5M5 21h14" />}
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
