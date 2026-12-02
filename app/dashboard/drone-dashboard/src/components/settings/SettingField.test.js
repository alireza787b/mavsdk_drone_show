import React, { useState } from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import SettingField from './SettingField';

function EditableField({ entry, inherit = false }) {
  const [value, setValue] = useState(null);
  return <>
    <SettingField entry={entry} value={value} onChange={setValue} inherit={inherit} />
    <output>{JSON.stringify(value)}</output>
  </>;
}

test('boolean controls share a native radio group and support keyboard selection without inheritance on a device', () => {
  render(<EditableField entry={{ title: 'Online parameter descriptions', value_type: 'boolean', default: 'true' }} />);
  const group = within(screen.getByRole('radiogroup', { name: 'Online parameter descriptions' }));
  const enabled = group.getByRole('radio', { name: 'Enabled' });
  const disabled = group.getByRole('radio', { name: 'Disabled' });
  expect(group.getAllByRole('radio')).toHaveLength(2);
  expect(enabled).toHaveAttribute('name', disabled.name);
  userEvent.tab();
  expect(enabled).toHaveFocus();
  userEvent.keyboard(' ');
  expect(enabled).toBeChecked();
  expect(disabled).not.toBeChecked();
  expect(screen.getByRole('status')).toHaveTextContent('"true"');
});

test('free text keeps explicitly empty input distinct from using the inherited value', () => {
  render(<EditableField inherit entry={{ title: 'Sample label', value_type: 'string', default: 'Sample' }} />);
  const inherit = screen.getByRole('checkbox', { name: 'Inherit Sample label' });
  const field = screen.getByRole('textbox', { name: 'Sample label' });
  expect(field).toBeDisabled();
  userEvent.click(inherit);
  userEvent.clear(field);
  expect(field).toBeEnabled();
  expect(inherit).not.toBeChecked();
  expect(screen.getByRole('status')).toHaveTextContent('""');
  userEvent.click(inherit);
  expect(screen.getByRole('status')).toHaveTextContent('null');
  expect(field).toHaveValue('Sample');
});

test('a numeric choice dropdown selects the registry spelling of the current value', () => {
  const entry = { title: 'Sample interval', value_type: 'float', allowed_values: ['1.0', '2.0'] };
  const onChange = jest.fn();
  render(<SettingField entry={entry} value="2" onChange={onChange} />);
  const field = screen.getByRole('combobox', { name: 'Sample interval' });
  expect(field).toHaveValue('2.0');
  userEvent.selectOptions(field, '1.0');
  expect(onChange).toHaveBeenCalledWith('1.0');
});

test('a fractional day limit is readable and retains its exact native input bound', () => {
  const entry = { title: 'Description cache age (days)', value_type: 'float', minimum: 1 / 24 };
  render(<SettingField entry={entry} value="1" onChange={jest.fn()} />);
  const field = screen.getByRole('spinbutton', { name: entry.title });
  expect(field).toHaveAttribute('min', String(1 / 24));
  expect(field).toHaveAccessibleDescription('At least 1/24');
});
