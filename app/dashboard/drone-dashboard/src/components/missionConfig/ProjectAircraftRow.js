import React, { useId, useState } from 'react';
import { FaChevronRight, FaTimes } from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';
import {
  CUSTOM_FIELD_TYPES, CUSTOM_FIELD_TYPE_OPTIONS, DEFAULT_MARKER_COLOR, humanizeMissionConfigFieldKey,
  isReservedMissionConfigField, normalizeMissionCustomFieldKey,
} from '../../utilities/missionConfigFields';
import { extensionField, extensionInputFor, removeExtension, savedFieldValue } from './projectAircraftFields';

const coreFields = [
  ['pos_id', 'Show slot', null, 'numeric'],
  ['ip', 'IP address', 254],
  ['mavlink_port', 'MAVLink port', null, 'numeric'],
  ['serial_port', 'Serial port', 256],
  ['baudrate', 'Baud rate', null, 'numeric'],
  ['gcs_ip', 'GCS IP address', 254],
  ['notes', 'Notes', 1024],
  ['color', 'Color', 7],
];
const savedNames = new Set(['callsign', 'gcs_ip', 'notes', 'color', 'extensions', 'constructor', 'prototype',
  'schema_version', 'domain', 'revision', 'digest', 'assets', 'references', 'project_id', 'resource_id', 'actor', 'created_at']);
const defaultFieldValue = {
  [CUSTOM_FIELD_TYPES.TEXT]: '',
  [CUSTOM_FIELD_TYPES.NUMBER]: '',
  [CUSTOM_FIELD_TYPES.BOOLEAN]: false,
  [CUSTOM_FIELD_TYPES.JSON]: '{}',
  [CUSTOM_FIELD_TYPES.COLOR]: DEFAULT_MARKER_COLOR,
};

function savedText(value) {
  if (value === undefined || value === '') return 'Empty';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

function InputFeedback({ reviewed, changed, saved, error, errorId }) {
  return <>
    {reviewed && changed && <small>Saved value: {savedText(saved)}</small>}
    {error && <small className="project-field-error" id={errorId}>{error}</small>}
  </>;
}

function AdditionalFieldInput({ field, label, draft, changed, saved, disabled, reviewed, error, onEdit, onReset }) {
  const fieldId = useId();
  const errorId = `${fieldId}-error`;
  const removed = draft === removeExtension;
  const value = draft ?? extensionInputFor(saved);
  const input = { id: fieldId, disabled, 'aria-invalid': Boolean(error), 'aria-describedby': error ? errorId : undefined };
  const update = valueInput => onEdit(field, { ...value, value: valueInput });
  return <div className="project-field">
    <div className="project-field__heading">
      <label htmlFor={removed ? undefined : fieldId}>{label}</label>
      <button type="button" className="project-action" disabled={disabled}
        aria-label={`${removed ? 'Undo removal of' : 'Remove'} ${label}`}
        title={removed ? 'Undo removal' : 'Remove field'}
        onClick={() => removed ? onReset(field) : onEdit(field, removeExtension)}>{removed ? 'Undo' : <FaTimes aria-hidden="true" />}</button>
    </div>
    {removed ? <small>Will be removed</small> : value.type === CUSTOM_FIELD_TYPES.BOOLEAN
      ? <input {...input} className="project-field__checkbox" type="checkbox" checked={value.value} onChange={event => update(event.target.checked)} />
      : value.type === CUSTOM_FIELD_TYPES.JSON
        ? <textarea {...input} rows={3} spellCheck={false} value={value.value} onChange={event => update(event.target.value)} />
        : <input {...input} inputMode={value.type === CUSTOM_FIELD_TYPES.NUMBER ? 'decimal' : undefined}
          value={value.value} onChange={event => update(event.target.value)} />}
    <InputFeedback reviewed={reviewed} changed={changed} saved={saved} error={error} errorId={errorId} />
  </div>;
}

function AdditionalFields({ row, fields, disabled, errors, reviewed, onEdit, onReset, labelId }) {
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [type, setType] = useState(CUSTOM_FIELD_TYPES.TEXT);
  const [error, setError] = useState('');
  const keys = new Set(Object.keys(row.extensions || {}).map(extensionField));
  for (const field of fields.keys()) {
    if (field.startsWith('extensions.')) keys.add(field);
  }

  function add() {
    const key = normalizeMissionCustomFieldKey(name);
    const field = extensionField(key);
    if (!/^[a-z][a-z0-9_]*$/.test(key)) {
      setError('Enter a field name starting with a letter.');
    } else if (savedNames.has(key) || isReservedMissionConfigField(key)) {
      setError('Choose a field name that is not reserved.');
    } else if (keys.has(field)) {
      setError('An additional field already has that name.');
    } else {
      onEdit(field, { type, value: defaultFieldValue[type] });
      setAdding(false);
      setName('');
      setType(CUSTOM_FIELD_TYPES.TEXT);
      setError('');
    }
  }

  return <div className="project-additional-fields">
    <div className="project-field__heading">
      <h4>Additional fields</h4>
      {!adding && <button type="button" className="project-action" disabled={disabled} onClick={() => setAdding(true)}>Add field</button>}
    </div>
    {keys.size > 0 && <div className="project-fields-grid">
      {[...keys].map(field => <AdditionalFieldInput key={field} field={field}
        label={humanizeMissionConfigFieldKey(field.slice('extensions.'.length))}
        draft={fields.get(field)} changed={fields.has(field)} saved={savedFieldValue(row, field)}
        disabled={disabled} reviewed={reviewed} error={errors?.get(field)} onEdit={onEdit} onReset={onReset} />)}
    </div>}
    {adding && <div className="project-field-adder">
      <label>Field name<input value={name} disabled={disabled} aria-invalid={Boolean(error)}
        aria-describedby={error ? `${labelId}-new-field-error` : undefined}
        onChange={event => { setName(event.target.value); setError(''); }} /></label>
      <div>
        <label htmlFor={`${labelId}-new-field-type`}>Field type</label>
        <select id={`${labelId}-new-field-type`} value={type} disabled={disabled} onChange={event => setType(event.target.value)}>
          {CUSTOM_FIELD_TYPE_OPTIONS.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
      </div>
      <button type="button" className="operator-button operator-button--ghost" disabled={disabled} onClick={add}>Add</button>
      <button type="button" className="project-action" disabled={disabled} onClick={() => { setAdding(false); setError(''); }}>Cancel</button>
      {error && <small className="project-field-error" id={`${labelId}-new-field-error`}>{error}</small>}
    </div>}
  </div>;
}

export default function ProjectAircraftRow({ row, fields = new Map(), disabled, errors, reviewed, onEdit, onReset }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const slot = fields.get('pos_id') || row.pos_id;
  const callsign = fields.get('callsign') ?? row.callsign ?? '';
  return <div className="project-fleet__aircraft">
    <div className="project-fleet__row">
      <span className="project-aircraft-id"><TbDrone aria-hidden="true" /> H{row.hw_id}</span>
      <span className="project-slot">P{slot}</span>
      <label><input aria-label={'Callsign for aircraft ' + row.hw_id} maxLength={64} disabled={disabled}
        value={callsign} onChange={event => onEdit('callsign', event.target.value)} />
        <InputFeedback reviewed={reviewed} changed={fields.has('callsign')} saved={row.callsign} />
      </label>
      <button type="button" className="project-action project-aircraft-details"
        aria-label={'Details for aircraft ' + row.hw_id} aria-controls={id} aria-expanded={open}
        onClick={() => setOpen(value => !value)}><FaChevronRight aria-hidden="true" /> Details</button>
    </div>
    <div id={id} className="project-fleet__details" hidden={!open}>{open && <>
      <div className="project-fields-grid">
        <label>Hardware ID<input readOnly value={row.hw_id} /></label>
        {coreFields.map(([field, label, length, inputMode]) => {
          const saved = row[field];
          const error = errors?.get(field);
          const inputId = `${id}-${field}`;
          const errorId = `${inputId}-error`;
          return <div className="project-field" key={field}>
            <label htmlFor={inputId}>{label}</label>
            <input id={inputId} disabled={disabled} maxLength={length ?? undefined} inputMode={inputMode}
              aria-invalid={Boolean(error)} aria-describedby={error ? errorId : undefined}
              value={fields.get(field) ?? saved ?? ''} onChange={event => onEdit(field, event.target.value)} />
            <InputFeedback reviewed={reviewed} changed={fields.has(field)} saved={saved} error={error} errorId={errorId} />
          </div>;
        })}
      </div>
      <AdditionalFields row={row} fields={fields} disabled={disabled} errors={errors} reviewed={reviewed}
        onEdit={onEdit} onReset={onReset} labelId={id} />
    </>}</div>
  </div>;
}
