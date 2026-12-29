import { ActionButton } from './ui/ActionButton';
import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaCheckCircle, FaExclamationTriangle, FaQuestionCircle, FaRegClock, FaHourglassHalf, FaSyncAlt } from 'react-icons/fa';
import { resyncFleetConfigurationResponse } from '../services/gcsApiService';
import '../styles/DataSettingsStatus.css';

const ICONS = { current: FaCheckCircle, pending: FaHourglassHalf, review: FaExclamationTriangle, last_seen: FaRegClock };

export function DataSettingsBadge({ status, compact = false }) {
  const Icon = ICONS[status.state] || FaQuestionCircle;
  return <span className="data-settings-status" data-tone={status.tone} data-state={status.state}
    title={`Data & settings: ${status.label}. ${status.detail}`} aria-label={`Data and settings: ${status.label}`}>
    <Icon aria-hidden="true" />{!compact && <span>{status.label}</span>}
  </span>;
}

export default function DataSettingsPanel({ hwId, status, canResync = true, onRefresh, expanded = false, expandRequest }) {
  const panel = useRef(null);
  useEffect(() => {
    if (!expandRequest || !panel.current) return;
    panel.current.open = true;
    panel.current.querySelector('summary')?.focus();
  }, [expandRequest]);
  const [notice, setNotice] = useState(null);
  const [busy, setBusy] = useState(false);
  const request = useRef(null);
  useEffect(() => {
    setNotice(null);
    setBusy(false);
    return () => { request.current?.abort(); request.current = null; };
  }, [hwId]);
  useEffect(() => {
    if (status.state === 'current') setNotice(null);
  }, [status.state]);
  const resync = async () => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setNotice({ message: 'Checking assignment…' });
    try {
      const response = await resyncFleetConfigurationResponse({ hw_ids: [String(hwId)] }, { signal: controller.signal, timeout: 15000 });
      if (request.current !== controller) return;
      const result = response.data?.results?.find(row => String(row.hw_id) === String(hwId));
      setNotice({ error: !result || result.state === 'review', message: typeof result?.detail === 'string'
        ? result.detail : 'Resync unconfirmed. Refresh status before retrying.' });
      onRefresh?.();
    } catch (error) {
      if (request.current !== controller) return;
      const detail = error?.response?.data?.detail;
      setNotice({ error: true, message: typeof detail === 'string' ? detail : 'Resync unconfirmed. Refresh status before retrying.' });
    } finally {
      if (request.current === controller) { request.current = null; setBusy(false); }
    }
  };
  return <details ref={panel} className="data-settings-panel" open={expanded || undefined}>
    <summary>Data & settings <DataSettingsBadge status={status} /></summary>
    <p>{status.detail}</p>
    {status.expected && <dl>
      <div><dt>Station assignment</dt><dd>{status.expected.revision ? `Revision ${status.expected.revision}` : 'Pending'}</dd></div>
      <div><dt>Received</dt><dd>{status.received === true ? 'Confirmed' : 'Unconfirmed'}</dd></div>
      <div><dt>Running</dt><dd>{status.running === true ? 'Confirmed' : 'Unconfirmed'}</dd></div>
    </dl>}
    {Array.isArray(status.verified_consumers) && status.verified_consumers.length > 0 && <p>Verified: {status.verified_consumers.join(', ')}</p>}
    {status.formation?.detail && <p>{status.formation.detail}</p>}
    {status.settings_override_keys?.length > 0 && <p>Local overrides: {status.settings_override_keys.join(', ')}</p>}
    {notice && <p role="status" className={notice.error ? 'data-settings-error' : ''}>{notice.message}</p>}
    {canResync && status.can_resync !== false && <ActionButton className="operator-button operator-button--ghost"
      phase={busy ? 'checking' : notice?.error ? 'error' : 'idle'} retryLabel="Retry resync"
      onClick={resync}><FaSyncAlt aria-hidden="true" /> Resync data</ActionButton>}
    <details><summary>Coverage</summary>
      <p>Assigned fleet, origin, portable aircraft preferences and mission files. Local overrides keep their own values.</p>
      <p><Link to="/settings">Settings</Link> · <Link to="/maintenance">Connectivity</Link> · <Link to="/px4-parameters">PX4 parameters</Link></p>
    </details>
  </details>;
}
