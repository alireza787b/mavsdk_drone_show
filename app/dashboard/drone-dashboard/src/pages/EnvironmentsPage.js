import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  FaCheckCircle,
  FaDownload,
  FaExclamationTriangle,
  FaInfoCircle,
  FaDesktop,
  FaPlane,
  FaSyncAlt,
  FaLayerGroup,
  FaRedoAlt,
  FaSearch,
  FaSlidersH,
  FaUpload,
} from 'react-icons/fa';

import {
  ActionIconButton,
  ConfirmDialog,
  DocsLink,
  EmptyState,
  OperatorCard,
  OperatorNotice,
  StatusBadge,
} from '../components/ui';
import {
  applyGcsEnvResponse,
  getEnvRegistryResponse,
  getFleetNodeEnvResponse,
  getGcsEnvResponse,
  getUnifiedGitStatusResponse,
  planFleetEnvResponse,
  patchFleetNodeEnvResponse,
  updateGcsEnvResponse,
} from '../services/gcsApiService';
import ProjectSettingsPreset from '../components/settings/ProjectSettingsPreset';
import ReceiverSettingsPreset from '../components/settings/ReceiverSettingsPreset';
import { listFleetCandidates } from '../services/fleetEnrollmentApiService';
import SettingsReview, { RunningSetting } from '../components/settings/SettingsReview';
import SettingField from '../components/settings/SettingField';
import { groupLabel, groupSettings, isUnsafeSettingInteger, normalizeSettingValue, settingValue } from '../utilities/environmentSettings';
import { downloadJson, parseEnvProfile } from '../utilities/environmentProfile';
import { useObservationResource } from '../contexts/ObservationContext';
import { getDroneOperatorAlias } from '../utilities/dronePresentation';
import { buildAircraftLabels } from '../utilities/swarmDesignPresentation';
import '../styles/EnvironmentsPage.css';

function compactHash(value) {
  const text = String(value || '');
  return text.length > 12 ? text.slice(0, 12) : text || 'none';
}

function displayValue(entry) {
  if (entry.secret) {
    return entry.secret_configured ? 'Configured' : 'Unset';
  }
  if (!entry.value_present || entry.value === null || entry.value === undefined || entry.value === '') {
    return entry.default === null || entry.default === undefined || entry.default === '' ? 'Unset' : `Default: ${settingValue(entry.default, entry)}`;
  }
  return settingValue(entry.value, entry);
}

function filterSettings(entries, query, showAdvanced, domain = 'all') {
  const text = query.trim().toLowerCase();
  const qualified = text.startsWith('params.');
  const attribute = text.slice('params.'.length);
  return entries.filter((entry) => {
    if (domain !== 'all' && entry.domain !== domain) return false;
    const searchableKey = !entry.secret && !entry.deprecated && ['operator', 'advanced'].includes(entry.ui_visibility);
    if (qualified) return searchableKey && Boolean(attribute) && entry.params_attribute?.toLowerCase() === attribute;
    const name = entry.name.toLowerCase();
    if (searchableKey && text && (text === name || `mds_${text}` === name || entry.title?.toLowerCase().includes(text))) return true;
    if (!showAdvanced && ['advanced', 'diagnostic', 'hidden'].includes(entry.ui_visibility)) return false;
    if (!text) return true;
    return [entry.name, entry.title, entry.domain, entry.value_type, entry.notes, entry.docs, displayValue(entry)]
      .join(' ').toLowerCase().includes(text);
  });
}

function valueTone(entry) {
  if (entry.deprecated) {
    return 'warning';
  }
  if (entry.secret && entry.secret_configured) {
    return 'success';
  }
  if (!entry.value_present) {
    return 'muted';
  }
  return 'neutral';
}

function matchesReceiver(receiver, snapshot) {
  return typeof snapshot?.revision === 'string' && !!snapshot.revision &&
    String(snapshot.hw_id) === String(receiver.hw_id) &&
    snapshot.node_uuid === receiver.node_uuid &&
    snapshot.summary?.runtime_mode === receiver.runtime_mode;
}

function presetReview(target, updates, reviewedEntries) {
  return {
    label: target.aircraftLabel, receiver: target.stagedPreset.receiver, revision: target.stagedPreset.revision,
    choices: Object.entries(updates).map(([name, proposed]) => ({
      name, proposed, entry: reviewedEntries.find(row => row.name === name),
    })),
  };
}

function presetValues(receipt, snapshot) {
  const verified = matchesReceiver(receipt.receiver, snapshot) && Array.isArray(snapshot.values);
  return receipt.choices.map(choice => {
    const entry = verified && snapshot.values.find(row => row.name === choice.name && !row.secret);
    return {
      ...choice,
      saved: entry && entry.value_present === true ? entry.value : null,
      absent: entry && entry.value_present === false,
      running: entry?.effective_value ?? null,
    };
  });
}

function normalizeError(error, fallback) {
  const detail = error?.response?.data?.detail;
  return typeof detail === 'string' ? detail : error?.message || fallback;
}

function resolveNodeHost(row) {
  if (!row || typeof row !== 'object') {
    return '';
  }
  const candidate = [
    row.ip,
    row.drone_ip,
    row.node_ip,
    row.netbird_ip,
    row.primary_control_ip,
    row.control_ip,
    row.reported_ip,
    row.observed_ip,
    row.local_ip,
    row.vpn_ip,
    row.host,
  ].find((value) => String(value || '').trim());
  return String(candidate || '').trim().replace(/\/+$/, '');
}

const NODE_IDENTITY_KEYS = new Set(['MDS_HW_ID', 'MDS_POS_ID', 'MDS_NODE_IDENTITY_FILE', 'MDS_LOCAL_ENV_FILE']);

function buildGcsEnvProfile(values) {
  return buildEnvProfile(values, { scope: 'gcs' });
}

function buildNodeEnvProfile(values, hwId) {
  return buildEnvProfile(values, { scope: 'node', hw_id: String(hwId || '') });
}

function buildEnvProfile(values, extra) {
  const entries = {};
  values.forEach((entry) => {
    if (!entry.editable || entry.secret || entry.deprecated || !entry.value_present || (extra.scope === 'node' && NODE_IDENTITY_KEYS.has(entry.name))) {
      return;
    }
    entries[entry.name] = entry.value === null || entry.value === undefined ? '' : String(entry.value);
  });

  return {
    version: 1,
    kind: 'mds-env-profile',
    ...extra,
    exported_at: new Date().toISOString(),
    entries,
  };
}

function buildInitialDraft(entry) {
  if (entry.value_present && entry.value !== null && entry.value !== undefined) {
    return String(entry.value);
  }
  if (entry.default !== null && entry.default !== undefined) {
    return String(entry.default);
  }
  return '';
}

function buildEnvEntryDocPath(entry) {
  const key = String(entry?.name || '').trim().toLowerCase().replace(/_/g, '-');
  return key ? `docs/reference/mds-environment-registry.generated.md#env-${key}` : 'docs/reference/mds-environment-registry.generated.md';
}

function savedSetting(entry) {
  if (entry.secret) return displayValue(entry);
  return entry.value_present ? settingValue(entry.value, entry) : 'Absent from file';
}

function SettingRow({ entry, targetScope, busy, readOnly = false, onOpen }) {
  const canEdit = !readOnly && entry.editable && !entry.secret && !entry.deprecated;
  const savedValue = savedSetting(entry);
  const showEmpty = !entry.value_present && !entry.secret;
  return (
    <button
      type="button"
      className="environments-page__entry"
      title={entry.name}
      aria-label={`${canEdit ? 'Edit' : 'View'} ${entry.name}`}
      aria-describedby={`setting-description-${entry.name}`}
      onClick={() => onOpen(targetScope, entry)}
      disabled={busy}
    >
      <span className="environments-page__entry-main">
        <strong>{entry.title}</strong>
      </span>
      <span hidden id={`setting-description-${entry.name}`}>{savedValue}</span>
      <span aria-hidden="true" title={savedValue} className={`environments-page__entry-current-value environments-page__entry-current-value--${valueTone(entry)}`}>
        {showEmpty ? '—' : savedValue}
      </span>
      {canEdit ? <FaSlidersH aria-hidden="true" /> : <FaInfoCircle aria-hidden="true" />}
    </button>
  );
}

function EnvEntryDialog({ entry, configPath, readOnly, busy, onSave, onClose }) {
  const [draft, setDraft] = useState(() => buildInitialDraft(entry));

  useEffect(() => {
    setDraft(buildInitialDraft(entry));
  }, [entry]);

  const canEdit = Boolean(!readOnly && entry.editable && !entry.secret && !entry.deprecated);
  const reason = entry.deprecated
    ? `Retired${entry.replacement ? `; use ${entry.replacement}` : ''}.`
    : entry.secret
      ? 'Secret values are file-backed and are not edited in the browser.'
      : !entry.editable
        ? 'This value is controlled by bootstrap, deployment defaults, or a dedicated workflow.'
        : '';

  return (
    <div
      className="environments-page__dialog"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) {
          onClose();
        }
      }}
    >
      <form
        className="environments-page__dialog-panel"
        role="dialog"
        aria-modal="true"
        aria-label={`${canEdit ? 'Edit' : 'View'} ${entry.name}`}
        onSubmit={(event) => {
          event.preventDefault();
          if (canEdit) {
            onSave(entry, draft);
          }
        }}
      >
        <header>
          <span>{canEdit ? <FaSlidersH aria-hidden="true" /> : <FaInfoCircle aria-hidden="true" />}</span>
          <strong>{entry.title}</strong>
          <button type="button" onClick={onClose} disabled={busy} aria-label="Close environment editor">×</button>
        </header>
        {canEdit ? (
          <SettingField entry={entry} label="Value" value={draft} onChange={setDraft} autoFocus disabled={busy} />
        ) : (
          <div className="environments-page__readonly-value">
            <span>Current</span>
            <strong>{displayValue(entry)}</strong>
            {reason ? <small>{reason}</small> : null}
          </div>
        )}
        {!entry.secret && (
          <dl className="environments-page__readback">
            <div><dt>Saved</dt><dd>{savedSetting(entry)}</dd></div>
            <RunningSetting entry={entry} />
          </dl>
        )}
        <details className="environments-page__setting-details">
          <summary>Details</summary>
          <dl>
            <div><dt>Setting</dt><dd><code>{entry.name}</code></dd></div>
            {!entry.secret && entry.default != null && <div><dt>Default</dt><dd>{settingValue(entry.default, entry)}</dd></div>}
            <div><dt>Type</dt><dd>{entry.value_type}</dd></div>
            <div><dt>Source</dt><dd>{configPath || entry.source_of_truth}</dd></div>
            <div><dt>Apply</dt><dd>{entry.apply_action}</dd></div>
          </dl>
          {entry.notes ? <p>{entry.notes}</p> : null}
          <div className="environments-page__dialog-docs">
            <DocsLink doc={{ label: 'Registry', docPath: buildEnvEntryDocPath(entry) }} />
            <DocsLink doc={{ label: 'Guide', docPath: entry.docs }} />
          </div>
        </details>
        <footer>
          <button type="button" className="operator-button operator-button--ghost" onClick={onClose} disabled={busy}>
            {canEdit ? 'Cancel' : 'Close'}
          </button>
          {canEdit ? (
            <button type="submit" className="operator-button operator-button--primary" disabled={busy}>
              {busy ? 'Reviewing…' : 'Review changes'}
            </button>
          ) : null}
        </footer>
      </form>
    </div>
  );
}

function buildNodePlanDraft(entry) {
  if (!entry) {
    return '';
  }
  if (entry.default !== null && entry.default !== undefined && entry.default !== '') {
    return String(entry.default);
  }
  if (entry.value_type === 'boolean') {
    return 'true';
  }
  return '';
}

function NodeEnvPlanner({
  entries,
  rows,
  query,
  busy,
  setBusy,
  setNotice,
}) {
  const [keyName, setKeyName] = useState('');
  const [draft, setDraft] = useState('');
  const [targetMode, setTargetMode] = useState('all');
  const [plan, setPlan] = useState(null);

  const selectedEntry = useMemo(
    () => entries.find((entry) => entry.name === keyName) || entries[0] || null,
    [entries, keyName],
  );

  useEffect(() => {
    if (!selectedEntry) {
      setKeyName('');
      setDraft('');
      return;
    }
    if (keyName !== selectedEntry.name) {
      setKeyName(selectedEntry.name);
    }
    setDraft(buildNodePlanDraft(selectedEntry));
  }, [keyName, selectedEntry]);

  if (!entries.length) {
    return null;
  }

  const targetRows = targetMode === 'visible' ? rows : [];
  const targetHwIds = targetRows
    .map((row) => row.hw_id)
    .filter((value) => value !== undefined && value !== null && String(value).trim());
  const targetLabel = targetMode === 'visible'
    ? `${targetHwIds.length} visible/reporting node(s)`
    : 'all configured/reporting nodes';

  const runPlan = async () => {
    if (!selectedEntry) {
      return;
    }
    setBusy(true);
    setPlan(null);
    try {
      const payload = {
        updates: { [selectedEntry.name]: draft },
        target_hw_ids: targetMode === 'visible' ? targetHwIds : [],
      };
      const response = await planFleetEnvResponse(payload);
      const data = response?.data || {};
      setPlan(data);
      setNotice({
        tone: data.blocked_count ? 'warning' : 'info',
        title: 'Fleet env dry-run complete',
        detail: `${data.target_count || 0} target(s), ${data.blocked_count || 0} blocked. Mutation is intentionally disabled in this release.`,
      });
    } catch (error) {
      setNotice({ tone: 'danger', title: 'Fleet env plan failed', detail: normalizeError(error, 'Could not validate fleet-node env plan.') });
    } finally {
      setBusy(false);
    }
  };

  return (
    <OperatorCard compact className="environments-page__node-planner" tone="info">
      <div className="environments-page__node-planner-main">
        <span><FaLayerGroup aria-hidden="true" /> Batch planner</span>
        <strong>Validate only</strong>
        <p>Preview one node-side env override across selected drones. Writes stay blocked until identity-safe fleet mutation is enabled.</p>
      </div>
      <div className="environments-page__node-planner-controls">
        <label>
          <span>Variable</span>
          <select value={selectedEntry?.name || ''} onChange={(event) => setKeyName(event.target.value)}>
            {entries.map((entry) => (
              <option key={entry.name} value={entry.name}>{entry.title} ({entry.name})</option>
            ))}
          </select>
        </label>
        <SettingField entry={selectedEntry} label="Value" value={draft} onChange={setDraft} disabled={busy} />
        <label>
          <span>Targets</span>
          <select value={targetMode} onChange={(event) => setTargetMode(event.target.value)}>
            <option value="all">All reported</option>
            <option value="visible">Visible filter</option>
          </select>
        </label>
        <button type="button" className="operator-button operator-button--primary" onClick={runPlan} disabled={busy || (targetMode === 'visible' && !targetHwIds.length)}>
          Plan
        </button>
      </div>
      <small>
        Target: {targetLabel}{query ? ` · filter "${query}"` : ''}
      </small>
      {plan ? (
        <div className="environments-page__node-plan-result">
          <StatusBadge tone={plan.blocked_count ? 'warning' : 'success'}>
            {plan.target_count} target(s)
          </StatusBadge>
          <StatusBadge tone="muted">{plan.mutation_policy}</StatusBadge>
        </div>
      ) : null}
    </OperatorCard>
  );
}

export default function EnvironmentsPage() {
  const importInputRef = useRef(null);
  const nodeImportInputRef = useRef(null);
  const [registry, setRegistry] = useState(null);
  const [gcsEnv, setGcsEnv] = useState(null);
  const [fleetStatus, setFleetStatus] = useState(null);
  const [acceptedReceivers, setAcceptedReceivers] = useState([]);
  const [presetReceipt, setPresetReceipt] = useState(null);
  const [selectedNodeKey, setSelectedNodeKey] = useState('');
  const [selectedNodeEnv, setSelectedNodeEnv] = useState(null);
  const [nodeEnvLoading, setNodeEnvLoading] = useState(false);
  const [query, setQuery] = useState('');
  const [domain, setDomain] = useState('all');
  const [scope, setScope] = useState('gcs');
  const { response: fleetConfig } = useObservationResource(scope === 'nodes' ? 'config' : null);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [nodeWorkflow, setNodeWorkflow] = useState('single');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [editingEntry, setEditingEntry] = useState(null);
  const [review, setReview] = useState(null);
  const targetEpoch = useRef(0);
  const nodeRead = useRef(0);
  const reviewedReceiver = useRef(null);
  const initiallySelectedNode = useRef(false);
  const [notice, setNotice] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const resetTarget = useCallback(() => {
    targetEpoch.current += 1;
    nodeRead.current += 1;
    reviewedReceiver.current = null;
    setReview(null);
    setPresetReceipt(null);
    setEditingEntry(null);
    setNodeEnvLoading(false);
    setSelectedNodeEnv(null);
    setNotice(null);
    setBusy(false);
  }, []);

  const selectNode = useCallback((key) => {
    resetTarget();
    setSelectedNodeKey(key);
  }, [resetTarget]);

  const refresh = useCallback(async ({ preserveNotice = false } = {}) => {
    setLoading(true);
    const [registryResult, envResult] = await Promise.allSettled([
      getEnvRegistryResponse(),
      getGcsEnvResponse(),
    ]);
    try {
      const failures = [];
      if (registryResult.status === 'fulfilled') {
        setRegistry(registryResult.value?.data || null);
      } else {
        failures.push(`registry: ${normalizeError(registryResult.reason, 'request failed')}`);
      }
      if (envResult.status === 'fulfilled') {
        setGcsEnv(envResult.value?.data || null);
      } else {
        setGcsEnv(null);
        failures.push(`GCS env: ${normalizeError(envResult.reason, 'request failed')}`);
      }
      if (failures.length) {
        throw new Error(failures.join(' | '));
      }
      getUnifiedGitStatusResponse()
        .then((response) => setFleetStatus(response?.data || null))
        .catch(() => setFleetStatus(null));
      if (!preserveNotice) {
        setNotice(null);
      }
    } catch (error) {
      setNotice({ tone: 'danger', title: 'Environment registry unavailable', detail: normalizeError(error, 'Could not load MDS environment metadata.') });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  useEffect(() => {
    if (scope !== 'nodes' || nodeWorkflow !== 'single') return;
    let current = true;
    listFleetCandidates({ includeInactive: true }).then(response => {
      if (!current) return;
      setAcceptedReceivers((response?.data?.candidates || []).filter(row =>
        row.registration_state === 'accepted' && row.node_uuid && row.hw_id != null));
    }).catch(() => { if (current) setAcceptedReceivers([]); });
    return () => { current = false; };
  }, [scope, nodeWorkflow]);

  const loadNodeEnv = useCallback(async (hwId, { preserveNotice = false } = {}) => {
    const request = ++nodeRead.current;
    if (!hwId) return;
    setNodeEnvLoading(true);
    try {
      const response = await getFleetNodeEnvResponse(hwId, {
        params: { include_hidden: showAdvanced },
      });
      if (request !== nodeRead.current) return;
      if (String(response?.data?.hw_id) !== hwId) throw new Error('The reply belongs to a different aircraft.');
      if (reviewedReceiver.current && !matchesReceiver(reviewedReceiver.current, response.data)) {
        throw new Error('The enrolled receiver could not be verified.');
      }
      setSelectedNodeEnv(response.data);
      if (!preserveNotice) {
        setNotice(null);
      }
      return response.data;
    } catch (error) {
      if (request !== nodeRead.current) return;
      setSelectedNodeEnv(null);
      setNotice({
        tone: 'danger',
        nodeKey: hwId, title: 'Settings unavailable',
        detail: normalizeError(error, 'Could not reach the selected drone env API.'),
      });
      return null;
    } finally {
      if (request === nodeRead.current) setNodeEnvLoading(false);
    }
  }, [showAdvanced]);

  const values = useMemo(() => Array.isArray(gcsEnv?.values) ? gcsEnv.values : [], [gcsEnv]);
  const nodeRows = useMemo(() => {
    const configured = new Map((Array.isArray(fleetConfig?.data) ? fleetConfig.data : [])
      .map((row) => [String(row.hw_id), row]));
    const rows = Object.values(fleetStatus?.git_status || {})
      .filter((row) => row?.hw_id != null && String(row.hw_id).trim())
      .map((row) => {
        const hwId = String(row.hw_id);
        const alias = getDroneOperatorAlias(configured.get(hwId)) || getDroneOperatorAlias(row);
        return { ...row, hw_id: hwId, callsign: alias?.value || `Aircraft ${hwId}` };
      });
    for (const candidate of acceptedReceivers) {
      const hwId = String(candidate.hw_id);
      const config = configured.get(hwId);
      if (!config || rows.some(row => row.hw_id === hwId)) continue;
      const alias = getDroneOperatorAlias(config);
      rows.push({ ...config, hw_id: hwId, callsign: alias?.value || `Aircraft ${hwId}` });
    }
    const labels = buildAircraftLabels(rows);
    return rows.map((row) => ({ ...row, label: labels[row.hw_id] }))
      .sort((a, b) => Number(a.pos_id || a.hw_id) - Number(b.pos_id || b.hw_id));
  }, [fleetStatus, fleetConfig, acceptedReceivers]);
  const domains = useMemo(() => {
    return Object.entries(groupSettings(values)).sort(([first], [second]) => first.localeCompare(second));
  }, [values]);
  const nodeEditableEntries = useMemo(() => {
    const registryEntries = Array.isArray(registry?.entries) ? registry.entries : [];
    return registryEntries
      .filter((entry) => entry.scope === 'node' && entry.editable && !entry.secret && !entry.deprecated)
      .sort((left, right) => {
        const domainCompare = String(left.domain || '').localeCompare(String(right.domain || ''));
        return domainCompare || String(left.title || left.name).localeCompare(String(right.title || right.name));
      });
  }, [registry]);

  const filteredValues = useMemo(() => filterSettings(values, query, showAdvanced, domain),
    [values, query, showAdvanced, domain]);

  const filteredNodeRows = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    if (!normalizedQuery) {
      return nodeRows;
    }
    const matches = nodeRows.filter((row) => [
      row.label,
      row.pos_id,
      row.hw_id,
      row.ip,
      row.env_runtime?.runtime_mode,
      row.env_runtime?.runtime_mode_source,
      row.env_runtime?.registry_hash,
      row.env_runtime?.local_env_path,
      row.env_runtime?.node_identity_path,
      ...(row.env_runtime?.unknown_keys || []),
      ...(row.env_runtime?.deprecated_keys || []),
    ].join(' ').toLowerCase().includes(normalizedQuery));
    return matches.length ? matches : nodeRows;
  }, [nodeRows, query]);

  useEffect(() => {
    if (scope !== 'nodes' || nodeWorkflow !== 'single') return;
    const available = nodeRows.map((row) => row.hw_id);
    if (selectedNodeKey && !available.includes(selectedNodeKey)) {
      selectNode('');
    } else if (!initiallySelectedNode.current && available.length) {
      initiallySelectedNode.current = true;
      selectNode(available[0]);
    }
  }, [nodeRows, nodeWorkflow, scope, selectNode, selectedNodeKey]);

  const selectedNode = nodeRows.find((row) => row.hw_id === selectedNodeKey);
  useEffect(() => {
    if (scope === 'nodes' && nodeWorkflow === 'single' && selectedNodeKey) {
      loadNodeEnv(selectedNodeKey);
    }
    return () => { nodeRead.current += 1; };
  }, [loadNodeEnv, nodeWorkflow, scope, selectedNodeKey]);

  useEffect(() => () => { targetEpoch.current += 1; }, []);

  const groupedValues = useMemo(() => groupSettings(filteredValues), [filteredValues]);

  const selectedNodeValues = useMemo(() => (
    String(selectedNodeEnv?.hw_id) === selectedNodeKey && Array.isArray(selectedNodeEnv?.values) ? selectedNodeEnv.values : []
  ), [selectedNodeEnv, selectedNodeKey]);
  const readbackRows = useMemo(() => presetReceipt && !nodeEnvLoading
    ? presetValues(presetReceipt, selectedNodeEnv) : null, [presetReceipt, selectedNodeEnv, nodeEnvLoading]);

  const verifiedNode = Boolean(selectedNode && String(selectedNodeEnv?.hw_id) === selectedNodeKey &&
    typeof selectedNodeEnv?.revision === 'string' && selectedNodeEnv.revision.length);

  const filteredSelectedNodeValues = useMemo(() => filterSettings(selectedNodeValues, query, showAdvanced),
    [selectedNodeValues, query, showAdvanced]);

  const groupedSelectedNodeValues = useMemo(() => groupSettings(filteredSelectedNodeValues), [filteredSelectedNodeValues]);

  const registryHash = registry?.registry_hash || gcsEnv?.registry_hash || '';
  const configPath = gcsEnv?.config_path || 'GCS env file';

  const getTarget = (targetScope) => ({
    epoch: targetEpoch.current,
    nodeKey: targetScope === 'node' ? selectedNodeKey : null,
    aircraftLabel: targetScope === 'node' ? selectedNode?.label : null,
    revision: targetScope === 'node' ? selectedNodeEnv?.revision : gcsEnv?.revision,
    path: targetScope === 'node' ? selectedNodeEnv?.config_path : configPath,
  });

  const reloadTarget = (target) => target.nodeKey
    ? loadNodeEnv(target.nodeKey, { preserveNotice: true })
    : refresh({ preserveNotice: true });

  const checkUnconfirmedSave = async (target, updates) => {
    setReview(null);
    if (target.stagedPreset) setPresetReceipt(null);
    const snapshot = await reloadTarget(target);
    if (target.epoch !== targetEpoch.current || snapshot === undefined) return;
    if (target.stagedPreset) {
      const receipt = presetReview(target, updates, target.changes.map(row => row.entry));
      const rows = presetValues(receipt, snapshot);
      setPresetReceipt(receipt);
      const comparable = rows.every(row => row.saved != null || row.absent);
      const matches = rows.every(row => row.saved != null && normalizeSettingValue(row.entry, row.saved) === normalizeSettingValue(row.entry, row.proposed));
      const detail = !comparable ? 'Current saved values could not be verified.'
        : matches ? 'Saved values match the review.' : 'Saved values differ from the review.';
      setNotice({ tone: 'warning', title: 'Save unconfirmed', detail });
      return;
    }
    const rows = new Map((Array.isArray(snapshot?.values) ? snapshot.values : []).map((row) => [row.name, row]));
    const comparable = typeof snapshot?.revision === 'string' && snapshot.revision.trim() &&
      snapshot.config_path === target.path && Object.keys(updates).every((name) => {
        const row = rows.get(name);
        return row && !row.secret && typeof row.value_present === 'boolean';
      });
    if (!comparable) {
      setNotice({ nodeKey: target.nodeKey, tone: 'warning', title: 'Save unconfirmed',
        detail: 'Refresh aircraft settings before trying again.' });
      return;
    }
    const matches = Object.entries(updates).every(([name, after]) => {
      const row = rows.get(name);
      return row.value_present && row.value === after;
    });
    setNotice({ nodeKey: target.nodeKey, tone: matches ? 'info' : 'warning',
      title: matches ? 'Saved values match the review' : 'Saved values differ from the review',
      detail: matches ? null : 'Review the current values before saving again.' });
  };

  const handleReviewError = async (error, title, target) => {
    if (target.epoch !== targetEpoch.current) return;
    setEditingEntry(null);
    setReview(null);
    setPresetReceipt(null);
    if (error?.response?.status === 409) {
      setNotice({ tone: 'warning', title: target.stagedPreset ? 'Project preset or receiver settings changed' : target.nodeKey ? `Settings changed for ${target.aircraftLabel}` : 'Ground station settings changed', detail: 'Review the latest saved values before saving again.' });
      await reloadTarget(target);
    } else {
      setNotice({ tone: 'danger', title: target.aircraftLabel ? `${title} for ${target.aircraftLabel}` : title, detail: normalizeError(error, 'Could not verify the settings.') });
    }
  };

  const updateSettings = (target, updates, dryRun = false) => {
    const payload = { updates, expected_revision: target.revision, ...(dryRun && { dry_run: true }),
      ...(target.stagedPreset && { staged_preset: target.stagedPreset }) };
    return target.nodeKey
      ? patchFleetNodeEnvResponse(target.nodeKey, { ...payload, expected_hw_id: target.nodeKey })
      : updateGcsEnvResponse(payload);
  };

  const reviewUpdates = async (updates, target, latestNode = null) => {
    if (target.epoch !== targetEpoch.current) return;
    if (!target.revision || (target.nodeKey && !latestNode && !verifiedNode)) throw new Error('Reload settings from a target that supports change review.');
    const entries = new Map((target.nodeKey ? (latestNode?.values || selectedNodeValues) : values).map((entry) => [entry.name, entry]));
    for (const name of Object.keys(updates)) {
      const entry = entries.get(name);
      if (!entry?.editable || entry.secret || entry.deprecated || (target.nodeKey && NODE_IDENTITY_KEYS.has(name))) {
        throw new Error(`${name} cannot be edited in these settings. Check the profile and try again.`);
      }
      if (isUnsafeSettingInteger(entry, updates[name])) {
        throw new Error(`Quote the integer for ${entry.title} in the profile to preserve all digits.`);
      }
      if (entry.maximum != null && normalizeSettingValue(entry, updates[name]) === null) {
        throw new Error(`Choose a supported value for ${entry.title}.`);
      }
    }
    const response = await updateSettings(target, updates, true);
    if (target.epoch !== targetEpoch.current) return;
    const data = response?.data;
    if (data?.dry_run !== true || data.revision !== target.revision || !Array.isArray(data.changes) ||
        (target.nodeKey && String(data.hw_id) !== target.nodeKey) ||
        (target.stagedPreset && (data.node_uuid !== target.stagedPreset.receiver.node_uuid ||
          data.runtime_mode !== target.stagedPreset.receiver.runtime_mode))) {
      throw new Error('The target returned an incomplete review. Reload settings and try again.');
    }
    const changes = data.changes.map((change) => {
      const entry = entries.get(change.name);
      if (!Object.prototype.hasOwnProperty.call(updates, change.name) ||
          typeof change.after !== 'string' || typeof change.before_present !== 'boolean' ||
          (change.before_present ? typeof change.before !== 'string' : change.before !== null)) {
        throw new Error('The review contains an unrecognized change. Reload settings and try again.');
      }
      if (target.stagedPreset && normalizeSettingValue(entry, change.after) !== normalizeSettingValue(entry, updates[change.name])) {
        throw new Error('The review differs from the staged preference.');
      }
      return { ...change, entry };
    });
    setEditingEntry(null);
    if (target.stagedPreset) {
      setPresetReceipt({ ...presetReview(target, updates, [...entries.values()]), compared: true });
    }
    if (changes.length) {
      setReview({ ...target, changes, path: data.config_path || target.path, warnings: data.warnings });
      setNotice(null);
    } else {
      setNotice({ tone: 'info', title: 'No changes to save', detail: target.aircraftLabel
        ? `The proposed values already match the saved settings for ${target.aircraftLabel}.`
        : target.retiredKeys?.length ? 'Current settings already match. Retired entries were skipped.'
          : 'The proposed values already match the saved settings.' });
    }
  };

  const comparePreset = async (updates, stagedPreset, signal) => {
    const target = { ...getTarget('node'), stagedPreset };
    if (target.epoch !== targetEpoch.current || signal.aborted || busy || review || editingEntry) return false;
    setBusy(true);
    setPresetReceipt(null);
    try {
      reviewedReceiver.current = stagedPreset.receiver;
      const latest = await loadNodeEnv(target.nodeKey);
      if (signal.aborted || target.epoch !== targetEpoch.current) return;
      if (!matchesReceiver(stagedPreset.receiver, latest) || !Array.isArray(latest.values)) {
        setNotice({ tone: 'warning', title: 'Receiver not verified', detail: 'Connect the enrolled receiver and review again.' });
        return;
      }
      const proposal = { ...target, revision: latest.revision, path: latest.config_path };
      await reviewUpdates(updates, proposal, latest);
    } catch (error) {
      if (signal.aborted) return;
      await handleReviewError(error, 'Preset review failed', target);
    } finally {
      if (target.epoch === targetEpoch.current && !signal.aborted) setBusy(false);
    }
  };

  const reportSaved = (data, aircraftLabel) => {
    const savedTitle = aircraftLabel ? `Settings saved for ${aircraftLabel}` : 'Saved';
    setNotice({
      tone: data.restart_required ? 'warning' : 'success',
      title: data.restart_required ? `${savedTitle}. Apply pending.` : (aircraftLabel ? savedTitle : 'Environment saved'),
      detail: data.changed_keys?.length
        ? `${data.changed_keys.join(', ')} updated in ${data.config_path}.`
        : 'No file change was required.',
    });
  };

  const confirmReview = async (updates) => {
    if (!review || review.epoch !== targetEpoch.current || busy || !Object.keys(updates).length) return;
    setBusy(true);
    try {
      const response = await updateSettings(review, updates);
      if (review.epoch !== targetEpoch.current) return;
      const data = response?.data;
      if (review.nodeKey && (data?.success !== true || data.dry_run !== false ||
          String(data.hw_id) !== review.nodeKey || !data.revision ||
          (review.stagedPreset && (data.node_uuid !== review.stagedPreset.receiver.node_uuid ||
            data.runtime_mode !== review.stagedPreset.receiver.runtime_mode)))) {
        throw new Error('Save could not be confirmed. Reload the selected aircraft settings.');
      }
      setReview(null);
      if (!review.stagedPreset) reportSaved(data, review.aircraftLabel);
      else setPresetReceipt(null);
      const latest = await reloadTarget(review);
      if (review.epoch !== targetEpoch.current) return;
      if (review.stagedPreset) {
        const receipt = presetReview(review, updates, review.changes.map(row => row.entry));
        const rows = presetValues(receipt, latest);
        const matches = rows.every(row => row.saved != null && normalizeSettingValue(row.entry, row.saved) === normalizeSettingValue(row.entry, row.proposed));
        setPresetReceipt(receipt);
        setNotice(matches ? { tone: 'success', title: `Settings saved for ${review.aircraftLabel}` }
          : { tone: 'warning', title: 'Saved receipt; current values not confirmed', detail: 'Check the receiver before saving again.' });
      }
    } catch (error) {
      if (review.epoch !== targetEpoch.current) return;
      const status = error?.response?.status;
      if (review.nodeKey && (status == null || status === 408 || status >= 500)) {
        await checkUnconfirmedSave(review, updates);
      } else {
        await handleReviewError(error, 'Settings save failed', review);
      }
    } finally {
      if (review.epoch === targetEpoch.current) setBusy(false);
    }
  };

  const saveEntry = async (entry, value) => {
    if (busy || editingEntry.readOnly) return;
    const target = editingEntry.target;
    setBusy(true);
    try {
      await reviewUpdates({ [entry.name]: value }, target);
    } catch (error) {
      await handleReviewError(error, 'Settings review failed', target);
    } finally {
      if (target.epoch === targetEpoch.current) setBusy(false);
    }
  };

  const openEntryEditor = (targetScope, entry) => {
    if (busy || loading || review) return;
    setPresetReceipt(null);
    const readOnly = targetScope === 'node' && (!verifiedNode || NODE_IDENTITY_KEYS.has(entry.name));
    setEditingEntry({ target: getTarget(targetScope), entry, readOnly });
  };

  const applyEnv = async () => {
    setBusy(true);
    try {
      const response = await applyGcsEnvResponse();
      const data = response?.data || {};
      setNotice({
        tone: data.status === 'scheduled' ? 'success' : 'info',
        title: data.message || 'Environment apply completed',
        detail: data.scheduled ? `Restart scheduled in ${data.restart_delay_ms || 0} ms.` : 'No restart was scheduled.',
      });
    } catch (error) {
      setNotice({ tone: 'danger', title: 'Apply failed', detail: normalizeError(error, 'Could not schedule the GCS restart.') });
    } finally {
      setBusy(false);
    }
  };

  const exportGcsProfile = () => {
    const profile = buildGcsEnvProfile(values);
    downloadJson('mds-gcs-env-profile.json', profile);
    setNotice({
      tone: 'success',
      title: 'GCS env profile exported',
      detail: `${Object.keys(profile.entries).length} editable non-secret value(s) exported.`,
    });
  };

  const exportNodeProfile = () => {
    if (!selectedNodeKey || !selectedNodeValues.length) {
      return;
    }
    const profile = buildNodeEnvProfile(selectedNodeValues, selectedNodeKey);
    downloadJson(`mds-node-${selectedNodeKey}-env-profile.json`, profile);
    setNotice({
      tone: 'success',
      title: `Profile exported for ${selectedNode.label}`,
      detail: `${Object.keys(profile.entries).length} editable non-secret value(s) exported.`,
    });
  };

  const handleImportFile = (event, targetScope) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || busy || loading || (targetScope === 'node' && (!verifiedNode || nodeWorkflow !== 'single'))) return;

    const target = { ...getTarget(targetScope), stationProfile: targetScope === 'gcs' };
    setBusy(true);
    const reader = new FileReader();
    reader.onload = async () => {
      try {
        if (target.epoch !== targetEpoch.current) return;
        const updates = parseEnvProfile(String(reader.result || ''), targetScope);
        if (targetScope === 'gcs' && gcsEnv?.registry_hash && registry?.registry_hash === gcsEnv.registry_hash) {
          const retired = (registry.entries || []).filter(entry =>
            entry.scope === 'gcs' && entry.deprecated && entry.replacement === null && entry.secret === false &&
            Object.prototype.hasOwnProperty.call(updates, entry.name));
          for (const entry of retired) delete updates[entry.name];
          if (retired.length && !Object.keys(updates).length) {
            setNotice({ tone: 'info', title: 'No current settings in this profile', detail: 'The saved options are retired.' });
            return;
          }
          target.retiredKeys = retired.map(entry => entry.name);
        }
        if (target.stationProfile) {
          // An identical stored value may use a legacy spelling the writer no longer accepts.
          for (const entry of values) {
            if (entry.value_present && entry.editable && !entry.secret && !entry.deprecated && updates[entry.name] === entry.value) {
              delete updates[entry.name];
            }
          }
        }
        await reviewUpdates(updates, target);
      } catch (error) {
        await handleReviewError(error, 'Profile import rejected', target);
      } finally {
        if (target.epoch === targetEpoch.current) setBusy(false);
      }
    };
    reader.onerror = () => {
      if (target.epoch !== targetEpoch.current) return;
      setBusy(false);
      setNotice({ tone: 'danger', title: 'Profile import failed', detail: 'Could not read the selected file.' });
    };
    reader.readAsText(file);
  };

  const switchScope = (next) => {
    if (scope === next) return;
    resetTarget();
    setScope(next);
  };
  const switchWorkflow = (next) => {
    if (nodeWorkflow === next) return;
    resetTarget();
    setNodeWorkflow(next);
  };

  return (
    <main className="operator-page-shell operator-console environments-page">
      <header className="environments-page__header">
        <h1>Settings</h1>
        <div className="environments-page__scope-tabs" role="group" aria-label="Settings target">
          <button type="button" aria-pressed={scope === 'gcs'} onClick={() => switchScope('gcs')} disabled={busy}>
            <FaDesktop aria-hidden="true" /> Ground station
          </button>
          <button type="button" aria-pressed={scope === 'nodes'} onClick={() => switchScope('nodes')} disabled={busy}>
            <FaPlane aria-hidden="true" /> Fleet nodes
          </button>
          <button type="button" aria-pressed={scope === 'project'} onClick={() => switchScope('project')} disabled={busy}>
            <FaLayerGroup aria-hidden="true" /> Project preset
          </button>
        </div>
        {scope !== 'project' && <div className="environments-page__actions" role="group" aria-label="Settings actions">
          <ActionIconButton icon={<FaSyncAlt />} label="Refresh environments" title="Refresh settings" onClick={() => {
            refresh();
            if (scope === 'nodes' && nodeWorkflow === 'single' && selectedNodeKey) loadNodeEnv(selectedNodeKey);
          }} disabled={busy || loading || nodeEnvLoading} />
          {scope === 'gcs' ? (
            <>
              <ActionIconButton icon={<FaUpload />} label="Import GCS env profile" onClick={() => importInputRef.current?.click()} disabled={busy || loading}>Import</ActionIconButton>
              <ActionIconButton icon={<FaDownload />} label="Export GCS env profile" onClick={exportGcsProfile} disabled={busy || loading || !values.length}>Export</ActionIconButton>
              <ActionIconButton icon={<FaRedoAlt />} label="Apply GCS environment restart" tone="warning" onClick={applyEnv} disabled={busy || loading}>Restart GCS</ActionIconButton>
            </>
          ) : nodeWorkflow === 'single' && (
            <>
              <ActionIconButton icon={<FaUpload />} label="Import selected drone env profile" onClick={() => nodeImportInputRef.current?.click()} disabled={busy || nodeEnvLoading || !verifiedNode}>Import</ActionIconButton>
              <ActionIconButton icon={<FaDownload />} label="Export selected drone env profile" onClick={exportNodeProfile} disabled={busy || nodeEnvLoading || !selectedNodeValues.length}>Export</ActionIconButton>
            </>
          )}
          <ActionIconButton icon={<FaInfoCircle />} label="Settings information" title="Settings information" onClick={() => setDetailsOpen(true)} />
        </div>}
      </header>
      {scope === 'project' && <ProjectSettingsPreset />}
      {scope !== 'project' && <>
      {detailsOpen && (
        <ConfirmDialog open appearance="console" title="Settings information" cancelLabel="Close" onCancel={() => setDetailsOpen(false)}
          message={(
            <div className="environments-page__info">
              <dl>
                {scope === 'gcs' && <div><dt>Ground station settings file</dt><dd>{configPath}{gcsEnv?.config_present === false && ' (missing)'}</dd></div>}
                {scope === 'gcs' && gcsEnv?.deprecated_keys?.length > 0 &&
                  <div><dt>Retired settings</dt><dd>{gcsEnv.deprecated_keys.join(', ')}</dd></div>}
                <div><dt>Station registry</dt><dd>v{registry?.version || gcsEnv?.registry_version || '?'} · {compactHash(registryHash)}</dd></div>
                {scope === 'nodes' && nodeWorkflow === 'single' && selectedNode && (
                  <>
                    <div><dt>Aircraft</dt><dd>{selectedNode.label}</dd></div>
                    <div><dt>Hardware ID</dt><dd>{selectedNodeKey}</dd></div>
                    {selectedNode.pos_id != null && <div><dt>Show slot</dt><dd>{selectedNode.pos_id}</dd></div>}
                    <div><dt>Host</dt><dd>{resolveNodeHost(selectedNode) || 'Unknown'}</dd></div>
                    <div><dt>Settings file</dt><dd>{selectedNodeEnv?.config_path || selectedNode.env_runtime?.local_env_path || 'Unknown'}</dd></div>
                    <div><dt>Node registry</dt><dd>{compactHash(selectedNodeEnv?.registry_hash || selectedNode.env_runtime?.registry_hash)}</dd></div>
                    <div><dt>Mode</dt><dd>{selectedNode.env_runtime?.runtime_mode || 'Unknown'}</dd></div>
                    <div><dt>Identity file</dt><dd>{selectedNode.env_runtime?.node_identity_path || 'Unknown'}</dd></div>
                  </>
                )}
              </dl>
              <nav aria-label="Settings documentation">
                <DocsLink doc={{ label: 'Find MDS parameters', docPath: 'docs/reference/mds-environment-registry.md' }} />
                <Link to="/px4-parameters">PX4 firmware parameters</Link>
                <DocsLink route="/environments" label="Environment guide" />
                <DocsLink doc={{ label: 'Variable reference', docPath: 'docs/reference/mds-environment-registry.generated.md' }} />
              </nav>
            </div>
          )}
        />
      )}
      <input
        ref={importInputRef}
        type="file"
        accept="application/json,.json"
        className="environments-page__file-input"
        onChange={(event) => handleImportFile(event, 'gcs')}
        aria-label="Import GCS env profile file"
      />
      <input
        ref={nodeImportInputRef}
        type="file"
        accept="application/json,.json"
        className="environments-page__file-input"
        onChange={(event) => handleImportFile(event, 'node')}
        aria-label="Import selected drone env profile file"
      />
      {notice ? (
        <OperatorNotice tone={notice.tone} title={notice.nodeKey && selectedNode ? `${notice.title} for ${selectedNode.label}` : notice.title} icon={notice.tone === 'success' ? <FaCheckCircle /> : undefined}>
          {notice.detail}
        </OperatorNotice>
      ) : null}

      {scope === 'gcs' && gcsEnv?.warnings?.length ? (
        <OperatorNotice tone="warning" title="Registry warnings" icon={<FaExclamationTriangle />}>
          <span>{gcsEnv.warnings.join(' ')}</span>
          {gcsEnv.unknown_keys?.length ? (
            <span className="environments-page__warning-keys">
              {(gcsEnv.unknown_keys || []).map((key) => <StatusBadge key={`unknown-${key}`} tone="warning">{key}</StatusBadge>)}
            </span>
          ) : null}
        </OperatorNotice>
      ) : null}

      <section className="environments-page__toolbar" aria-label="Environment filters">
        {scope === 'nodes' ? (
          <div className="environments-page__scope-tabs" role="group" aria-label="Fleet node environment mode">
            <button type="button" disabled={busy && nodeWorkflow === 'batch'} aria-pressed={nodeWorkflow === 'single'} onClick={() => switchWorkflow('single')}>
              Single
            </button>
            <button type="button" aria-pressed={nodeWorkflow === 'batch'} onClick={() => switchWorkflow('batch')}>
              Batch
            </button>
          </div>
        ) : null}
        {scope === 'nodes' && nodeWorkflow === 'single' && (
          <select aria-label="Aircraft" value={selectedNodeKey} onChange={(event) => selectNode(event.target.value)}>
            <option value="">Select an aircraft</option>
            {nodeRows.map((row) => <option key={row.hw_id} value={row.hw_id}>{row.label}</option>)}
          </select>
        )}
        <label className="environments-page__search">
          <FaSearch aria-hidden="true" />
          <input aria-label="Search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search settings" />
        </label>
        {scope === 'gcs' && (
          <select aria-label="Domain" value={domain} onChange={(event) => setDomain(event.target.value)}>
            <option value="all">All domains</option>
            {domains.map(([key, entries]) => <option key={key} value={key}>{groupLabel(entries[0])}</option>)}
          </select>
        )}
        <button type="button" aria-pressed={showAdvanced} disabled={busy && scope === 'nodes'} className="operator-button operator-button--ghost" onClick={() => setShowAdvanced((current) => !current)}>
          Advanced
        </button>
      </section>

      {loading && scope === 'gcs' ? (
        <EmptyState icon={<FaSlidersH />} title="Loading environments" detail="Reading the registry and GCS host env file." />
      ) : null}

      {!loading && scope === 'gcs' && filteredValues.length === 0 ? (
        <EmptyState icon={<FaSearch />} title="No matching variables" detail="Change the search, domain, or advanced filter." />
      ) : null}

      {!loading && scope === 'gcs' && filteredValues.length ? (
        <div className="environments-page__groups">
          {Object.entries(groupedValues).map(([groupDomain, entries]) => (
            <section key={groupDomain} className="environments-page__group" aria-label={`${groupLabel(entries[0])} environment variables`}>
              <header>
                <h2>{groupLabel(entries[0])}</h2>
                <span>Saved value</span>
              </header>
              <div className="environments-page__grid">
                {entries.map((entry) => (
                  <SettingRow
                    key={entry.name}
                    entry={entry}
                    targetScope="gcs"
                    busy={busy}
                    onOpen={openEntryEditor}
                  />
                ))}
              </div>
            </section>
          ))}
        </div>
      ) : null}

      {!loading && scope === 'nodes' && nodeWorkflow === 'batch' ? (
        <NodeEnvPlanner
          entries={nodeEditableEntries}
          rows={filteredNodeRows}
          query={query}
          busy={busy}
          setBusy={setBusy}
          setNotice={setNotice}
        />
      ) : null}

      {!loading && scope === 'nodes' && !nodeRows.length && (
        <EmptyState icon={<FaSearch />} title="No aircraft reported" />
      )}

      {scope === 'nodes' && nodeWorkflow === 'single' && selectedNode && (
        <section className="environments-page__groups" aria-label="Fleet node environment editor">
          <ReceiverSettingsPreset key={selectedNodeKey} hwId={selectedNodeKey} label={selectedNode.label} connected={verifiedNode}
            busy={busy || !!review || !!editingEntry} onCompare={comparePreset} />
          {readbackRows && <section aria-label="Preset save result" className="environments-page__preset environments-page__review environments-page__receipt">
            <header><h2>{presetReceipt.compared ? 'Compared' : 'Readback from'} {presetReceipt.label}</h2>
              <small>Reviewed preset · Revision {presetReceipt.revision}</small></header>
            {readbackRows.map(row => <section key={row.name} aria-label={row.entry.title}>
              <h3>{row.entry.title}</h3>
              <dl><div><dt>Saved</dt><dd>{row.absent ? 'Absent from file' : row.saved == null ? 'Unavailable' : settingValue(row.saved, row.entry)}</dd></div>
                <div><dt>Running</dt><dd>{row.running == null ? 'Unavailable' : settingValue(row.running, row.entry)}</dd></div>
                {presetReceipt.compared && <div><dt>Proposed</dt><dd>{settingValue(row.proposed, row.entry)}</dd></div>}</dl>
            </section>)}
          </section>}
          {nodeEnvLoading && <EmptyState icon={<FaSlidersH />} title={`Loading settings for ${selectedNode.label}`} />}
          {!nodeEnvLoading && !selectedNodeEnv && (
            <button type="button" className="operator-button operator-button--ghost" onClick={() => loadNodeEnv(selectedNodeKey)}>
              Reload settings for {selectedNode.label}
            </button>
          )}
          {!nodeEnvLoading && selectedNodeEnv && (
            <>
              {!verifiedNode && <OperatorNotice tone="info" title="Read-only aircraft settings">This aircraft has not provided a verified settings revision.</OperatorNotice>}
              {selectedNodeEnv.warnings?.length > 0 && <OperatorNotice tone="warning" title="Aircraft settings warnings">{selectedNodeEnv.warnings.join(' ')}</OperatorNotice>}
              {!filteredSelectedNodeValues.length && <EmptyState icon={<FaSearch />} title="No matching settings" detail="Check the search or advanced filter." />}
              {Object.entries(groupedSelectedNodeValues).map(([groupDomain, entries]) => (
                <section key={groupDomain} className="environments-page__group" aria-label={`${groupLabel(entries[0])} node environment variables`}>
                  <header><h2>{groupLabel(entries[0])}</h2><span>Saved value</span></header>
                  {entries.map((entry) => (
                    <SettingRow key={entry.name} entry={entry} targetScope="node" busy={busy}
                      readOnly={!verifiedNode || NODE_IDENTITY_KEYS.has(entry.name)} onOpen={openEntryEditor} />
                  ))}
                </section>
              ))}
            </>
          )}
        </section>
      )}

      {editingEntry ? (
        <EnvEntryDialog entry={editingEntry.entry} readOnly={editingEntry.readOnly} configPath={editingEntry.target.path} busy={busy} onSave={saveEntry} onClose={() => setEditingEntry(null)} />
      ) : null}
      {review && <SettingsReview plan={review} busy={busy} onConfirm={confirmReview} onClose={() => setReview(null)} />}
      </>}
    </main>
  );
}
