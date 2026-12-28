import React from 'react';
import { FaCheck, FaChevronRight } from 'react-icons/fa';
import { TbFocus2 } from 'react-icons/tb';
import { AircraftSilhouette } from '../SwarmAircraftSymbol';
import { formatDroneLabel } from '../../utilities/missionIdentityUtils';

export function EnrollmentAircraftMark() {
  return <svg viewBox="-20 -20 40 40" aria-hidden="true" focusable="false" className="enrollment-aircraft-mark">
    <AircraftSilhouette />
  </svg>;
}

export function EnrollmentPairing({ candidate, definition, stationRow, status, contact }) {
  const callsign = candidate.callsign || definition?.callsign || stationRow?.callsign;
  const enrolled = candidate.registration_state === 'accepted';
  const enrolledSlot = enrolled && candidate.replacement_target_pos_id;
  const slot = stationRow?.pos_id || enrolledSlot || definition?.pos_id || candidate.reported_pos_id || candidate.detected_pos_id;
  const label = stationRow?.pos_id ? 'Station slot' : enrolledSlot ? 'Recorded slot' : definition?.pos_id ? 'Project slot' : 'Suggested slot';
  return <div className="enrollment-pairing">
    <div className="enrollment-pairing__status">{status}<span>{contact}</span></div>
    <div className="enrollment-pairing__diagram">
      <div className="enrollment-pairing__end">
        <EnrollmentAircraftMark />
        <h2>{callsign || formatDroneLabel(candidate.hw_id || '—')}</h2>
        <small>{callsign ? formatDroneLabel(candidate.hw_id) : candidate.hostname || 'Aircraft'}</small>
      </div>
      <div className={'enrollment-pairing__line' + (enrolled ? ' is-enrolled' : '')} aria-hidden="true">
        {enrolled ? <FaCheck /> : <FaChevronRight />}
      </div>
      <div className="enrollment-pairing__end">
        <TbFocus2 aria-hidden="true" focusable="false" />
        <strong>{slot ? 'P' + slot : '—'}</strong><small>{slot ? label : 'Choose slot'}</small>
      </div>
    </div>
  </div>;
}
