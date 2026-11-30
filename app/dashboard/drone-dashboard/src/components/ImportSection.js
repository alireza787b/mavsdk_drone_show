import React, { useRef, useState } from 'react';
import { MdFileUpload, MdFolderOpen } from 'react-icons/md';
import { importShowResponse } from '../services/gcsApiService';
import { extractApiErrorMessage } from '../services/apiError';

export default function ImportSection({ workspace, onRefresh }) {
  const picker = useRef(null);
  const [selection, setSelection] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const project = workspace.source === 'project';
  const revision = workspace.show_revision ?? 0;
  const target = JSON.stringify([workspace.source, workspace.project_id, workspace.workspace_generation,
    revision, workspace.source === 'station' ? workspace.plots?.revision : null]);
  const changed = selection && selection.target !== target;

  function choose(event) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    const valid = /\.zip$/i.test(file.name) && file.size > 0;
    setSelection(valid ? { file, target } : null);
    setMessage(valid ? '' : 'Choose a Skybrush ZIP containing show CSV files.');
  }

  async function save() {
    if (!selection || changed || busy) return;
    const body = new FormData();
    body.append('file', selection.file);
    if (project) {
      body.append('project_id', workspace.project_id);
      body.append('expected_workspace_generation', workspace.workspace_generation);
      body.append('expected_revision', revision);
    }
    setBusy(true);
    setMessage('');
    try {
      const response = await importShowResponse(body, { params: { view: 'design' }, timeout: 0 });
      const saved = response.data;
      if (saved?.success !== true || (project && (saved.project_id !== workspace.project_id ||
          saved.workspace_generation !== workspace.workspace_generation || !Number.isSafeInteger(saved.show_revision) || saved.show_revision <= revision ||
          saved.operational_adoption !== false))) throw new Error('Could not confirm the saved show.');
      setSelection(null);
      setMessage([project ? 'Saved to project.' : 'Imported to station.', ...(response.data.warnings || [])].join(' '));
      onRefresh();
    } catch (error) {
      if (!error.response || [409, 503].includes(error.response.status)) {
        setSelection(null);
        setMessage(error.response?.status === 409 ? 'The show or project changed. Review it before choosing the ZIP again.'
          : 'Save unconfirmed. Check the show before choosing the ZIP again.');
        onRefresh();
      } else {
        setMessage(await extractApiErrorMessage(error, 'Could not import this show.'));
      }
    } finally {
      setBusy(false);
    }
  }

  return <div className="show-design__import">
    <input ref={picker} type="file" accept=".zip,application/zip" aria-label="Skybrush show ZIP" hidden onChange={choose} />
    <div className="show-design__actions">
      <button type="button" className={selection || workspace.package.available ? 'operator-button' : 'operator-button operator-button--primary'}
        disabled={busy} onClick={() => picker.current?.click()}><MdFolderOpen aria-hidden="true" /> Choose show ZIP</button>
      {selection && <>
        <span className="show-design__filename">{selection.file.name}</span>
        <button type="button" className="operator-button operator-button--primary" disabled={busy || changed} onClick={save}>
          <MdFileUpload aria-hidden="true" />{busy ? 'Processing…' : workspace.package.available ? 'Replace show' : project ? 'Save show' : 'Import show'}
        </button>
      </>}
    </div>
    {(message || changed) && <p role="status">{changed ? 'The current show changed. Choose the ZIP again.' : message}</p>}
  </div>;
}
