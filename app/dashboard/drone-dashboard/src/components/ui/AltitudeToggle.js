import React from 'react';
import { FaExchangeAlt } from 'react-icons/fa';
import '../../styles/AltitudeToggle.css';

export function AltitudeToggle({ msl, onChange }) {
  const hint = msl ? 'MSL · Show height relative to each home' : 'REL · Show altitude above mean sea level';
  return <button type="button" className="altitude-toggle" title={hint} aria-label={hint} onClick={() => onChange(!msl)}>
    {msl ? 'MSL' : 'REL'} <FaExchangeAlt aria-hidden="true" />
  </button>;
}

export function AltitudeValue({ msl, reading }) {
  const label = msl ? 'MSL altitude' : 'Relative altitude';
  const text = Number.isFinite(reading) ? `${Number(reading.toFixed(1)).toFixed(1)} m` : '—';
  return <span className="altitude-value" aria-label={label}>{text}</span>;
}
