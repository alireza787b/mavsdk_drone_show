import React, { useId } from 'react';
import { FaChevronRight, FaTrashAlt, FaLink } from 'react-icons/fa';
import { Link } from 'react-router-dom';
import { TbDrone } from 'react-icons/tb';
import LegacyGcsAddress from './LegacyGcsAddress';
import ProjectAdditionalFields, { InputFeedback } from './ProjectAdditionalFields';

const identityFields = [
  ['pos_id', 'Show slot', null, 'numeric'],
  ['callsign', 'Callsign', 64],
];
const presentationFields = [
  ['notes', 'Notes', 1024],
  ['color', 'Color', 7],
];
const networkFields = [
  ['ip', 'Aircraft address', 254],
  ['mavlink_port', 'MAVLink port', null, 'numeric'],
];
const serialFields = [
  ['serial_port', 'Serial port', 256],
  ['baudrate', 'Baud rate', null, 'numeric'],
];
export default function ProjectAircraftRow({
  row,
  fields = new Map(),
  disabled,
  errors,
  reviewed,
  onEdit,
  onReset,
  open,
  onToggle,
  onRemove,
  disableMembership,
}) {
  const id = useId();
  const slot = fields.get('pos_id') ?? row.pos_id;
  const callsign = fields.get('callsign') ?? row.callsign;
  function fieldInput([field, label, length, inputMode]) {
    const inputId = `${id}-${field}`;
    const errorId = `${inputId}-error`;
    const error = errors?.get(field);
    return (
      <div className="project-field" key={field}>
        <label htmlFor={inputId}>{label}</label>
        <input
          id={inputId}
          disabled={disabled}
          maxLength={length ?? undefined}
          inputMode={inputMode}
          aria-invalid={Boolean(error)}
          aria-describedby={error ? errorId : undefined}
          value={fields.get(field) ?? row[field] ?? ''}
          onChange={event => onEdit(field, event.target.value)}
        />
        <InputFeedback
          reviewed={reviewed}
          changed={fields.has(field)}
          saved={row[field]}
          error={error}
          errorId={errorId}
        />
      </div>
    );
  }
  return (
    <article className={'project-aircraft' + (open ? ' is-expanded' : '')}>
      <button
        type="button"
        className="project-aircraft-summary"
        aria-expanded={open}
        aria-controls={id}
        onClick={onToggle}
        aria-label={'Details for aircraft ' + row.hw_id}
        aria-describedby={id + '-summary'}
      >
        <span className="project-aircraft-id">
          <TbDrone aria-hidden="true" />H{row.hw_id}
        </span>
        <strong id={id + '-summary'}>{callsign || '—'}</strong>
        <span className="project-slot">P{slot}</span>
        <span className="project-aircraft-end">
          {errors?.size ? <small>Check fields</small> : fields.size > 0 && <small>Edited</small>}
          <FaChevronRight aria-hidden="true" />
        </span>
      </button>
      <div id={id} hidden={!open} className="project-aircraft-sheet">
        {open && (
          <>
            <fieldset className="project-field-group">
              <legend>Identity</legend>
              <div className="project-fields-grid">
                <label>
                  Hardware ID
                  <input readOnly value={row.hw_id} />
                </label>
                {identityFields.map(fieldInput)}
              </div>
            </fieldset>
            <fieldset className="project-field-group">
              <legend>Connection</legend>
              <div className="project-fields-grid">{networkFields.map(fieldInput)}</div>
              <div className="project-fields-grid">{serialFields.map(fieldInput)}</div>
              <LegacyGcsAddress aircraft={row} />
            </fieldset>
            <ProjectAdditionalFields
              row={row}
              fields={fields}
              disabled={disabled}
              errors={errors}
              reviewed={reviewed}
              onEdit={onEdit}
              onReset={onReset}
              labelId={id}
            />
            <details className="project-aircraft-presentation" open={errors?.has('color') || undefined}>
              <summary>Notes &amp; color</summary>
              <div className="project-fields-grid">{presentationFields.map(fieldInput)}</div>
            </details>
            <div className="project-aircraft-tools">
              {!disabled && !disableMembership && (
                <Link
                  className="project-action"
                  to={'/fleet-enrollment?aircraft=' + encodeURIComponent(row.hw_id)}
                >
                  <FaLink aria-hidden="true" /> Enrollment
                </Link>
              )}
              <button
                type="button"
                className="project-action"
                disabled={disabled || disableMembership}
                onClick={onRemove}
              >
                <FaTrashAlt aria-hidden="true" /> Remove aircraft
              </button>
            </div>
          </>
        )}
      </div>
    </article>
  );
}
