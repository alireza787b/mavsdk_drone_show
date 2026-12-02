import React, { useId } from 'react';
import { inheritedLabel, isNumericSetting, normalizeSettingValue } from '../../utilities/environmentSettings';

export default function SettingField({ entry, label = entry.title, value, onChange, inherit = false, disabled = false, autoFocus = false }) {
  const id = useId();
  if (entry.value_type === 'boolean') {
    const options = [['true', 'Enabled'], ['false', 'Disabled']].filter(
      ([choice]) => normalizeSettingValue(entry, choice) !== null,
    );
    if (inherit) options.unshift([null, inheritedLabel(entry)]);
    const selected = normalizeSettingValue(entry, value);
    return (
      <fieldset role="radiogroup" className="environments-page__choices" disabled={disabled}>
        <legend>{label}</legend>
        {options.map(([choice, title], index) => (
          <label key={title}>
            <input type="radio" name={id} value={choice ?? ''} checked={selected === choice}
              autoFocus={autoFocus && (selected === choice || (selected == null && index === 0))}
              onChange={() => onChange(choice)} />{title}
          </label>
        ))}
      </fieldset>
    );
  }
  if (entry.allowed_values?.length) {
    return (
      <label className="environments-page__field"><span>{label}</span>
        <select value={normalizeSettingValue(entry, value) ?? value ?? ''} disabled={disabled} autoFocus={autoFocus}
          onChange={event => onChange(inherit && event.target.value === '' ? null : event.target.value)}>
          {inherit && <option value="">{inheritedLabel(entry)}</option>}
          {entry.allowed_values.map(choice => <option key={String(choice)} value={String(choice)}>
            {String(choice)}{inherit && choice === entry.default ? ' (default)' : ''}
          </option>)}
        </select>
      </label>
    );
  }
  const numeric = isNumericSetting(entry);
  const inherited = inherit && value == null;
  return (
    <div className="environments-page__field">
      <label htmlFor={id}>{label}</label>
      {inherit && <label className="environments-page__inherit">
        <input type="checkbox" checked={inherited} disabled={disabled} aria-label={`Inherit ${label}`}
          onChange={event => onChange(event.target.checked ? null : String(entry.default ?? ''))} />
        {inheritedLabel(entry)}
      </label>}
      <input id={id} type={numeric ? 'number' : 'text'} step={numeric ? (entry.value_type === 'float' ? 'any' : '1') : undefined}
        value={inherited ? entry.default ?? '' : value ?? ''} disabled={disabled || inherited}
        required={inherit && numeric && !inherited} autoFocus={autoFocus}
        aria-describedby={entry.exclusive_minimum != null ? `${id}-range` : undefined}
        placeholder={entry.default != null ? `Default: ${entry.default}` : 'Set value'}
        onChange={event => onChange(event.target.value)} />
      {entry.exclusive_minimum != null && <small id={`${id}-range`}>Greater than {entry.exclusive_minimum}</small>}
    </div>
  );
}
