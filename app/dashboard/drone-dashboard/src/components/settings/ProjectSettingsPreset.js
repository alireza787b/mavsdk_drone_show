import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { FaDownload, FaSyncAlt, FaUpload } from 'react-icons/fa';
import { getProjectSettingsPreset, saveProjectSettingsPreset } from '../../services/gcsApiService';
import { downloadJson, readEnvProfileEntries } from '../../utilities/environmentProfile';
import { ActionIconButton, OperatorNotice } from '../ui';
import { groupLabel, groupSettings, normalizeSettingValue } from '../../utilities/environmentSettings';
import SettingField from './SettingField';
import SettingsReview from './SettingsReview';

function validateSnapshot(data) {
  const profile = data?.profile;
  if (!data || (data.project_id !== null && (typeof data.project_id !== 'string' || !data.project_id)) ||
      !Number.isSafeInteger(data.workspace_generation) || data.workspace_generation < 0 ||
      !Number.isSafeInteger(data.revision) || data.revision < 0 || !Array.isArray(data.settings) ||
      profile?.kind !== 'mds-env-profile' || profile.scope !== 'node' || profile.version !== 1 ||
      !profile.entries || typeof profile.entries !== 'object' || Array.isArray(profile.entries) ||
      !data.settings.every(entry => typeof entry?.name === 'string' && typeof entry.title === 'string' &&
        typeof entry.value_type === 'string' && Array.isArray(entry.allowed_values) &&
        entry.allowed_values.every(value => typeof value === 'string')) ||
      !Object.entries(profile.entries).every(([key, value]) => data.settings.some(entry =>
        entry.name === key && typeof value === 'string' && normalizeSettingValue(entry, value) !== null))) {
    throw new Error('Invalid project preset response');
  }
  return data;
}

function changesFrom(snapshot, proposed) {
  const saved = snapshot.profile.entries;
  return snapshot.settings.flatMap(entry => {
    const before = saved[entry.name] ?? null;
    const after = proposed[entry.name] ?? null;
    const unchanged = before === after || (before !== null && after !== null &&
      normalizeSettingValue(entry, before) === normalizeSettingValue(entry, after));
    return unchanged ? [] : [{ name: entry.name, entry, before, after, before_present: before !== null }];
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
  const [snapshot, setSnapshot] = useState(null);
  const [draft, setDraft] = useState({});
  const [review, setReview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const active = useRef(null);
  const importInput = useRef(null);

  const begin = () => {
    active.current?.abort();
    active.current = new AbortController();
    return active.current.signal;
  };

  const reload = useCallback(async (message = null, intent = null) => {
    const signal = begin();
    setBusy(true);
    setSnapshot(null);
    setReview(null);
    setDraft({});
    setNotice(message);
    try {
      const response = await getProjectSettingsPreset(signal);
      if (signal.aborted) return;
      const data = validateSnapshot(response?.data);
      setSnapshot(data);
      const sameTarget = intent && data.project_id === intent.baseline.project_id &&
        data.workspace_generation === intent.baseline.workspace_generation;
      setDraft(sameTarget ? applyCheckedChanges(data, intent.updates) : data.profile.entries);
    } catch {
      if (!signal.aborted) setNotice({ tone: 'danger', title: 'Project preset unavailable', detail: 'Refresh to load the current project.' });
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }, []);

  useEffect(() => {
    reload();
    return () => active.current?.abort();
  }, [reload]);

  const changes = snapshot ? changesFrom(snapshot, draft) : [];
  const dirty = changes.length > 0;
  const startReview = (rows, skipped = 0) => {
    if (!rows.length) {
      setNotice({ tone: 'info', title: 'No preset changes', detail: skipped ? skipMessage(skipped) : 'The profile matches the saved preset.' });
      return;
    }
    const invalid = rows.find(row => row.after !== null && normalizeSettingValue(row.entry, row.after) === null);
    if (invalid) {
      setNotice({ tone: 'danger', title: 'Check the proposed value', detail: invalid.entry.title });
      return;
    }
    setNotice(null);
    setReview({ baseline: snapshot, changes: rows, skipped, projectId: snapshot.project_id, projectName: snapshot.project_name });
  };

  const importFile = (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !snapshot?.project_id || busy || dirty) return;
    const signal = begin();
    setBusy(true);
    const reader = new FileReader();
    reader.onload = () => {
      if (signal.aborted) return;
      try {
        const entries = readEnvProfileEntries(String(reader.result || ''), 'node');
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
        startReview(changesFrom(snapshot, proposed), skipped);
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
    if (!review || busy || !Object.keys(updates).length) return;
    const baseline = review.baseline;
    const entries = applyCheckedChanges(baseline, updates);
    const profile = { kind: 'mds-env-profile', version: 1, scope: 'node', entries };
    const signal = begin();
    setBusy(true);
    try {
      const response = await saveProjectSettingsPreset({
        project_id: baseline.project_id, expected_generation: baseline.workspace_generation,
        expected_revision: baseline.revision, profile,
      }, signal);
      if (signal.aborted) return;
      const saved = validateSnapshot(response?.data);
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
      if (error?.response?.status === 409) {
        await reload({ tone: 'warning', title: 'Project or preset changed', detail: 'Review the current preset before saving again.' }, { baseline, updates });
      } else {
        await reload({ tone: 'warning', title: 'Preset save unconfirmed', detail: 'Check the reloaded project before trying again.' });
      }
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  };

  const exportFile = () => {
    downloadJson('mds-project-settings-preset.json', snapshot.profile);
    setNotice({ tone: 'success', title: 'Project preset exported', detail: snapshot.project_name || snapshot.project_id });
  };

  return (
    <section aria-label="Project settings preset" className="environments-page__preset">
      <header className="environments-page__toolbar">
        <h2>Project preset</h2>
        {snapshot?.project_id && <span className="environments-page__preset-name" title={snapshot.project_id}>{snapshot.project_name || snapshot.project_id}</span>}
        <div className="environments-page__actions" role="group" aria-label="Project preset actions">
          <ActionIconButton label="Refresh project preset" title="Refresh project preset" icon={<FaSyncAlt />} onClick={() => reload()} disabled={busy || dirty} />
          <ActionIconButton label="Import project preset" icon={<FaUpload />} onClick={() => importInput.current?.click()} disabled={!snapshot?.project_id || busy || dirty}>Import</ActionIconButton>
          <ActionIconButton label="Export saved project preset" icon={<FaDownload />} onClick={exportFile} disabled={!snapshot?.project_id || busy || dirty}>Export</ActionIconButton>
        </div>
      </header>
      <input ref={importInput} className="environments-page__file-input" aria-label="Import project preset file"
        type="file" accept=".json,application/json" onChange={importFile} />
      {notice && <OperatorNotice tone={notice.tone} title={notice.title}>{notice.detail}</OperatorNotice>}
      {busy && !snapshot && <p role="status">Loading project preset…</p>}
      {snapshot && !snapshot.project_id && <p>Set up or restore this station in <Link to="/mission-config">Mission Config</Link> to save a preset.</p>}
      {snapshot?.project_id && (
        <form onSubmit={event => { event.preventDefault(); if (!busy && dirty) startReview(changes); }}>
          {Object.entries(groupSettings(snapshot.settings)).map(([domain, entries]) => (
            <section key={domain} aria-label={groupLabel(entries[0])} className="environments-page__preset-group">
              <h3>{groupLabel(entries[0])}</h3>
              {entries.map(entry => (
                <SettingField key={entry.name} entry={entry} value={draft[entry.name] ?? null} inherit disabled={busy}
                  onChange={value => {
                    setDraft(previous => {
                      const next = { ...previous };
                      if (value === null) delete next[entry.name];
                      else next[entry.name] = value;
                      return next;
                    });
                    setNotice(null);
                  }} />
              ))}
            </section>
          ))}
          {dirty && <div className="environments-page__actions">
            <button type="button" className="operator-button operator-button--ghost" disabled={busy} onClick={() => setDraft(snapshot.profile.entries)}>Discard edits</button>
            <button type="submit" className="operator-button operator-button--primary" disabled={busy}>Review changes</button>
          </div>}
        </form>
      )}
      {review && <SettingsReview plan={review} busy={busy} onConfirm={confirm} onClose={() => setReview(null)} />}
    </section>
  );
}
