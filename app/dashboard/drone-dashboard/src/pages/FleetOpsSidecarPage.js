import { ActionButton } from '../components/ui/ActionButton';
import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  FaBroadcastTower,
  FaCheckCircle,
  FaClipboardCheck,
  FaEye,
  FaEyeSlash,
  FaExternalLinkAlt,
  FaFileExport,
  FaFileImport,
  FaListUl,
  FaPen,
  FaPlus,
  FaProjectDiagram,
  FaRedo,
  FaWifi,
} from 'react-icons/fa';
import {
  applyFleetSidecarPolicyResponse,
  applyFleetSidecarReconcileResponse,
  dryRunFleetSidecarPolicyResponse,
  dryRunFleetSidecarReconcileResponse,
  exportFleetSidecarBaselineResponse,
  getFleetSidecarResponse,
  promoteFleetSidecarDraftResponse,
  reviewFleetSidecarBaselineResponse,
  saveFleetSidecarBaselineResponse,
} from '../services/gcsApiService';
import InfoHint from '../components/InfoHint';
import { ConfirmDialog, DocsLink } from '../components/ui';
import { formatCompactDroneIdentity } from '../utilities/missionIdentityUtils';
import { downloadJson } from '../utilities/environmentProfile';
import '../styles/FleetOpsSidecarPage.css';

export const SMART_WIFI_SIDECAR_CONFIG = {
  sidecar: 'smart-wifi-manager',
  title: 'Wi-Fi networks',
  baselineTitle: 'Saved Wi-Fi networks',
  nodeTitle: 'Aircraft Wi-Fi',
  baselineDescription: 'The station shows whether a password is available. Passwords stay private.',
  icon: FaWifi,
  defaultMode: 'fleet-merge',
  docsRoute: '/fleet-ops/wifi',
  modes: ['fleet-merge', 'observe', 'local', 'fleet-strict'],
  itemKind: 'wifi',
  emptyLabel: 'No Wi-Fi networks reported.',
};

export const MAVLINK_SIDECAR_CONFIG = {
  sidecar: 'mavlink-anywhere',
  title: 'MAVLink connections',
  baselineTitle: 'Saved MAVLink connections',
  nodeTitle: 'Aircraft MAVLink',
  baselineDescription: 'The station stores shared destinations. Each aircraft keeps its own input connection.',
  icon: FaBroadcastTower,
  defaultMode: 'local',
  docsRoute: '/fleet-ops/mavlink',
  modes: ['local', 'observe', 'fleet-merge', 'fleet-strict'],
  itemKind: 'mavlink',
  emptyLabel: 'No MAVLink endpoints reported.',
};

const MODE_LABELS = {
  observe: 'View only', local: 'Manage on aircraft', 'fleet-merge': 'Keep aircraft additions', 'fleet-strict': 'Replace with fleet settings',
};
const STATUS_LABELS = {
  in_sync: 'Matches', local_extra: 'Local additions', missing_fleet_baseline: 'No fleet settings',
  outdated: 'Different', unmanaged: 'Managed locally', unreachable: 'Unreachable',
};

const EMPTY_ROWS = [];
const RECONCILE_MODES = new Set(['fleet-merge', 'fleet-strict']);

function shortHash(value) {
  return value ? String(value).slice(0, 12) : 'n/a';
}

function statusClass(value) {
  if (value === 'in_sync' || value === 'online' || value === 'active') return 'ok';
  if (value === 'configured' || value === 'local_extra' || value === 'missing_fleet_baseline' || value === 'offline' || value === 'unknown') return 'warn';
  if (value === 'outdated' || value === 'unreachable' || value === 'failed') return 'bad';
  return '';
}

function formatAge(presence) {
  if (!presence || (presence.age_seconds !== 0 && !presence.age_seconds)) {
    return 'last seen unknown';
  }
  if (presence.age_seconds < 60) {
    return `${presence.age_seconds}s ago`;
  }
  return `${Math.round(presence.age_seconds / 60)}m ago`;
}

function getJobResults(job) {
  return Object.entries(job?.results || {});
}

function jobBlockedResults(job) {
  return getJobResults(job).filter(([, result]) => !result?.ok);
}

function isRowReadyForMutation(row) {
  return row?.presence?.state === 'online'
    && row?.service_state !== 'unreachable'
    && row?.drift_state !== 'unreachable';
}

function modeSummary(mode) {
  if (mode === 'observe') return 'View the last report from the aircraft.';
  if (mode === 'local') return 'Manage settings on the aircraft.';
  if (mode === 'fleet-strict') return 'Replace managed settings on the selected aircraft.';
  return 'Apply fleet settings and keep local additions.';
}

function isReconcileMode(mode) {
  return RECONCILE_MODES.has(mode);
}

function errorMessage(error, fallback) {
  return sidecarErrorText(error?.response?.data?.detail, error?.message || fallback);
}

function sidecarErrorText(detail, fallback) {
  const message = detail?.detail ?? detail?.error ?? detail;
  if (typeof message === 'string') return message;
  if (typeof message?.error === 'string') return message.error;
  return fallback;
}

function installedRefLabel(value) {
  if (!value) return 'n/a';
  if (typeof value === 'string') return value;
  return value.commit || value.ref || value.branch || value.path || 'reported';
}

function formatLastApplyResult(value) {
  if (!value) return 'n/a';
  if (typeof value === 'string') return value;
  if (typeof value === 'object') {
    return value.status || value.result || value.drift_state || value.message || 'reported';
  }
  return String(value);
}

function profileCollection(source, key) {
  if (!source || typeof source !== 'object') return [];
  if (Array.isArray(source[key])) return source[key];
  const summary = source.profile_summary;
  if (summary && typeof summary === 'object' && Array.isArray(summary[key])) {
    return summary[key];
  }
  return [];
}

function droneLabel(row) {
  return formatCompactDroneIdentity(row?.pos_id ?? row?.position_id, row?.hw_id ?? row?.id);
}

function comparableProfileId(item, itemKind, collectionKind) {
  if (!item || typeof item !== 'object') return '';
  if (itemKind === 'wifi') {
    return String(item.id || item.connection_name || item.ssid || '').trim().toLowerCase();
  }
  if (collectionKind === 'sources') {
    return String(item.name || `${item.type || ''}|${item.device || ''}|${item.baud || ''}`).trim().toLowerCase();
  }
  return String(item.name || `${item.type || ''}|${item.address || ''}|${item.port || ''}|${item.device || ''}|${item.baud || ''}`).trim().toLowerCase();
}

function comparableText(value) {
  return String(value ?? '').trim().toLowerCase();
}

function comparableNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const numberValue = Number(value);
  return Number.isFinite(numberValue) ? numberValue : comparableText(value);
}

function comparableBool(value) {
  if (value === null || value === undefined) return null;
  return Boolean(value);
}

function comparableProfileValue(item, itemKind, collectionKind) {
  if (!item || typeof item !== 'object') return stableValue(item);
  if (itemKind === 'wifi') {
    return stableValue({
      id: comparableText(item.id || item.connection_name || item.ssid),
      ssid: comparableText(item.ssid),
      priority: comparableNumber(item.priority),
      secret_status: comparableText(item.secret_status),
      disabled: comparableBool(item.disabled),
    });
  }
  if (collectionKind === 'sources') {
    return stableValue({
      name: comparableText(item.name),
      type: comparableText(item.type),
      device: comparableText(item.device),
      baud: comparableNumber(item.baud),
      role: comparableText(item.role),
      mode: comparableText(item.mode),
      enabled: comparableBool(item.enabled),
    });
  }
  return stableValue({
    name: comparableText(item.name),
    type: comparableText(item.type),
    address: comparableText(item.address),
    port: comparableNumber(item.port),
    device: comparableText(item.device),
    baud: comparableNumber(item.baud),
    category: comparableText(item.category),
    mode: comparableText(item.mode),
    enabled: comparableBool(item.enabled),
  });
}

function stableValue(value) {
  if (Array.isArray(value)) {
    return `[${value.map(stableValue).join(',')}]`;
  }
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${stableValue(value[key])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

function filterExactBaselineMatches(items, baselineItems, itemKind, collectionKind) {
  const baselineById = new Map();
  baselineItems.forEach((item) => {
    const id = comparableProfileId(item, itemKind, collectionKind);
    if (id) baselineById.set(id, comparableProfileValue(item, itemKind, collectionKind));
  });
  if (!baselineById.size) return items;
  return items.filter((item) => {
    const id = comparableProfileId(item, itemKind, collectionKind);
    return !id || baselineById.get(id) !== comparableProfileValue(item, itemKind, collectionKind);
  });
}

function nodeDifferenceProfileSource(source, baseline, itemKind) {
  return {
    profiles: filterExactBaselineMatches(
      profileCollection(source, 'profiles'),
      profileCollection(baseline, 'profiles'),
      itemKind,
      'profiles'
    ),
    endpoints: filterExactBaselineMatches(
      profileCollection(source, 'endpoints'),
      profileCollection(baseline, 'endpoints'),
      itemKind,
      'endpoints'
    ),
    sources: filterExactBaselineMatches(
      profileCollection(source, 'sources'),
      profileCollection(baseline, 'sources'),
      itemKind,
      'sources'
    ),
  };
}

function mavlinkConnectionsUnknown(source) {
  return source?.profile_count === null || source?.profile_summary?.endpoint_count === null
    || source?.profile_summary?.source_count === null;
}

function profileCountLabel(config, source) {
  if (config.itemKind === 'mavlink') {
    if (mavlinkConnectionsUnknown(source)) return 'Unknown';
    const endpoints = profileCollection(source, 'endpoints').length;
    const sources = profileCollection(source, 'sources').length;
    if (sources && endpoints) return `${endpoints} out · ${sources} in`;
    if (sources) return `${sources} in`;
    return String(source?.profile_count ?? endpoints);
  }
  return String(source?.profile_count ?? profileCollection(source, 'profiles').length);
}

function driftSummary(state, itemKind) {
  switch (state) {
    case 'local_extra':
      return itemKind === 'wifi' ? 'The aircraft has additional Wi-Fi settings.' : 'The aircraft has additional connection settings.';
    case 'missing_fleet_baseline': return 'No fleet settings have been saved.';
    case 'outdated': return 'The aircraft settings differ from the saved fleet settings.';
    case 'unmanaged': return 'Settings are managed on the aircraft.';
    case 'unreachable': return 'No recent report from the aircraft.';
    case 'in_sync': return 'The aircraft matches its assigned settings.';
    default: return 'Compare the last aircraft report with the saved fleet settings.';
  }
}

function Modal({ title, children, onClose }) {
  return (
    <ConfirmDialog open appearance="console" title={title} message={children}
      cancelLabel="Close" onCancel={onClose} />
  );
}

function DetailGrid({ items }) {
  return (
    <dl className="fleet-sidecar__details">
      {items.map(([label, value]) => (
        <React.Fragment key={label}>
          <dt>{label}</dt>
          <dd>{value === null || value === undefined || value === '' ? 'n/a' : value}</dd>
        </React.Fragment>
      ))}
    </dl>
  );
}

function mavlinkEndpointAddress(item) {
  if (item.address && item.port) return `${item.address}:${item.port}`;
  if (item.address) return item.address;
  if (item.device && item.baud) return `${item.device} @ ${item.baud}`;
  if (item.device) return item.device;
  if (item.port) return `port ${item.port}`;
  return 'n/a';
}

function ProfileList({
  profiles = [],
  endpoints = [],
  sources = [],
  itemKind = 'wifi',
  emptyLabel = 'No profiles reported.',
  onEditNetwork,
}) {
  if (itemKind === 'mavlink') {
    const groups = [
      ['Inputs on aircraft', sources],
      ['Destinations', endpoints],
    ].filter(([, items]) => items.length);
    if (!groups.length) {
      return <div className="fleet-sidecar__empty">{emptyLabel}</div>;
    }
    return (
      <div className="fleet-sidecar__profile-list">
        {groups.map(([label, items]) => (
          <section className="fleet-sidecar__profile-group" key={label} aria-label={label}>
            <h3>{label}</h3>
            {items.map((item) => (
              <div className="fleet-sidecar__profile-row" key={`${label}-${item.name || mavlinkEndpointAddress(item)}`}>
                <div>
                  <strong>{item.name || (item.role === 'source' ? 'source' : 'endpoint')}</strong>
                  <span>{item.type || 'endpoint'} · {item.category || item.role || 'policy'}</span>
                </div>
                <span className={`fleet-sidecar__badge ${item.enabled === false ? 'warn' : ''}`}>{item.enabled === false ? 'Disabled' : item.mode || 'normal'}</span>
                <span aria-label={`MAVLink address ${mavlinkEndpointAddress(item)}`}>{mavlinkEndpointAddress(item)}</span>
              </div>
            ))}
          </section>
        ))}
      </div>
    );
  }

  if (!profiles.length) {
    return <div className="fleet-sidecar__empty">{emptyLabel}</div>;
  }
  return (
    <div className="fleet-sidecar__profile-list">
      {profiles.map((item) => (
        <div className="fleet-sidecar__profile-row" key={item.id || item.ssid}>
          <div>
            {onEditNetwork ? (
              <button type="button" onClick={() => onEditNetwork(item)}
                aria-label={`Edit ${item.ssid}`}>
                <FaPen aria-hidden="true" /> {item.ssid}
              </button>
            ) : <strong>{item.ssid || item.id || 'profile'}</strong>}
            <span>{item.id || item.connection_name || 'no id'}</span>
          </div>
          <span className="fleet-sidecar__badge">password {item.secret_status || 'missing'}</span>
          <span>{item.disabled ? 'Disabled' : `Priority ${item.priority ?? 0}${item.autoconnect === false ? ' · Manual' : ''}`}</span>
        </div>
      ))}
    </div>
  );
}

function ProfileDetailSection({ title, source, itemKind, emptyLabel, unavailable = false }) {
  const profiles = profileCollection(source, 'profiles');
  const endpoints = profileCollection(source, 'endpoints');
  const sources = profileCollection(source, 'sources');
  return (
    <section className="fleet-sidecar__profile-section">
      <header>
        <h3>{title}</h3>
        {!unavailable && <span>{itemKind === 'mavlink' ? `${endpoints.length} endpoints · ${sources.length} sources` : `${profiles.length} profiles`}</span>}
      </header>
      {unavailable ? <p>Aircraft connections unavailable.</p> : <ProfileList
        profiles={profiles}
        endpoints={endpoints}
        sources={sources}
        itemKind={itemKind}
        emptyLabel={emptyLabel}
      />}
    </section>
  );
}

function SidecarDashboardLink({ row, itemKind, withLabel = false }) {
  const dashboard = row?.dashboard;
  const href = !['local_only', 'disabled'].includes(dashboard?.access_mode) && dashboard?.url;
  if (!href) {
    const label = { local_only: 'Local only', disabled: 'Disabled' }[dashboard?.access_mode] || 'No link';
    return <span className="fleet-sidecar__muted">{label}</span>;
  }
  const label = itemKind === 'mavlink' ? 'MAVLink Anywhere dashboard' : 'Wi-Fi Manager dashboard';
  return (
    <a
      className={`fleet-sidecar__icon-link ${withLabel ? 'fleet-sidecar__icon-link--with-label' : ''}`}
      href={href}
      target="_blank"
      rel="noreferrer"
      title={`Open ${label}`}
      aria-label={`Open ${droneLabel(row)} ${label}`}
    >
      <FaExternalLinkAlt aria-hidden="true" />
      {withLabel && <span>Dashboard</span>}
    </a>
  );
}

export function SidecarStatusTable({ rows, selected, includeUnreachable, itemKind, onToggleSelected, onOpenNode }) {
  return (
    <div className="fleet-sidecar__table-wrap">
      <table className="fleet-sidecar__table">
        <thead>
          <tr>
            <th>Select</th>
            <th>Drone</th>
            <th>Connection</th>
            <th>Fleet settings</th>
            <th>{itemKind === 'mavlink' ? 'Connections' : 'Networks'}</th>
            <th>Dashboard</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const selectable = includeUnreachable || isRowReadyForMutation(row);
            return (
              <tr key={row.hw_id} className={!isRowReadyForMutation(row) ? 'fleet-sidecar__row-muted' : ''}>
                <td data-label="Select">
                  <input
                    type="checkbox"
                    checked={selected.includes(String(row.hw_id))}
                    onChange={() => onToggleSelected(row)}
                    disabled={!selectable}
                    aria-label={`Select ${droneLabel(row)}`}
                    title={!selectable ? 'Unreachable or offline nodes require explicit include.' : undefined}
                  />
                </td>
                <td data-label="Drone">{droneLabel(row)}</td>
                <td data-label="Connection">
                  <span className="fleet-sidecar__status-cell">
                    <span className={`fleet-sidecar__badge ${statusClass(row.presence?.state)}`}>
                      {row.presence?.state || 'unknown'}
                    </span>
                    <small>{formatAge(row.presence)}</small>
                    {row.presence?.state === 'online' && ['failed', 'unreachable', 'inactive', 'stopped'].includes(row.service_state) && (
                      <small className="fleet-sidecar__service-alert">Manager {row.service_state}</small>
                    )}
                  </span>
                </td>
                <td data-label="Fleet settings">
                  <button
                    type="button"
                    className={`fleet-sidecar__badge fleet-sidecar__badge-button ${statusClass(row.drift_state)}`}
                    onClick={() => onOpenNode(row, 'drift')}
                    title={driftSummary(row.drift_state, itemKind)}
                  >
                    {STATUS_LABELS[row.drift_state] || row.drift_state || 'Unknown'}
                  </button>
                </td>
                <td data-label={itemKind === 'mavlink' ? 'Connections' : 'Networks'}>{row.presence?.state === 'online' && row.drift_state !== 'unreachable' ? profileCountLabel({ itemKind }, row) : '—'}</td>
                <td data-label="Dashboard">
                  <SidecarDashboardLink row={row} itemKind={itemKind} />
                </td>
                <td data-label="Details">
                  <button
                    type="button"
                    className="fleet-sidecar__icon-button"
                    onClick={() => onOpenNode(row, 'details')}
                    title="View profile details"
                    aria-label={`View ${droneLabel(row)} profile details`}
                  >
                    <FaListUl aria-hidden="true" />
                  </button>
                </td>
              </tr>
            );
          })}
          {!rows.length && (
            <tr>
              <td colSpan="7" className="fleet-sidecar__empty">No drones reported by Fleet Ops.</td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

function SidecarProfileDialog({ config, table, dialog, closeDialog, exportBaseline, loading, exporting, modalError, editNetwork }) {
  if (dialog?.type === 'baseline') {
    const editableWifi = table?.baseline?.editable && config.itemKind === 'wifi';
    return (
      <Modal title={config.baselineTitle} onClose={closeDialog}>
        {modalError && <p role="alert">{modalError}</p>}
        <ProfileList
          profiles={table?.baseline?.profiles || []}
          endpoints={table?.baseline?.endpoints || []}
          sources={table?.baseline?.sources || []}
          itemKind={config.itemKind}
          emptyLabel={table?.baseline?.present ? config.emptyLabel : 'No fleet settings saved.'}
          onEditNetwork={editableWifi ? editNetwork : undefined}
        />
        <details className="fleet-sidecar__more">
          <summary>Technical details</summary>
          <DetailGrid items={[
            ['Source', table?.baseline?.path],
            ['Reference hash', shortHash(table?.baseline?.hash)],
          ]} />
          <p>{config.baselineDescription}</p>
        </details>
        <div className="fleet-sidecar__confirm">
          {editableWifi && (
            <button type="button" onClick={() => editNetwork(null)} disabled={loading}>
              <FaPlus aria-hidden="true" /> Add network
            </button>
          )}
          {table?.baseline?.present && (
            <ActionButton phase={exporting ? 'checking' : 'idle'} checkingLabel="Preparing export…" onClick={exportBaseline} disabled={loading}>
              <FaFileExport aria-hidden="true" /> Export profile
            </ActionButton>
          )}
        </div>
      </Modal>
    );
  }

  if (dialog?.type === 'node') {
    const nodeDifferenceSource = nodeDifferenceProfileSource(dialog.row, table?.baseline, config.itemKind);
    return (
      <Modal title={`${config.nodeTitle}: ${droneLabel(dialog.row)}`} onClose={closeDialog}>
        <DetailGrid items={'reported_policy_mode' in dialog.row ? [
          ['Station policy', MODE_LABELS[dialog.row.station_policy_mode] || dialog.row.station_policy_mode || 'Inherited'],
          ['Last companion report', MODE_LABELS[dialog.row.reported_policy_mode] || dialog.row.reported_policy_mode || 'Unknown'],
        ] : [['Mode', MODE_LABELS[dialog.row.mode] || dialog.row.mode]]} />
        <div className="fleet-sidecar__modal-actions">
          <SidecarDashboardLink row={dialog.row} itemKind={config.itemKind} withLabel />
        </div>
        <div className="fleet-sidecar__callout">
          {dialog.row.operator_state?.summary || driftSummary(dialog.row.drift_state, config.itemKind)}
        </div>
        <ProfileDetailSection
          title="Aircraft differences"
          source={nodeDifferenceSource}
          itemKind={config.itemKind}
          emptyLabel="No differences reported."
          unavailable={config.itemKind === 'mavlink' && mavlinkConnectionsUnknown(dialog.row)}
        />
        <ProfileDetailSection
          title={config.baselineTitle}
          source={table?.baseline}
          itemKind={config.itemKind}
          emptyLabel={config.emptyLabel}
        />
        <details className="fleet-sidecar__more">
          <summary>Technical details</summary>
          <DetailGrid
            items={[
              ['Pos ID', dialog.row.pos_id],
              ['HW ID', dialog.row.hw_id],
              ['Presence', `${dialog.row.presence?.state || 'unknown'} (${formatAge(dialog.row.presence)})`],
              ['Service', dialog.row.service_state],
              ['Requested version', installedRefLabel(dialog.row.requested_ref)],
              ['Dashboard version', dialog.row.dashboard_version || 'Unconfirmed'],
              ['Profile source', dialog.row.profile_source],
              ['Desired hash', shortHash(dialog.row.desired_hash)],
              ['Local/applied hash', shortHash(dialog.row.local_hash || dialog.row.applied_hash)],
              ['Drift', dialog.row.drift_state],
              [config.itemKind === 'mavlink' ? 'Routes' : 'Profiles', profileCountLabel(config, dialog.row)],
              ['Last apply', formatLastApplyResult(dialog.row.last_apply_result)],
            ]}
          />
        </details>
      </Modal>
    );
  }

  return null;
}

function WifiNetworkEditor({ network, onReview, onCancel, busy, error }) {
  const [ssid, setSsid] = useState(network?.ssid || '');
  const [priority, setPriority] = useState(String(network?.priority ?? 100));
  const [autoconnect, setAutoconnect] = useState(network?.autoconnect ?? true);
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const sameNetwork = network?.ssid === ssid.trim();
  return (
    <ConfirmDialog open appearance="console" title={network ? 'Edit Wi-Fi network' : 'Add Wi-Fi network'}
      cancelLabel="Cancel" onCancel={onCancel} confirmLabel="Review" busy={busy}
      confirmDisabled={!ssid.trim() || !priority.trim() || !Number.isSafeInteger(Number(priority)) || Number(priority) < 0}
      onConfirm={() => onReview({
        network_id: network?.id, ssid, priority: Number(priority), autoconnect,
        ...(password ? { password } : {}),
      })}
      message={<div className="fleet-sidecar__network-editor">
        {error && <p role="alert">{error}</p>}
        <label>Network name (SSID)
          <input type="text" value={ssid} onChange={(event) => setSsid(event.target.value)} />
        </label>
        <div className="fleet-sidecar__password-edit">
          <label>{sameNetwork ? 'New password' : 'Password'}
            <input type={showPassword ? 'text' : 'password'} autoComplete="new-password" value={password}
              placeholder={sameNetwork ? 'Leave blank to keep current' : 'For secured networks'}
              onChange={(event) => setPassword(event.target.value)} />
          </label>
          <button type="button" aria-label={showPassword ? 'Hide entered password' : 'Show entered password'}
            onClick={() => setShowPassword(!showPassword)}>
            {showPassword ? <FaEyeSlash aria-hidden="true" /> : <FaEye aria-hidden="true" />}
          </button>
        </div>
        <label>Priority
          <input type="number" min="0" value={priority} onChange={(event) => setPriority(event.target.value)} />
        </label>
        <label className="fleet-sidecar__inline-check">
          <input type="checkbox" checked={autoconnect} onChange={(event) => setAutoconnect(event.target.checked)} />
          Connect automatically
        </label>
      </div>} />
  );
}

function BaselineChanges({ review, itemKind }) {
  const { current, proposed } = review;
  const collection = itemKind === 'wifi' ? 'profiles' : 'endpoints';
  return [
    ['Added or changed', proposed, current],
    ['Replaced or removed', current, proposed],
  ].map(([label, profile, other]) => {
    const same = new Set((other[collection] || []).map(stableValue));
    const changed = (profile[collection] || []).filter((row) => !same.has(stableValue(row)));
    const otherSettings = new Map(other.settings);
    const settings = (profile.settings || []).filter(([key, value]) => otherSettings.get(key) !== value);
    return (
      <section key={label} aria-label={label}>
        <h3>{label}</h3>
        <ProfileList {...{ [collection]: changed }} itemKind={itemKind}
          emptyLabel={settings.length ? '' : 'None'} />
        {settings.length > 0 && <DetailGrid items={settings} />}
      </section>
    );
  });
}

function PolicyModeDialog({ mode, setMode, modes }) {
  return (
    <div>
      <label htmlFor="fleet-sidecar-mode">Mode</label>
      <select id="fleet-sidecar-mode" value={mode} onChange={(event) => setMode(event.target.value)}>
        {modes.map((item) => <option key={item} value={item}>{MODE_LABELS[item] || item}</option>)}
      </select>
      <InfoHint content={modeSummary(mode)} label="Mode guidance" />
    </div>
  );
}

function DryRunApplyDialog({
  job,
  blockedResults,
  modalError,
  ack,
  setAck,
  advancedAck,
  setAdvancedAck,
  allowPartial,
  setAllowPartial,
  confirmText,
  setConfirmText,
  loading,
  onApplyReconcile,
  onApplyPolicy,
  closeDialog,
}) {
  const isPreview = job.kind === 'policy-dry-run' || job.kind === 'reconcile-dry-run';
  const isPolicy = job.kind === 'policy-dry-run' || job.kind === 'policy-result';
  const title = isPreview
    ? (isPolicy ? 'Review mode change' : 'Review settings changes')
    : (isPolicy ? 'Mode saved on station' : 'Settings results');
  const canConfirmApply = ack
    && confirmText === job?.confirmation_token
    && (!job || job.mode !== 'fleet-strict' || advancedAck)
    && (!blockedResults.length || allowPartial);

  return (
    <Modal title={title} onClose={closeDialog}>
      {modalError && <div className="fleet-sidecar__alert in-modal">{modalError}</div>}
      <DetailGrid
        items={[
          ['Mode', MODE_LABELS[job.mode] || job.mode],
          ...(isPreview ? [['Confirmation token', job.confirmation_token]] : []),
          ['Drones', (job.node_ids || Object.keys(job.results || {})).join(', ')],
          ...(blockedResults.length ? [['Blocked', blockedResults.length]] : []),
        ]}
      />
      <details className="fleet-sidecar__more">
        <summary>Technical details</summary>
        <DetailGrid items={[['Job', job.job_id], ['Reference hash', shortHash(job.baseline_hash)], ['Created', job.created_at]]} />
      </details>
      <div className="fleet-sidecar__job-results">
        {getJobResults(job).map(([nodeId, result]) => {
          const plan = result?.result || {};
          const error = result.error && sidecarErrorText(result.error, 'Check aircraft profile and review again.');
          const uncertain = result.outcome === 'unknown';
          const restored = result.outcome === 'rolled_back';
          const label = uncertain ? 'Unconfirmed' : restored ? 'Wi-Fi restored' : isPreview
            ? (result.ok ? 'Ready' : 'Blocked')
            : (result.skipped ? 'Skipped' : result.ok ? (plan.managed_profile ? 'Saved on aircraft' : 'Applied') : 'Failed');
          return (
            <div className="fleet-sidecar__job-row" key={nodeId}>
              <span>{nodeId}</span>
              <span className={`fleet-sidecar__badge ${result.ok ? 'ok' : uncertain || restored || result.skipped ? 'warn' : 'bad'}`}>{label}</span>
              <span className="fleet-sidecar__result-detail">
                <span>{error || STATUS_LABELS[plan.diff?.drift_state] || plan.diff?.drift_state}</span>
                {(error || plan.dry_run_id) ? (
                  <InfoHint
                    content={error || plan.dry_run_id}
                    label={`Result detail for node ${nodeId}`}
                    placement="left"
                  />
                ) : null}
              </span>
            </div>
          );
        })}
        {!isPolicy && !getJobResults(job).length && <div className="fleet-sidecar__empty">No aircraft results reported.</div>}
      </div>
      {isPreview && (
        <div className="fleet-sidecar__confirm">
          <label><input type="checkbox" checked={ack} onChange={(event) => setAck(event.target.checked)} /> Acknowledge risks</label>
          {job.mode === 'fleet-strict' && (
            <label><input type="checkbox" checked={advancedAck} onChange={(event) => setAdvancedAck(event.target.checked)} /> Allow replacement of aircraft settings</label>
          )}
          {blockedResults.length > 0 && (
            <label><input type="checkbox" checked={allowPartial} onChange={(event) => setAllowPartial(event.target.checked)} /> Apply to ready aircraft only</label>
          )}
          <input value={confirmText} onChange={(event) => setConfirmText(event.target.value)} placeholder="Preview token" aria-label="Type preview confirmation token" />
          <ActionButton phase={loading ? 'pending' : 'idle'} pendingLabel={isPolicy ? 'Saving mode…' : 'Applying settings…'}
            onClick={isPolicy ? onApplyPolicy : onApplyReconcile} disabled={!canConfirmApply}>
            <FaCheckCircle aria-hidden="true" />
            {isPolicy ? 'Save mode' : 'Apply settings'}
          </ActionButton>
        </div>
      )}
    </Modal>
  );
}

export default function FleetOpsSidecarPage({ config = SMART_WIFI_SIDECAR_CONFIG }) {
  const {
    sidecar,
    title,
    icon: HeaderIcon,
    defaultMode,
    docsRoute,
    modes,
    itemKind,
  } = config;
  const [table, setTable] = useState(null);
  const [selected, setSelected] = useState([]);
  const [mode, setMode] = useState(defaultMode);
  const [job, setJob] = useState(null);
  const [dialog, setDialog] = useState(null);
  const [ack, setAck] = useState(false);
  const [advancedAck, setAdvancedAck] = useState(false);
  const [allowPartial, setAllowPartial] = useState(false);
  const [includeUnreachable, setIncludeUnreachable] = useState(false);
  const [confirmText, setConfirmText] = useState('');
  const [opsToken, setOpsToken] = useState(() => {
    if (typeof window === 'undefined') return '';
    return window.sessionStorage?.getItem('fleetOpsMutationToken') || '';
  });
  const [error, setError] = useState('');
  const [modalError, setModalError] = useState('');
  const [loading, setLoading] = useState(false);
  const [operation, setOperation] = useState('');
  const [notice, setNotice] = useState('');
  const importInput = useRef(null);

  const rows = table?.rows || EMPTY_ROWS;
  const selectedRows = useMemo(
    () => rows.filter((row) => selected.includes(String(row.hw_id))),
    [rows, selected]
  );

  const load = async () => {
    setOperation('refresh');
    setLoading(true);
    setError('');
    try {
      const response = await getFleetSidecarResponse(sidecar);
      setTable(response?.data || response);
    } catch (err) {
      setError(errorMessage(err, 'Failed to load Fleet Ops sidecar table.'));
    } finally {
      setOperation('');
      setLoading(false);
    }
  };

  const resetConfirmation = () => {
    setAck(false);
    setAdvancedAck(false);
    setAllowPartial(false);
    setConfirmText('');
    setModalError('');
  };

  const updateOpsToken = (value) => {
    setOpsToken(value);
    if (typeof window !== 'undefined') {
      if (value) {
        window.sessionStorage?.setItem('fleetOpsMutationToken', value);
      } else {
        window.sessionStorage?.removeItem('fleetOpsMutationToken');
        window.localStorage?.removeItem('fleetOpsMutationToken');
      }
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sidecar]);

  useEffect(() => {
    if (includeUnreachable) return;
    setSelected((current) => current.filter((item) => {
      const row = rows.find((candidate) => String(candidate.hw_id) === item);
      return row && isRowReadyForMutation(row);
    }));
  }, [includeUnreachable, rows]);

  const toggleSelected = (row) => {
    if (!includeUnreachable && !isRowReadyForMutation(row)) {
      return;
    }
    const value = String(row.hw_id);
    setSelected((current) => (
      current.includes(value)
        ? current.filter((item) => item !== value)
        : [...current, value]
    ));
  };

  const runAction = async (handler, receiptKind, name) => {
    setOperation(name);
    setLoading(true);
    setError('');
    setModalError('');
    try {
      const response = await handler();
      const result = response?.data || response;
      setJob(receiptKind ? { ...result, kind: receiptKind, mode: result.mode ?? job?.mode } : result);
      setDialog({ type: 'job' });
      resetConfirmation();
      await load();
    } catch (err) {
      const status = err?.response?.status;
      if (receiptKind && (!status || status === 408 || status >= 500)) {
        setDialog(null);
        setError('Apply outcome unconfirmed. Refresh the aircraft profiles and check their current settings before making a new review.');
      } else if (dialog) {
        setModalError(errorMessage(err, 'Fleet Ops action failed.'));
      } else {
        setError(errorMessage(err, 'Fleet Ops action failed.'));
      }
    } finally {
      setOperation('');
      setLoading(false);
    }
  };

  const requireSelection = () => {
    if (!selected.length) {
      throw new Error('Select at least one drone first.');
    }
  };

  const dryRunReconcile = () => runAction(async () => {
    requireSelection();
    if (!isReconcileMode(mode)) {
      throw new Error('Reconcile is only available for fleet-merge or fleet-strict modes. Use policy preview to change observe/local posture.');
    }
    return dryRunFleetSidecarReconcileResponse(sidecar, { node_ids: selected, mode });
  }, undefined, 'review-settings');

  const applyReconcile = () => runAction(async () => {
    if (!job?.job_id || job.kind !== 'reconcile-dry-run') {
      throw new Error('Run reconcile preview first.');
    }
    if (!ack || confirmText !== job.confirmation_token) {
      throw new Error('Acknowledge risks and type the preview confirmation token before applying.');
    }
    if (jobBlockedResults(job).length && !allowPartial) {
      throw new Error('Preview has blocked nodes. Apply to ready aircraft only before continuing.');
    }
    return applyFleetSidecarReconcileResponse(sidecar, {
      dry_run_id: job.job_id,
      confirmation: {
        acknowledged_risks: true,
        advanced_strict_ack: advancedAck,
        confirmation_token: confirmText,
        operator: 'dashboard',
      },
    });
  }, 'settings-result');

  const dryRunPolicy = () => runAction(async () => {
    requireSelection();
    return dryRunFleetSidecarPolicyResponse(sidecar, { node_ids: selected, mode });
  }, undefined, 'review-mode');

  const applyPolicy = () => runAction(async () => {
    if (!job?.job_id || job.kind !== 'policy-dry-run') {
      throw new Error('Run policy preview first.');
    }
    if (!ack || confirmText !== job.confirmation_token) {
      throw new Error('Acknowledge risks and type the preview confirmation token before applying.');
    }
    return applyFleetSidecarPolicyResponse(sidecar, {
      dry_run_id: job.job_id,
      confirmation: {
        acknowledged_risks: true,
        advanced_strict_ack: advancedAck,
        confirmation_token: confirmText,
        operator: 'dashboard',
      },
    });
  }, 'policy-result');

  const openPromoteDialog = () => {
    if (selected.length !== 1) {
      setError('Select exactly one reference drone.');
      return;
    }
    const row = rows.find((candidate) => String(candidate.hw_id) === String(selected[0]));
    resetConfirmation();
    setDialog({ type: 'promote-confirm', row });
  };

  const confirmPromoteDraft = async () => {
    if (!dialog?.row?.hw_id) {
      setModalError('Select exactly one reference drone.');
      return;
    }
    if (table?.baseline?.editable) {
      await reviewBaseline(async () => ({ node_id: String(dialog.row.hw_id) }));
      return;
    }
    setLoading(true);
    setModalError('');
    try {
      const response = await promoteFleetSidecarDraftResponse(sidecar, { node_id: dialog.row.hw_id });
      const result = response?.data || response;
      setDialog({ type: 'promote-result', row: dialog.row, draft: result });
      resetConfirmation();
      await load();
    } catch (err) {
      setModalError(errorMessage(err, 'Promote draft failed.'));
    } finally {
      setLoading(false);
    }
  };

  const reviewBaseline = async (input) => {
    setLoading(true);
    setModalError('');
    setError('');
    setNotice('');
    try {
      const response = await reviewFleetSidecarBaselineResponse(sidecar, await input());
      setDialog({ type: 'baseline-review', review: response?.data || response });
    } catch (err) {
      const message = errorMessage(err, 'Could not review the fleet profile.');
      if (dialog) setModalError(message);
      else setError(message);
    } finally {
      setLoading(false);
    }
  };

  const importBaseline = (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    reviewBaseline(async () => {
      if (file.size > 1024 * 1024) throw new Error('Choose a JSON profile under 1 MB.');
      try {
        const profile = JSON.parse(await file.text());
        if (profile === null || typeof profile !== 'object' || Array.isArray(profile)) {
          throw new Error('Expected a profile object');
        }
        return { profile };
      } catch {
        throw new Error('Choose a valid JSON profile.');
      }
    });
  };

  const saveBaseline = async () => {
    setLoading(true);
    setModalError('');
    try {
      const response = await saveFleetSidecarBaselineResponse(sidecar, dialog.review);
      setTable((current) => ({ ...current, baseline: response?.data || response }));
      setDialog(null);
      setNotice('Fleet settings saved. Select aircraft to review and apply.');
    } catch (err) {
      setModalError(errorMessage(err, 'Could not save fleet settings.'));
    } finally {
      setLoading(false);
    }
  };

  const exportBaseline = async () => {
    setOperation('export');
    setLoading(true);
    setModalError('');
    try {
      const { data } = await exportFleetSidecarBaselineResponse(sidecar);
      downloadJson(`fleet-${sidecar}.json`, data);
    } catch (err) {
      setModalError(errorMessage(err, 'Could not export fleet settings.'));
    } finally {
      setOperation('');
      setLoading(false);
    }
  };

  const closeDialog = () => setDialog(null);
  const blockedResults = jobBlockedResults(job);
  const reconcileDisabled = loading || !selected.length || !isReconcileMode(mode);

  return (
    <main className="fleet-sidecar">
      <header className="fleet-sidecar__header">
        <div>
          <span className="fleet-sidecar__eyebrow">Fleet Ops</span>
          <h1><HeaderIcon aria-hidden="true" /> {title}</h1>
        </div>
        <div className="fleet-sidecar__header-actions">
          <DocsLink route={docsRoute} compact />
          <ActionButton phase={operation === 'refresh' ? 'checking' : 'idle'} checkingLabel="Refreshing…" onClick={load} disabled={loading}><FaRedo aria-hidden="true" /> Refresh</ActionButton>
        </div>
      </header>

      {error && <div className="fleet-sidecar__alert">{error}</div>}
      {notice && <p role="status">{notice}</p>}

      <section className="fleet-sidecar__toolbar" aria-label="Fleet settings and selection">
        <button type="button" onClick={() => { setModalError(''); setDialog({ type: 'baseline' }); }}>
          <FaEye aria-hidden="true" /> Fleet settings
        </button>
        {table?.baseline?.editable && (
          <>
            <button type="button" onClick={() => importInput.current?.click()} disabled={loading}>
              <FaFileImport aria-hidden="true" /> Import profile
            </button>
            <input hidden ref={importInput} type="file" accept=".json,application/json"
              aria-label="Profile file" onChange={importBaseline} disabled={loading} />
          </>
        )}
        {selectedRows.length > 0 && <>
          <PolicyModeDialog mode={mode} setMode={setMode} modes={modes} />
          <button type="button" onClick={openPromoteDialog} disabled={loading || selected.length !== 1}><FaFileExport aria-hidden="true" /> Copy from aircraft</button>
          <ActionButton phase={operation === 'review-settings' ? 'checking' : 'idle'} checkingLabel="Reviewing…"
            onClick={dryRunReconcile}
            disabled={reconcileDisabled}
            title={isReconcileMode(mode) ? 'Review settings for selected aircraft' : 'Use Review mode to allow fleet changes.'}
          >
            <FaProjectDiagram aria-hidden="true" /> Review settings
          </ActionButton>
          <ActionButton phase={operation === 'review-mode' ? 'checking' : 'idle'} checkingLabel="Reviewing…"
            onClick={dryRunPolicy} disabled={loading || !selected.length}><FaClipboardCheck aria-hidden="true" /> Review mode</ActionButton>
        </>}
        <details className="fleet-sidecar__more">
          <summary>Advanced</summary>
          <input
            className="fleet-sidecar__token-input"
            type="password"
            value={opsToken}
            onChange={(event) => updateOpsToken(event.target.value)}
            placeholder="Ops token"
            aria-label="Fleet Ops mutation token"
          />
          <label className="fleet-sidecar__inline-check">
            <input
              type="checkbox"
              checked={includeUnreachable}
              onChange={(event) => setIncludeUnreachable(event.target.checked)}
            />
            Include offline aircraft
          </label>
        </details>
      </section>

      <div className="fleet-sidecar__summary" aria-live="polite">
        {rows.length} aircraft{selectedRows.length > 0 && ` · ${selectedRows.length} selected`}
      </div>
      <SidecarStatusTable
        rows={rows}
        selected={selected}
        includeUnreachable={includeUnreachable}
        itemKind={itemKind}
        onToggleSelected={toggleSelected}
        onOpenNode={(row, focus = 'details') => setDialog({ type: 'node', row, focus })}
      />

      <SidecarProfileDialog config={config} table={table} dialog={dialog} closeDialog={closeDialog}
        exportBaseline={exportBaseline} exporting={operation === 'export'} loading={loading} modalError={modalError}
        editNetwork={(network) => { setModalError(''); setDialog({ type: 'edit-network', network }); }} />

      {dialog?.type === 'edit-network' && (
        <WifiNetworkEditor network={dialog.network} busy={loading} error={modalError}
          onReview={(wifi_network) => reviewBaseline(async () => ({ wifi_network }))}
          onCancel={() => { setModalError(''); setDialog({ type: 'baseline' }); }} />
      )}

      {dialog?.type === 'promote-confirm' && (
        <Modal title="Copy from aircraft" onClose={closeDialog}>
          {modalError && <div className="fleet-sidecar__alert in-modal">{modalError}</div>}
          <DetailGrid
            items={[
              ['Reference drone', droneLabel(dialog.row)],
              ['Presence', `${dialog.row?.presence?.state || 'unknown'} (${formatAge(dialog.row?.presence)})`],
              ['Local hash', shortHash(dialog.row?.local_hash)],
              ['Drift', dialog.row?.drift_state],
              [itemKind === 'mavlink' ? 'Endpoints' : 'Profiles', dialog.row?.profile_count],
            ]}
          />
          <div className="fleet-sidecar__confirm">
            <ActionButton phase={loading ? 'checking' : 'idle'} checkingLabel="Reading aircraft…" onClick={confirmPromoteDraft}>
              <FaFileExport aria-hidden="true" /> Generate Draft
            </ActionButton>
          </div>
        </Modal>
      )}

      {dialog?.type === 'promote-result' && (
        <Modal title="Settings draft" onClose={closeDialog}>
          <DetailGrid
            items={[
              ['Reference drone', droneLabel(dialog.row)],
              ['Fleet settings changed', dialog.draft?.mutated_repo_baseline ? 'yes' : 'no'],
              ['Draft hash', shortHash(dialog.draft?.draft?.summary?.hash || dialog.draft?.draft?.hash)],
              [itemKind === 'mavlink' ? 'Endpoints' : 'Profiles', dialog.draft?.draft?.summary?.profile_count ?? dialog.draft?.draft?.profile_count],
            ]}
          />
          <ProfileList
            profiles={dialog.draft?.draft?.summary?.profiles || dialog.draft?.draft?.profiles || []}
            endpoints={dialog.draft?.draft?.summary?.endpoints || dialog.draft?.draft?.endpoints || []}
            sources={dialog.draft?.draft?.summary?.sources || dialog.draft?.draft?.sources || []}
            itemKind={itemKind}
            emptyLabel={config.emptyLabel}
          />
        </Modal>
      )}

      {dialog?.type === 'baseline-review' && (
        <ConfirmDialog open appearance="console" title="Review fleet profile"
          confirmLabel="Save fleet settings" onConfirm={saveBaseline} busy={loading} busyLabel="Saving profile…"
          cancelLabel="Cancel" onCancel={closeDialog}
          message={<>
            {modalError && <p role="alert">{modalError}</p>}
            <p>This replaces the station profile. Apply it separately to selected aircraft.</p>
            {dialog.review.credential_changed && <p>New password for <strong>{dialog.review.network_label}</strong>.</p>}
            {itemKind === 'wifi' && !dialog.review.credential_changed && !dialog.review.network_label &&
              <p>New networks need credentials on each aircraft.</p>}
            <BaselineChanges review={dialog.review} itemKind={itemKind} />
          </>} />
      )}

      {dialog?.type === 'job' && job && (
        <DryRunApplyDialog
          job={job}
          blockedResults={blockedResults}
          modalError={modalError}
          ack={ack}
          setAck={setAck}
          advancedAck={advancedAck}
          setAdvancedAck={setAdvancedAck}
          allowPartial={allowPartial}
          setAllowPartial={setAllowPartial}
          confirmText={confirmText}
          setConfirmText={setConfirmText}
          loading={loading}
          onApplyReconcile={applyReconcile}
          onApplyPolicy={applyPolicy}
          closeDialog={closeDialog}
        />
      )}
    </main>
  );
}
