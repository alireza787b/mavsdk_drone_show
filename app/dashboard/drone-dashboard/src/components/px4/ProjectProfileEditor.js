import React, { useEffect, useRef, useState } from 'react';
import { ConfirmDialog } from '../ui';
import { getProjectParameterProfile, listProjectParameterProfiles, saveProjectParameterProfile } from '../../services/gcsApiService';
import { importQgcParameterFile } from '../../services/px4ParamsApiService';
import { parameterError } from '../../features/px4-parameters/useParameterWorkspace';
import { parseParameterValue, parameterKey } from '../../utilities/px4ParameterValues';
import { checkProfileDetail, profileIdPattern, readMdsParameterProfile } from '../../utilities/px4ParameterProfiles';
import { ProfileDetails, ProfileValues } from './ProjectProfileDetails';

const emptyProfile = { profile_id: '', name: '', description: '', tags: [], recommended_scope: 'fleet', entries: [] };
const emptyEntry = { name: '', value: '', value_type: 'float' };
const generatedId = name => name.trim().toLowerCase().replace(/[^a-z0-9_.-]+/g, '-').replace(/^[^a-z0-9]+|-+$/g, '').slice(0, 80);

function updateEntry(entries, input, index) {
  const name = input.name.trim().toUpperCase();
  if (!/^[A-Z0-9_]{1,16}$/.test(name)) throw new Error('Enter a parameter name with 1–16 letters, numbers or underscores.');
  const entry = { ...entries[index], component_id: entries[index]?.component_id ?? 1, name, value_type: input.value_type, value: parseParameterValue(input.value, input.value_type) };
  if (entries.some((item, position) => position !== index && parameterKey(item) === parameterKey(entry))) throw new Error('This parameter is already in the profile.');
  return index === null ? [...entries, entry] : entries.map((item, position) => position === index ? entry : item);
}

export default function ProjectProfileEditor({ workspace, original, seed, onClose, onSaved }) {
  const [draft, setDraft] = useState(original?.profile || seed || emptyProfile);
  const [entry, setEntry] = useState(emptyEntry), [manual, setManual] = useState(!original && !seed);
  const [error, setError] = useState(''), [busy, setBusy] = useState(false), [conflict, setConflict] = useState(null);
  const [editIndex, setEditIndex] = useState(null);
  const [fileNote, setFileNote] = useState(''), [stale, setStale] = useState(false);
  const active = useRef(true), lock = useRef(false), nameInput = useRef(null), fileInput = useRef(null);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);
  const update = (key, value) => setDraft(previous => ({ ...previous, [key]: value }));

  const importFile = async event => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || lock.current) return;
    lock.current = true; setBusy(true); setError(''); setFileNote('');
    try {
      // Allow indented MDS exports of a compact, one-MiB project payload to round-trip.
      const json = /\.json$/i.test(file.name);
      const limitMiB = json ? 2 : 1;
      if (file.size > limitMiB * 1024 * 1024) throw new Error(`Choose a file up to ${limitMiB} MiB.`);
      const content = await file.text();
      if (!active.current) return;
      let next, note;
      if (json) {
        next = readMdsParameterProfile(JSON.parse(content));
        if (original && next.profile_id !== original.profile.profile_id) throw new Error('Choose a file with this profile ID, or import it through New profile.');
        note = file.name;
      } else {
        const { data } = await importQgcParameterFile(content);
        if (!data?.entries?.length) throw new Error('The QGC file has no supported parameter values.');
        next = { ...draft, name: draft.name || file.name.replace(/\.[^.]+$/, ''), entries: data.entries };
        note = `${file.name} · ${data.entries.length} values imported${data.skipped_count ? ` · ${data.skipped_count} rows skipped` : ''}. QGC files carry values only.`;
      }
      if (active.current) { setDraft(next); setEditIndex(null); setEntry(emptyEntry); setManual(false); setFileNote(note); }
    } catch (failure) { if (active.current) setError(parameterError(failure)); }
    finally { lock.current = false; if (active.current) setBusy(false); }
  };

  const reviewReplacement = async profile => {
    const { data } = await getProjectParameterProfile(profile.profile_id);
    if (!active.current) return;
    if (data?.project_id !== workspace.project_id || data?.workspace_generation !== workspace.workspace_generation) {
      setStale(true);
      throw new Error('The saved project changed. Close this editor and refresh the library.');
    }
    const current = checkProfileDetail(data, workspace, profile.profile_id);
    setConflict({ current, incoming: profile }); setError('');
  };
  const save = async () => {
    if (lock.current || stale) return;
    lock.current = true; setBusy(true); setError('');
    try {
      const profile = conflict?.incoming || { ...draft, tags: draft.tags.map(tag => tag.trim()).filter(Boolean), name: draft.name.trim(), profile_id: draft.profile_id || generatedId(draft.name),
        entries: manual && (editIndex !== null || entry.name || entry.value) ? updateEntry(draft.entries, entry, editIndex) : draft.entries };
      if (!profile.name) throw new Error('Enter a profile name.');
      if (!profileIdPattern.test(profile.profile_id)) throw new Error('Enter a profile ID starting with a lowercase letter or number in Profile details.');
      if (!profile.entries.length) throw new Error('Enter a parameter value or import a parameter file.');
      if (!original && !conflict && workspace.profiles.some(row => row.profile_id === profile.profile_id)) {
        await reviewReplacement(profile);
        return;
      }
      const revision = conflict?.current.revision ?? original?.revision ?? 0;
      let response;
      try {
        response = await saveProjectParameterProfile(profile.profile_id, { project_id: workspace.project_id,
          expected_generation: workspace.workspace_generation, expected_revision: revision, profile });
      } catch (failure) {
        if (failure?.response?.status !== 409) throw failure;
        if (active.current) {
          setConflict(null);
          // A changed project can have no profile at this ID. Re-read its identity before offering replacement.
          const { data } = await listProjectParameterProfiles();
          if (!active.current) return;
          if (data.project_id !== workspace.project_id || data.workspace_generation !== workspace.workspace_generation) {
            setStale(true);
            throw new Error('The saved project changed. Close this editor and refresh the library.');
          }
          await reviewReplacement(profile);
        }
        return;
      }
      const saved = checkProfileDetail(response.data, workspace, profile.profile_id);
      if (saved.revision < revision) throw new Error('Save unconfirmed. Refresh the library to check the saved revision.');
      if (active.current) onSaved(saved);
    } catch (failure) {
      const detail = failure?.response?.data?.detail;
      if (active.current) setError(Array.isArray(detail) ? detail.map(issue => issue.msg).join(' ') : parameterError(failure));
    } finally { lock.current = false; if (active.current) setBusy(false); }
  };
  const append = () => {
    try { update('entries', updateEntry(draft.entries, entry, editIndex)); setEditIndex(null); setEntry(emptyEntry); setManual(false); setError(''); }
    catch (failure) { setError(failure.message); }
  };
  const editRow = index => {
    const row = draft.entries[index];
    setEditIndex(index); setEntry({ ...row, value: String(row.value) }); setManual(true); setError('');
  };
  const title = conflict ? 'Review profile replacement' : original ? 'Edit profile' : 'New profile';
  return <ConfirmDialog appearance="console" size="wide" open title={title} cancelLabel="Cancel"
    confirmLabel={conflict ? 'Replace profile' : 'Save profile'} busy={busy} confirmDisabled={stale}
    initialFocusRef={nameInput} onConfirm={save} onCancel={onClose}
    message={<div className="px4-profile-editor">
      {conflict ? <><p>A profile with ID <code>{conflict.incoming.profile_id}</code> is already saved.</p>
        <div className="px4-replacement"><section><h3>Saved · revision {conflict.current.revision}</h3><strong>{conflict.current.profile.name}</strong><ProfileDetails profile={conflict.current.profile} /></section>
          <section><h3>Replacement</h3><strong>{conflict.incoming.name}</strong><ProfileDetails profile={conflict.incoming} /></section></div>
        <button type="button" className="operator-button operator-button--ghost" disabled={busy} onClick={() => setConflict(null)}>Back to editing</button>
      </> : <fieldset disabled={busy || stale}>
        <label>Profile name<input ref={nameInput} value={draft.name} maxLength={160} onChange={event => update('name', event.target.value)} /></label>
        <div className="px4-file-picker"><button type="button" className="operator-button operator-button--ghost" onClick={() => fileInput.current?.click()}>Import parameter file</button>
          <span className="px4-muted">MDS JSON or QGC .params</span></div>
        <input hidden ref={fileInput} type="file" aria-label="Import parameter file" accept=".json,.params,.txt,.tsv,.csv" onChange={importFile} />
        {fileNote && <p role="status">{fileNote}</p>}
        {!!draft.entries.length && <ProfileValues profile={draft} editingRow={manual && (editIndex !== null || Boolean(entry.name || entry.value))}
          onEdit={editRow} onRemove={index => update('entries', draft.entries.filter((_, position) => position !== index))} />}
        {manual ? <div className="px4-entry-form"><label>Parameter name<input value={entry.name} maxLength={16} onChange={event => setEntry({ ...entry, name: event.target.value })} /></label>
          <label>Type<select value={entry.value_type} disabled={editIndex !== null && draft.entries[editIndex]?.expected_current_value != null} onChange={event => setEntry({ ...entry, value_type: event.target.value })}>
            <option value="float">Float</option><option value="int">Integer</option><option value="custom">Text</option></select></label>
          <label>Value<input value={entry.value} onChange={event => setEntry({ ...entry, value: event.target.value })} /></label>
          <button type="button" className="operator-button operator-button--ghost" onClick={append}>{editIndex !== null ? 'Update parameter' : 'Add parameter'}</button>
          {editIndex !== null && <button type="button" className="operator-button operator-button--ghost" onClick={() => { setEditIndex(null); setEntry(emptyEntry); setManual(false); }}>Cancel row edit</button>}</div>
          : <button type="button" className="operator-button operator-button--ghost" onClick={() => setManual(true)}>Add parameter</button>}
        <details className="px4-details px4-profile-metadata"><summary>Profile details</summary>
          <label>Description<textarea value={draft.description || ''} maxLength={4096} onChange={event => update('description', event.target.value)} /></label>
          <label>Compatibility notes<input value={draft.compatibility || ''} maxLength={512} onChange={event => update('compatibility', event.target.value)} /></label>
          <label>Recommended scope<select value={draft.recommended_scope} onChange={event => update('recommended_scope', event.target.value)}>
            <option value="single">Single aircraft</option><option value="selected">Selected aircraft</option><option value="cluster">Cluster</option><option value="fleet">Fleet</option></select></label>
          <label>Tags (one per line)<textarea value={draft.tags.join('\n')} onChange={event => update('tags', event.target.value.split('\n'))} /></label>
          <label>Profile ID<input value={draft.profile_id} placeholder={generatedId(draft.name)} disabled={!!original} maxLength={80} onChange={event => update('profile_id', event.target.value)} /></label>
        </details>
      </fieldset>}
      {error && <p className="px4-inline-warning" role="alert">{error}</p>}
    </div>} />;
}
