import { ActionButton } from '../ui/ActionButton';
import React, { useId, useState } from 'react';
import isEqual from 'lodash/isEqual';
import { FaCrosshairs, FaMapMarkerAlt, FaSyncAlt } from 'react-icons/fa';
import useProjectShowReference, { savedShowOrigin } from './useProjectShowReference';
import { ConfirmDialog } from '../ui';
import ProjectAdditionalFields, { InputFeedback } from './ProjectAdditionalFields';
import { browserSafeValues, parseExtensionInput, unchangedAircraftInput } from './projectAircraftFields';

const coordinates = [
  { key: 'lat', label: 'Latitude (°)', range: 90 },
  { key: 'lon', label: 'Longitude (°)', range: 180 },
  { key: 'alt', label: 'Altitude (m MSL)' },
];

const sourceNames = {
  manual: 'Manual',
  drone: 'Aircraft',
  drone_global_position_msl: 'Aircraft MSL',
  elevation_api: 'Elevation service',
  sitl_default: 'Simulation default',
};

function applyEdits(origin, fields, preview) {
  const errors = new Map();
  const next = preview ? savedShowOrigin(origin, preview) : { ...origin };
  let geometryChanged = false;
  for (const { key, range } of preview ? [] : coordinates) {
    const input = String(fields.get(key) ?? origin?.[key] ?? '').trim();
    const value = Number(input);
    if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(input) || !browserSafeValues(value)) {
      errors.set(key, 'Enter a finite number.');
    } else if (range && Math.abs(value) > range) {
      errors.set(key, `Enter a value from −${range} to ${range}.`);
    } else {
      next[key] = value;
      if (value !== origin?.[key]) geometryChanged = true;
    }
  }
  for (const [field, draft] of fields) {
    if (!field.startsWith('extensions.')) continue;
    try {
      const key = field.slice('extensions.'.length);
      const value = parseExtensionInput(draft);
      next.extensions = { ...next.extensions };
      if (value === undefined) delete next.extensions[key];
      else next.extensions[key] = value;
    } catch (error) {
      errors.set(field, error instanceof SyntaxError ? 'Enter valid JSON.' : error.message);
    }
  }
  if (geometryChanged) {
    // A manually entered location cannot attest to the old fix or its timestamp.
    next.version = 2;
    next.alt_source = 'manual';
    delete next.timestamp;
    delete next.reference_hw_id;
    delete next.reference_pos_id;
    delete next.reference_position_timestamp_ms;
  }
  return { value: next, errors, geometryChanged };
}

export default function ProjectOrigin({ origin, mode, fleet = [], revision, busy, message, onCancel, onSave, requiresReview, reviewed, onReview }) {
  const [method, setMethod] = useState('manual');
  const [checking, setChecking] = useState(false);
  const show = method === 'show';
  const reference = useProjectShowReference({ active: show && !requiresReview, mode, fleet, revision });
  const [fields, setFields] = useState(() => new Map());
  const formId = useId();
  const { value, errors, geometryChanged } = applyEdits(origin, fields, show && reference.preview);
  function edit(field, input) {
    setFields(previous => {
      const next = new Map(previous);
      if (input === undefined || unchangedAircraftInput(origin || {}, field, input)) next.delete(field);
      else next.set(field, input);
      return next;
    });
  }
  const changed = !isEqual(value, origin) && (show ? Boolean(reference.preview) : fields.size > 0);
  async function save() {
    if (!show) return onSave(value);
    setChecking(true);
    try {
      if (await reference.verify()) await onSave(value);
    } finally {
      setChecking(false);
    }
  }
  const sourceLabel = origin && (sourceNames[origin.alt_source] || origin.alt_source);
  const sourceDetails = origin && (origin.timestamp || origin.reference_hw_id || origin.reference_pos_id ||
    origin.reference_position_timestamp_ms != null);
  const replacesSource = geometryChanged && origin && (origin.alt_source !== 'manual' || origin.timestamp
    || origin.reference_hw_id || origin.reference_pos_id || origin.reference_position_timestamp_ms != null);
  return <ConfirmDialog open appearance="console" title="Project origin" busy={busy || checking} onCancel={onCancel}
    confirmLabel={requiresReview ? 'Review changes' : 'Save origin'}
    confirmDisabled={!requiresReview && (!changed || errors.size > 0)}
    onConfirm={requiresReview ? onReview : save}
    message={<div className="project-fleet project-origin">
      <div className="project-origin__methods" role="group" aria-label="Origin method">
        <button type="button" className="project-action" aria-pressed={!show} disabled={busy || checking}
          onClick={() => setMethod('manual')}><FaMapMarkerAlt aria-hidden="true" /> Coordinates</button>
        <button type="button" className="project-action" aria-pressed={show} disabled={busy || checking}
          onClick={() => setMethod('show')}><FaCrosshairs aria-hidden="true" /> Station show</button>
      </div>
      {show && <>
        <label htmlFor={formId+'-aircraft'}>Reference aircraft</label>
        <div className="project-origin__picker">
          <select id={formId+'-aircraft'} value={reference.hwId} disabled={!reference.rows.length || busy || checking || requiresReview}
            onChange={event => reference.select(event.target.value)}>
            <option value="">Select aircraft</option>
            {reference.rows.map(row => <option value={row.hw_id} key={row.hw_id}>
              {[`H${row.hw_id}`, row.callsign, `P${row.pos_id}`].filter(Boolean).join(' · ')}
            </option>)}
          </select>
          <ActionButton iconOnly phase={reference.loading ? 'checking' : 'idle'} type="button" className="project-action" title="Refresh reference" aria-label="Refresh reference"
            disabled={busy || checking || requiresReview} onClick={reference.refresh}><FaSyncAlt aria-hidden="true" /></ActionButton>
        </div>
        {reference.status && <p role="status">{reference.status}</p>}
      </>}
      {(!show || reference.preview) && <fieldset className="project-field-group"><legend>WGS 84 coordinates</legend>
        <div className="project-fields-grid">{coordinates.map(({key, label}) => {
          const id = formId + key;
          const error = !show && fields.has(key) ? errors.get(key) : null;
          return <div className="project-field" key={key}>
            <label htmlFor={id}>{label}</label>
            <input id={id} inputMode="decimal" readOnly={show}
              value={show ? Number(reference.preview.origin[key].toFixed(key === 'alt' ? 2 : 8))
                : fields.get(key) ?? origin?.[key] ?? ''} disabled={busy || checking}
              aria-invalid={Boolean(error)} aria-describedby={error ? id + '-error' : undefined}
              onChange={event => edit(key, event.target.value)} />
            <InputFeedback reviewed={!show && reviewed} changed={fields.has(key)} saved={origin?.[key]} error={error} errorId={id+'-error'} />
          </div>;
        })}</div>
      </fieldset>}
      {show && reference.preview && <details className="project-origin__source">
        <summary>Station fix · {new Date(reference.preview.reference.position_timestamp_ms).toLocaleTimeString()}</summary>
        <dl className="project-restore-review">
          <dt>Launch offset north</dt><dd>{reference.preview.intended_offset.north_m.toFixed(2)} m</dd>
          <dt>Launch offset east</dt><dd>{reference.preview.intended_offset.east_m.toFixed(2)} m</dd>
        </dl>
      </details>}
      {!show && origin && (sourceDetails ? <details className="project-origin__source">
        <summary>Source · {sourceLabel}</summary>
        <dl className="project-restore-review">
          {origin.reference_hw_id != null && <><dt>Aircraft</dt><dd>H{origin.reference_hw_id}</dd></>}
          {origin.reference_pos_id != null && <><dt>Show slot</dt><dd>P{origin.reference_pos_id}</dd></>}
          {origin.timestamp && <><dt>Recorded</dt><dd>{origin.timestamp}</dd></>}
          {origin.reference_position_timestamp_ms != null && <><dt>Position timestamp (ms)</dt><dd>{origin.reference_position_timestamp_ms}</dd></>}
        </dl>
      </details> : <small>Source · {sourceLabel}</small>)}
      {!show && replacesSource && <p role="status">Saving these coordinates sets a manual origin.</p>}
      <ProjectAdditionalFields domain="origin" row={origin || {}} fields={fields} errors={errors} disabled={busy || checking}
        reviewed={reviewed} labelId={formId} onEdit={edit} onReset={field => edit(field, undefined)} />
      {message && <p role="status">{message}</p>}
    </div>} />;
}
