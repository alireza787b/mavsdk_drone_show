import React, { useId, useState } from 'react';
import { FaChevronRight, FaTrashAlt, FaLink, FaPen, FaNetworkWired } from 'react-icons/fa';
import { Link } from 'react-router-dom';
import { TbDrone } from 'react-icons/tb';
import { SERIAL_PORT_OPTIONS } from '../../utilities/missionConfigFields';
import { AircraftActions, flightControls, useAircraftMenu } from '../AircraftMenu';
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
];
const customSerialPort = ':custom';

function ProjectSerialPort({ saved, draft, disabled, error, reviewed, onChange }) {
  const id = useId();
  const errorId = `${id}-error`;
  const [editingCustom, setEditingCustom] = useState(false);
  const value = draft ?? saved ?? '';
  const isCustom = editingCustom || !SERIAL_PORT_OPTIONS.some(option => option.value === value);

  function changeOption(event) {
    const selected = event.target.value;
    setEditingCustom(selected === customSerialPort);
    if (selected !== customSerialPort) onChange(selected);
  }

  function changeDevice(event) {
    setEditingCustom(true);
    onChange(event.target.value);
  }

  return (
    <div className="project-field">
      <label htmlFor={id}>Serial port</label>
      <select id={id} disabled={disabled} value={isCustom ? customSerialPort : value} onChange={changeOption}>
        {SERIAL_PORT_OPTIONS.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
        <option value={customSerialPort}>Custom device…</option>
      </select>
      {isCustom && (
        <label className="project-serial-device">
          Custom serial port
          <input
            disabled={disabled}
            maxLength={256}
            aria-invalid={Boolean(error)}
            aria-describedby={error ? errorId : undefined}
            value={value}
            onChange={changeDevice}
          />
        </label>
      )}
      <InputFeedback reviewed={reviewed} changed={draft !== undefined} saved={saved} error={error} errorId={errorId} />
    </div>
  );
}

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
  onOpen,
  onRemove,
  onChangeIdentity,
  rowRef,
  summaryRef,
  disableMembership,
}) {
  const id = useId();
  const menu = useAircraftMenu();
  const locked = disabled || disableMembership;
  const enrollment = '/fleet-enrollment?aircraft=' + encodeURIComponent(row.hw_id);
  const connections = '/fleet-ops?hw_id=' + encodeURIComponent(row.hw_id);
  const items = [
    { label: 'Edit aircraft', icon: FaPen, onSelect: onOpen, disabled },
    { label: 'Change hardware ID', icon: TbDrone, onSelect: onChangeIdentity, disabled: locked },
    { label: 'Manage connections', icon: FaNetworkWired, to: connections, disabled: locked },
    { label: 'Enrollment', icon: FaLink, to: enrollment, disabled: locked },
    flightControls(row.hw_id, locked),
    { label: 'Remove aircraft', icon: FaTrashAlt, onSelect: onRemove, disabled: locked },
  ];
  const slot = fields.get('pos_id') ?? row.pos_id;
  const callsign = fields.get('callsign') ?? row.callsign;
  function fieldInput([field, label, length, inputMode, placeholder]) {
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
          placeholder={placeholder}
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
    <article ref={rowRef} className={'project-aircraft' + (open ? ' is-expanded' : '')}>
      <div className="project-aircraft-bar">
        <button
          type="button"
          ref={summaryRef}
          {...menu.bind(row.hw_id)}
          className="project-aircraft-summary"
          aria-expanded={open}
          aria-controls={id}
          onClick={onToggle}
          aria-label={'Details for aircraft ' + row.hw_id}
          aria-describedby={id + '-summary'}
        >
          <span className="project-aircraft-id">
            <TbDrone aria-hidden="true" />
            <strong id={id + '-summary'} title={callsign}>{callsign || 'H' + row.hw_id}</strong>
          </span>
          <span className="project-hardware">H{row.hw_id}</span>
          <span className="project-slot">P{slot}</span>
          <span className="project-aircraft-end">
            {errors?.size ? <small>Check fields</small> : fields.size > 0 && <small>Edited</small>}
            <FaChevronRight aria-hidden="true" />
          </span>
        </button>
        <AircraftActions id={row.hw_id} items={items} />
      </div>
      <div id={id} hidden={!open} className="project-aircraft-sheet">
        {open && (
          <>
            <fieldset className="project-field-group">
              <legend>Identity</legend>
              <div className="project-fields-grid">
                <div className="project-field">
                  <label htmlFor={id + '-hardware'}>Hardware ID</label>
                  <div className="project-hardware-control">
                    <input id={id + '-hardware'} readOnly value={row.hw_id} />
                    <button type="button" className="project-icon" title="Change hardware ID"
                      aria-label="Change hardware ID" disabled={disabled || disableMembership} onClick={onChangeIdentity}>
                      <FaPen aria-hidden="true" />
                    </button>
                  </div>
                </div>
                {identityFields.map(fieldInput)}
              </div>
            </fieldset>
            <fieldset className="project-field-group">
              <legend>Connection</legend>
              <div className="project-fields-grid">{networkFields.map(fieldInput)}</div>
              <div className="project-fields-grid">
                <ProjectSerialPort
                  saved={row.serial_port}
                  draft={fields.get('serial_port')}
                  disabled={disabled}
                  error={errors?.get('serial_port')}
                  reviewed={reviewed}
                  onChange={value => onEdit('serial_port', value)}
                />
                {fieldInput(['baudrate', 'Baud rate', null, 'numeric'])}
                {fieldInput(['mav_sys_id', 'PX4 system ID', 3, 'numeric', 'Auto'])}
              </div>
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
                <>
                  <Link
                    className="project-action"
                    to={connections}
                  >
                    <FaNetworkWired aria-hidden="true" /> Manage connections
                  </Link>
                  <Link
                    className="project-action"
                    to={enrollment}
                  >
                    <FaLink aria-hidden="true" /> Enrollment
                  </Link>
                </>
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
