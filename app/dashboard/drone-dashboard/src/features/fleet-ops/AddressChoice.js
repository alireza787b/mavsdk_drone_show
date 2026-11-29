import React, { useId, useState } from 'react';
import './AddressChoice.css';

// Keep canonical comparison consistent with src/network_address.py.
function canonicalHost(address, ipv4Only = false) {
  if (typeof address !== 'string' || !address || address !== address.trim()) return null;
  const ipv4 = address.split('.').length === 4 && address.split('.').every(
    part => /^(0|[1-9]\d{0,2})$/.test(part) && Number(part) <= 255);
  if (ipv4) return address;
  if (ipv4Only || /^[0-9.]+$/.test(address)) return null;
  if (address.includes(':')) {
    if (/[^0-9a-f:.]/i.test(address)) return null;
    try {
      return new URL('http://[' + address + ']').hostname.slice(1, -1);
    } catch {
      return null;
    }
  }
  const hostname = address.endsWith('.') ? address.slice(0, -1) : address;
  const label = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i;
  if (hostname.length > 253 || !hostname.split('.').every(part => label.test(part))) return null;
  return hostname.toLowerCase();
}

export function resolveAddressChoice({ value, configuredIp, reportedIp, occupied = [], ipv4Only = false }) {
  const { choice, custom = '' } = value;
  const address = (choice === 'custom' ? custom : choice === 'gcs' ? configuredIp : reportedIp) || '';
  const canonical = canonicalHost(address, ipv4Only);
  const collision = canonical && occupied.find(other => canonicalHost(other.ip) === canonical);
  const error = !choice ? 'Choose an address.' : collision ? address + ' belongs to ' + collision.id + '.'
    : !canonical || /^(unknown|none)$/i.test(address) ? (ipv4Only ? 'Enter a valid IPv4 address.' : 'Enter a valid IP address or DNS hostname.') : '';
  return { address, error };
}

export default function AddressChoice({ configuredIp, reportedIp, occupied = [], busy, onConfirm, onChange,
  value, ipv4Only = false, confirmLabel = 'Confirm address', placeholder = 'Control address' }) {
  const id = useId();
  const [local, setLocal] = useState({ choice: '', custom: '' });
  const { choice, custom = '' } = value || local;
  const resolve = draft => resolveAddressChoice({ value: draft, configuredIp, reportedIp, occupied, ipv4Only });
  const { address, error } = resolve({ choice, custom });
  const change = next => {
    const result = resolve(next);
    setLocal(next);
    onChange?.(next.choice, result.address, result.error, next.custom);
  };
  return <fieldset className="fleet-address-choice" disabled={busy}><legend>Resolve address</legend>
    {[['gcs', 'GCS address', configuredIp], ['reported', 'Reported address', reportedIp], ['custom', 'Custom address', null]]
      .map(([key, label, ip]) => <label key={key}><input type="radio" name={id} aria-label={label}
        disabled={key !== 'custom' && !ip} checked={choice === key} onChange={() => change({ choice: key, custom })} />{label}{ip && <code>{ip}</code>}</label>)}
    {choice === 'custom' && <input aria-label={ipv4Only ? 'Custom IPv4 address' : 'Custom control address'} aria-describedby={error ? id + '-error' : undefined}
      placeholder={placeholder} value={custom} onChange={event => change({ choice, custom: event.target.value })} />}
    {error && choice && <small id={id + '-error'} className="fleet-address-error">{error}</small>}
    {onConfirm && <button type="button" className="operator-button operator-button--primary" disabled={!!error}
      onClick={() => onConfirm(choice, address)}>{confirmLabel}</button>}
  </fieldset>;
}
