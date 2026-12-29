import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaDownload, FaSearch, FaSyncAlt, FaUpload } from 'react-icons/fa';
import { getProjectSettingsPreset, saveProjectSettingsPreset } from '../../services/gcsApiService';
import { downloadJson, readEnvProfileEntries } from '../../utilities/environmentProfile';
import { ActionIconButton, EmptyState, OperatorNotice } from '../ui';
import { filterSettings, groupLabel, groupSettings, normalizeSettingValue, settingValue } from '../../utilities/environmentSettings';
import SettingField from './SettingField';
import SettingsReview from './SettingsReview';

const profileVersion = { node: 1, gcs: 2 };
const preferenceLabel = { node: 'Aircraft preferences', gcs: 'Ground station preferences' };
const PEER_PATH_SETTING = 'MDS_SMART_SWARM_PEER_PATH_QUALITY_ENABLED';

function profileFor(scope, entries, reference) {
  return { kind: 'mds-env-profile', version: profileVersion[scope], scope, entries, ...(reference && {defaults_reference: reference}) };
}

export function validateSnapshot(data, scope) {
  const profile = data?.profile;
  if (!data || (data.project_id !== null && (typeof data.project_id !== 'string' || !data.project_id)) ||
      !Number.isSafeInteger(data.workspace_generation) || data.workspace_generation < 0 ||
      !Number.isSafeInteger(data.revision) || data.revision < 0 || !Array.isArray(data.settings) ||
      profile?.kind !== 'mds-env-profile' || profile.scope !== scope || profile.version !== profileVersion[scope] ||
      !profile.entries || typeof profile.entries !== 'object' || Array.isArray(profile.entries) ||
      !data.settings.every(entry => typeof entry?.name === 'string' && typeof entry.title === 'string' &&
        typeof entry.value_type === 'string' && Array.isArray(entry.allowed_values) &&
        entry.allowed_values.every(value => typeof value === 'string') &&
        (entry.inherited_value == null || normalizeSettingValue(entry, entry.inherited_value) !== null)) ||
      !Object.entries(profile.entries).every(([key, value]) => data.settings.some(entry =>
        entry.name === key && typeof value === 'string' && normalizeSettingValue(entry, value) !== null) ||
        (profile.defaults_reference?.fields?.[key] && typeof value === 'string'))) {
    throw new Error('Invalid project preset response');
  }
  return data;
}

function runningValue(snapshot, entry) {
  return normalizeSettingValue(entry, snapshot.running_entries?.[entry.name]);
}

function runningLabel(snapshot, entry) {
  const value = runningValue(snapshot, entry);
  return value === null ? 'Running value unavailable' : `Running value ${settingValue(value, entry)}`;
}

function restartPending(snapshot, entry, savedValue) {
  const running = runningValue(snapshot, entry);
  const saved = normalizeSettingValue(entry, savedValue ?? entry.inherited_value ?? entry.default);
  return running !== null && saved !== null && running !== saved;
}

function changesFrom(snapshot, proposed) {
  const saved = snapshot.profile.entries;
  return snapshot.settings.flatMap(setting => {
    const entry = snapshot.profile.scope === 'gcs'
      ? { ...setting, effective_value: runningValue(snapshot, setting) }
      : setting;
    const before = saved[entry.name] ?? null;
    const after = proposed[entry.name] ?? null;
    const unchanged = before === after || (before !== null && after !== null &&
      normalizeSettingValue(entry, before) === normalizeSettingValue(entry, after));
    return unchanged ? [] : [{ name: entry.name, entry, before, after, before_present: before !== null,
      restart_pending: snapshot.profile.scope === 'gcs' && restartPending(snapshot, entry, after) }];
  });
}

function applyCheckedChanges(snapshot, updates) {
  const entries = { ...snapshot.profile.entries };
  for (const [name, value] of Object.entries(updates)) {
    const setting = snapshot.settings.find(item => item.name === name);
    if (!setting) continue;
    if (value === null) delete entries[name];
    else {
      const normalized = normalizeSettingValue(setting, value);
      if (normalized !== null) entries[name] = normalized;
    }
  }
  return entries;
}

function skipMessage(count) {
  return `${count} unsupported ${count === 1 ? 'setting' : 'settings'} skipped.`;
}

export default function ProjectSettingsPreset() {
  const [scope, setScope] = useState('node');
  return <ScopedProjectSettingsPreset key={scope} scope={scope} onScopeChange={setScope} />;
}

function ScopedProjectSettingsPreset({ scope, onScopeChange }) {
  const [snapshot, setSnapshot] = useState(null);
  const [draft, setDraft] = useState({});
  const [review, setReview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [reading, setReading] = useState(false);
  const [notice, setNotice] = useState(null);
  const [query, setQuery] = useState('');
  const [domain, setDomain] = useState('all');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const active = useRef(null);
  const importInput = useRef(null);

  const begin = () => {
    active.current?.abort();
    active.current = new AbortController();
    return active.current.signal;
  };

  const reload = useCallback(async (message = null, intent = null) => {
    const signal = begin();
    setReading(true);
    setBusy(true);
    setSnapshot(null);
    setReview(null);
    setDraft({});
    setNotice(message);
    try {
      const response = await getProjectSettingsPreset(signal, scope);
      if (signal.aborted) return;
      const data = validateSnapshot(response?.data, scope);
      setSnapshot(data);
      const sameTarget = intent && data.project_id === intent.baseline.project_id &&
        data.workspace_generation === intent.baseline.workspace_generation;
      setDraft(sameTarget ? applyCheckedChanges(data, intent.updates) : data.profile.entries);
    } catch {
      if (!signal.aborted) setNotice({ tone: 'danger', title: 'Project preset unavailable', detail: 'Refresh to load the current project.' });
    } finally {
      if (!signal.aborted) { setBusy(false); setReading(false); }
    }
  }, [scope]);

  useEffect(() => {
    reload();
    return () => active.current?.abort();
  }, [reload]);

  const changes = snapshot ? changesFrom(snapshot, draft) : [];
  const peerPathEntry = snapshot?.settings?.find(entry => entry.name === PEER_PATH_SETTING) || null;
  const browseableSettings = snapshot?.settings?.filter(entry =>
    entry.name !== PEER_PATH_SETTING && entry.ui_visibility !== 'hidden'
  ) || [];
  const dirty = changes.length > 0;
  const savedRestartPending = scope === 'gcs' && snapshot?.project_id && snapshot.settings.some(entry =>
    restartPending(snapshot, entry, snapshot.profile.entries[entry.name]));
  const startReview = (rows, skipped = 0, defaultsReference = null, retireKeys = []) => {
    const referenceChanged = defaultsReference && JSON.stringify(defaultsReference) !== JSON.stringify(snapshot.profile.defaults_reference);
    if (!rows.length && !referenceChanged && !retireKeys.length) {
      setNotice({ tone: 'info', title: 'No preset changes', detail: skipped ? skipMessage(skipped) : 'The profile matches the saved preset.' });
      return;
    }
    const invalid = rows.find(row => row.after !== null && normalizeSettingValue(row.entry, row.after) === null);
    if (invalid) {
      setNotice({ tone: 'danger', title: 'Check the proposed value', detail: invalid.entry.title });
      return;
    }
    setNotice(null);
    setReview({ baseline: snapshot, changes: rows, skipped, defaultsReference, referenceChanged, retireKeys, projectId: snapshot.project_id,
      projectName: snapshot.project_name, projectScope: scope });
  };

  const importFile = (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !snapshot?.project_id || busy || dirty || review) return;
    if (file.size > 1024 * 1024) { setNotice({tone: 'danger', title: 'Choose a profile up to 1 MiB'}); return; }
    const signal = begin();
    setBusy(true);
    const reader = new FileReader();
    reader.onload = () => {
      if (signal.aborted) return;
      try {
        // Older GCS exports use v1; review only keys this portable scope owns,
        // then save the normal v2 envelope. Installation settings stay separate.
        const entries = readEnvProfileEntries(String(reader.result || ''), scope, scope === 'gcs' ? [2, 1] : 1);
        const proposed = { ...snapshot.profile.entries };
        let skipped = 0;
        for (const [name, raw] of Object.entries(entries)) {
          const setting = snapshot.settings.find(item => item.name === name);
          if (!setting) {
            skipped += 1;
            continue;
          }
          const value = normalizeSettingValue(setting, raw);
          if (value === null) throw new Error(`Choose a supported value for ${setting.title}.`);
          proposed[name] = value;
        }
        startReview(changesFrom(snapshot, proposed), skipped, JSON.parse(reader.result).defaults_reference);
      } catch (error) {
        setNotice({ tone: 'danger', title: 'Profile import rejected', detail: error.message });
      } finally {
        setBusy(false);
      }
    };
    reader.onerror = () => {
      if (!signal.aborted) {
        setNotice({ tone: 'danger', title: 'Could not read the selected profile' });
        setBusy(false);
      }
    };
    reader.readAsText(file);
  };

  const confirm = async (updates) => {
    if (!review || busy || (!Object.keys(updates).length && !review.referenceChanged && !review.retireKeys?.length)) return;
    const baseline = review.baseline;
    const entries = applyCheckedChanges(baseline, updates);
    const known = new Set(baseline.settings.map(field => field.name));
    const writable = Object.fromEntries(Object.entries(entries).filter(([key]) => known.has(key)));
    const profile = profileFor(scope, writable, review.defaultsReference || baseline.profile.defaults_reference);
    const signal = begin();
    setBusy(true);
    try {
      const response = await saveProjectSettingsPreset({
        project_id: baseline.project_id, expected_generation: baseline.workspace_generation,
        expected_revision: baseline.revision, ...(review.retireKeys?.length && { retire_unverified: review.retireKeys }), profile,
      }, signal, scope);
      if (signal.aborted) return;
      const saved = validateSnapshot(response?.data, scope);
      if (saved.project_id !== baseline.project_id || saved.workspace_generation !== baseline.workspace_generation ||
          saved.revision <= baseline.revision || changesFrom(saved, entries).length ||
          Object.keys(entries).length !== Object.keys(saved.profile.entries).length) {
        throw new Error('Unconfirmed project preset save');
      }
      setSnapshot(saved);
      setDraft(saved.profile.entries);
      setReview(null);
      setNotice({ tone: 'success', title: 'Project preset saved', detail: saved.project_name || saved.project_id });
    } catch (error) {
      if (signal.aborted) return;
      if (error?.response?.status === 422) {
        setReview(null);
        const errors = error.response.data?.detail?.settings_errors;
        setNotice({ tone: 'danger', title: 'Check the proposed values',
          detail: Array.isArray(errors) && errors.every(item => typeof item === 'string')
            ? errors.join(' ') : 'Review the settings and try again.' });
      } else if (error?.response?.status === 409) {
        await reload({ tone: 'warning', title: 'Project or preset changed', detail: 'Review the current preset before saving again.' }, { baseline, updates });
      } else {
        await reload({ tone: 'warning', title: 'Preset save unconfirmed', detail: 'Check the reloaded project before trying again.' });
      }
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  };

  const exportFile = () => {
    downloadJson(`mds-project-${scope === 'gcs' ? 'ground-station' : 'aircraft'}-settings.json`, snapshot.profile);
    setNotice({ tone: 'success', title: 'Project preset exported', detail: snapshot.project_name || snapshot.project_id });
  };

  return (
    <section aria-label="Project settings preset" className="environments-page__preset">
      <header className="environments-page__toolbar">
        <h2>Project preset</h2>
        {snapshot?.project_id && <span className="environments-page__preset-name" title={snapshot.project_id}>{snapshot.project_name || snapshot.project_id}</span>}
        <div className="environments-page__actions" role="group" aria-label="Project preset actions">
          <ActionIconButton label="Refresh project preset" title="Refresh project preset" icon={<FaSyncAlt />} phase={reading ? 'checking' : 'idle'}
            checkingLabel="Reading preset…" onClick={() => reload()} disabled={busy || dirty || !!review} />
          <ActionIconButton label="Import project preset" icon={<FaUpload />} onClick={() => importInput.current?.click()} disabled={!snapshot?.project_id || busy || dirty || !!review || !!snapshot.unverified_keys?.length}>Import</ActionIconButton>
          <ActionIconButton label="Export saved project preset" icon={<FaDownload />} onClick={exportFile} disabled={!snapshot?.project_id || busy || dirty || !!review || !!snapshot.unverified_keys?.length}>Export</ActionIconButton>
        </div>
      </header>
      <div className="environments-page__scope-tabs" role="group" aria-label="Project preset scope">
        {Object.entries(preferenceLabel).map(([choice, label]) => (
          <button key={choice} type="button" aria-pressed={scope === choice} disabled={busy || dirty || !!review}
            onClick={() => onScopeChange(choice)}>{label}</button>
        ))}
      </div>
      <input ref={importInput} className="environments-page__file-input" aria-label="Import project preset file"
        type="file" accept=".json,application/json" onChange={importFile} />
      {notice && <OperatorNotice tone={notice.tone} title={notice.title}>{notice.detail}</OperatorNotice>}
      {savedRestartPending && <OperatorNotice tone="warning" title="Restart GCS">
        Use Restart GCS from Ground station settings to load the saved preferences.
      </OperatorNotice>}
      {busy && !snapshot && <p role="status">Loading project preset…</p>}
      {snapshot && !snapshot.project_id && <p>Set up or restore this station in <Link to="/mission-config">Mission Config</Link> to save a preset.</p>}
      {snapshot?.project_id && (
        <form onSubmit={event => { event.preventDefault(); if (!busy && dirty) startReview(changes); }}>
          {scope === 'node' && peerPathEntry && <section className="environments-page__policy" aria-label="LAN and VPN peer path policy">
            <header>
              <div>
                <h3>LAN / VPN peer path</h3>
                <span>Fleet-wide Smart Swarm setting</span>
              </div>
              <strong>One control</strong>
            </header>
            <p>Use a verified LAN path when it is better than VPN. MDS keeps VPN as the fallback.</p>
            <SettingField entry={peerPathEntry} label="Path selection" value={draft[peerPathEntry.name] ?? null}
              inherit disabled={busy || !!snapshot.unverified_keys?.length}
              onChange={value => {
                setDraft(previous => {
                  const next = { ...previous };
                  if (value === null) delete next[peerPathEntry.name];
                  else next[peerPathEntry.name] = value;
                  return next;
                });
                setNotice(null);
              }} />
            <small>Address approval is handled per aircraft under Fleet Ops → Manage addresses.</small>
          </section>}
          <section className="environments-page__toolbar" aria-label="Project settings filters">
            <label className="environments-page__search">
              <FaSearch aria-hidden="true" />
              <input aria-label="Search project settings" placeholder="Find a setting" value={query}
                disabled={busy} onChange={event => setQuery(event.target.value)} />
            </label>
            <select aria-label="Project settings group" value={domain} disabled={busy} onChange={event => setDomain(event.target.value)}>
              <option value="all">All groups</option>
              {Object.entries(groupSettings(browseableSettings)).map(([key, entries]) => (
                <option key={key} value={key}>{groupLabel(entries[0])}</option>
              ))}
            </select>
            <button type="button" className="operator-button operator-button--ghost" aria-pressed={showAdvanced}
              disabled={busy} onClick={() => setShowAdvanced(current => !current)}>
              Advanced{snapshot?.settings?.filter(entry => entry.ui_visibility === 'advanced').length
                ? ` (${snapshot.settings.filter(entry => entry.ui_visibility === 'advanced').length})` : ''}
            </button>
          </section>
          {!filterSettings(browseableSettings, query, showAdvanced, domain).length &&
            <EmptyState icon={<FaSearch />} title="No matching settings" detail="Try another group, search or Advanced." />}
          {Object.entries(groupSettings(filterSettings(browseableSettings, query, showAdvanced, domain))).map(([domain, entries]) => (
            <section key={domain} aria-label={groupLabel(entries[0])} className="environments-page__preset-group">
              <h3>{groupLabel(entries[0])}</h3>
              {entries.map(entry => (
                <div className="environments-page__preset-field" key={entry.name}>
                  <SettingField entry={entry} value={draft[entry.name] ?? null} inherit disabled={busy || !!snapshot.unverified_keys?.length}
                    onChange={value => {
                      setDraft(previous => {
                        const next = { ...previous };
                        if (value === null) delete next[entry.name];
                        else next[entry.name] = value;
                        return next;
                      });
                      setNotice(null);
                    }} />
                  {scope === 'gcs' && <small>{runningLabel(snapshot, entry)}</small>}
                </div>
              ))}
            </section>
          ))}
          {dirty && <div className="environments-page__actions environments-page__preset-edit-actions">
            <button type="button" className="operator-button operator-button--ghost" disabled={busy} onClick={() => setDraft(snapshot.profile.entries)}>Discard edits</button>
            <button type="submit" className="operator-button operator-button--primary" disabled={busy}>Review changes</button>
          </div>}
        </form>
      )}
      {snapshot && Object.keys(snapshot.profile.entries).some(key => !snapshot.settings.some(field => field.name === key)) &&
        <details><summary>Retained inactive settings</summary><ul>{Object.keys(snapshot.profile.entries).filter(key =>
          !snapshot.settings.some(field => field.name === key)).map(key => <li key={key}>{key}</li>)}</ul></details>}
      {snapshot?.unverified_keys?.length > 0 && <p role="status">Unverified historical settings · {snapshot.unverified_keys.join(', ')}.
        Values are withheld. The previous revision is retained. <button type="button" className="operator-button" disabled={busy || dirty || !!review}
          onClick={() => startReview([], 0, null, snapshot.unverified_keys)}>Review retirement</button></p>}
      {review && <SettingsReview plan={review} busy={busy} onConfirm={confirm} onClose={() => setReview(null)} />}
    </section>
  );
}
