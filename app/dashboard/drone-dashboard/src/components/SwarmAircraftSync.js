import React, { createContext, useContext, useState } from 'react';
import Popover from '@mui/material/Popover';
import { FaTimes } from 'react-icons/fa';
import DataSettingsPanel, { DataSettingsBadge } from './DataSettingsStatus';
import { useObservationResource } from '../contexts/ObservationContext';
import useObservationClock from '../hooks/useObservationClock';
import { classifyDataSettings } from '../utilities/dataSettingsStatus';

const SyncContext = createContext(null);

export function SwarmSyncProvider({ revision, draft, admin, children }) {
  const resource = useObservationResource('heartbeats', '', true);
  const now = useObservationClock();
  const current = !resource.error && resource.receivedAtMs > 0 && now - resource.receivedAtMs <= 10000;
  const reports = new Map((resource.response?.data?.heartbeats || []).map(row => [String(row.hw_id), row]));
  return <SyncContext.Provider value={{ revision, draft, admin, reports, current, refresh: resource.refresh }}>
    {children}
  </SyncContext.Provider>;
}

function stationSettings(context, id, revision, pending = false) {
  const station = revision ?? context.revision;
  const heartbeat = context.reports.get(String(id));
  let status = classifyDataSettings(heartbeat, heartbeat?.online, context.current);
  // Older stations also use activation for missing controller evidence.
  if (status.state === 'pending' && ['formation_readback', 'formation_activation'].includes(status.reason)) {
    status = { ...status, tone: 'muted', state: 'unknown', label: 'Unconfirmed',
      detail: 'Waiting for the aircraft to confirm its active roles and offsets.' };
  }
  // A cached green receipt can refer to the layout before Apply.
  if (status.state === 'current' && (!station || !status.formation_revision)) {
    status = { ...classifyDataSettings(null, false), detail: 'No confirmed station formation revision.' };
  } else if (status.state === 'current' && (pending || status.formation_revision !== station)) {
    status = { state: 'pending', tone: 'warning', label: 'Pending', can_resync: status.can_resync,
      detail: 'Waiting for confirmation of the station roles and offsets.' };
  }
  return status;
}

export function StationSyncCount({ assignments }) {
  const context = useContext(SyncContext);
  if (!context?.revision || !assignments.length) return null;
  const states = assignments.map(row => stationSettings(context, row.hw_id).state);
  const count = states.filter(state => state === 'current').length;
  const progress = `${count}/${states.length}`;
  if (count === states.length) {
    return <span role="status">{context.draft ? 'Station settings synced' : 'Settings synced'} · {progress}</span>;
  }
  if (states.includes('pending')) return <span role="status">Settings · {progress} confirmed · Waiting for aircraft</span>;
  return <span role="status">Station settings · {progress} confirmed</span>;
}

export default function SwarmAircraftSync({ id, name, revision, pending = false }) {
  const context = useContext(SyncContext);
  const [anchor, setAnchor] = useState(null);
  if (!context) return null;
  const status = stationSettings(context, id, revision, pending);
  const timestamp = context.reports.get(String(id))?.last_heartbeat;
  const label = `${name || `H${id}`} station settings · ${status.label}`;
  return <>
    <button className="swarm-sync-trigger" type="button" aria-label={label} title={label}
      aria-haspopup="dialog" aria-expanded={Boolean(anchor)} onClick={event => setAnchor(event.currentTarget)}>
      <DataSettingsBadge compact status={status} />
    </button>
    {anchor && <Popover disableScrollLock className="swarm-sync" open anchorEl={anchor} onClose={() => setAnchor(null)}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }} transformOrigin={{ vertical: 'top', horizontal: 'right' }}>
      <section role="dialog" aria-label={label}>
        <header><strong>{name || `H${id}`} · Station settings</strong>
          <button type="button" aria-label="Close settings" onClick={() => setAnchor(null)}><FaTimes /></button>
        </header>
        <p>Roles and offsets from the applied formation.{context.draft && ' Draft changes are excluded.'}</p>
        {Number.isFinite(timestamp) && timestamp > 0 && <p>Last report · {new Date(timestamp).toLocaleTimeString()}</p>}
        <DataSettingsPanel hwId={id} status={status} expanded
          canResync={context.admin && status.can_resync === true} onRefresh={context.refresh} />
      </section>
    </Popover>}
  </>;
}
