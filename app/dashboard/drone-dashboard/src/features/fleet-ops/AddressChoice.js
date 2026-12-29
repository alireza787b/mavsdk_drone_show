import { ActionButton } from '../../components/ui/ActionButton';
import React, { useId, useState } from 'react';
import { canonicalHost } from '../../utilities/networkAddress';
import './AddressChoice.css';

export function resolveAddressChoice({ value, configuredIp, reportedIp, observed = [], occupied = [], ipv4Only = false }) {
  const { choice, custom = '' } = value;
  const observation = observed.find(entry => entry.id === choice);
  const address = (choice === 'custom' ? custom : choice === 'gcs' ? configuredIp
    : choice === 'reported' ? reportedIp : observation?.ip) || '';
  const canonical = canonicalHost(address, ipv4Only);
  const collision = canonical && occupied.find(other => canonicalHost(other.ip) === canonical);
  const error = !choice ? 'Choose an address.' : collision ? address + ' belongs to ' + collision.id + '.'
    : !canonical || /^(unknown|none)$/i.test(address) ? (ipv4Only ? 'Enter a valid IPv4 address.' : 'Enter a valid IP address or DNS hostname.') : '';
  return { address, error, observation };
}

export default function AddressChoice({ configuredIp, reportedIp, observed = [], occupied = [], busy, onConfirm, onChange,
  value, ipv4Only = false, showUnavailable = true, confirmLabel = 'Confirm address', placeholder = 'Control address',
  legend = 'Aircraft address', savedLabel = 'Saved aircraft address', inputMode }) {
  const id = useId();
  const [local, setLocal] = useState({ choice: '', custom: '' });
  const { choice, custom = '' } = value || local;
  const resolve = draft => resolveAddressChoice({ value: draft, configuredIp, reportedIp, observed, occupied, ipv4Only });
  const { address, error } = resolve({ choice, custom });
  const change = next => {
    const result = resolve(next);
    setLocal(next);
    onChange?.(next.choice, result.address, result.error, next.custom);
  };
  return <fieldset className="fleet-address-choice" disabled={busy}><legend>{legend}</legend>
    {[['gcs', savedLabel, configuredIp], ['reported', 'Reported address', reportedIp],
      ...observed.map(entry => [entry.id, entry.label, entry.ip, entry.displayLabel]), ['custom', 'Custom address', null]]
      .filter(([key, , ip]) => showUnavailable || key === 'custom' || ip)
      .map(([key, label, ip, displayLabel]) => <label key={key} title={displayLabel && displayLabel !== label ? label : undefined}><input type="radio" name={id}
        aria-label={key.startsWith('observed:') ? label + ' ' + ip : label}
        disabled={key !== 'custom' && !ip} checked={choice === key} onChange={() => change({ choice: key, custom })} />{displayLabel || label}{ip && <code>{ip}</code>}</label>)}
    {choice === 'custom' && <input aria-label={ipv4Only ? 'Custom IPv4 address' : 'Custom control address'} aria-describedby={error ? id + '-error' : undefined}
      inputMode={inputMode} placeholder={placeholder} value={custom} onChange={event => change({ choice, custom: event.target.value })} />}
    {error && choice && <small id={id + '-error'} className="fleet-address-error">{error}</small>}
    {onConfirm && <ActionButton pendingLabel="Confirming…" type="button" className="operator-button operator-button--primary" disabled={!!error}
      onClick={() => onConfirm(choice, address)}>{confirmLabel}</ActionButton>}
  </fieldset>;
}
