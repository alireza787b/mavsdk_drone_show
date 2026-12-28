import { ActionButton } from './ui/ActionButton';
import React, { useRef, useState } from 'react';
import { MdFileUpload, MdFolderOpen } from 'react-icons/md';
import { importCustomShowResponse, importShowResponse } from '../services/gcsApiService';
import { extractApiErrorMessage } from '../services/apiError';

const formats = {
  skybrush: { accept: '.zip,application/zip', suffix: '.zip', input: 'Skybrush show ZIP',
    choose: 'Choose show ZIP', invalid: 'Choose a Skybrush ZIP containing show CSV files.',
    item: 'show', fileType: 'ZIP', stationSave: 'Import show', submit: importShowResponse },
  custom: { accept: '.csv,text/csv', suffix: '.csv', input: 'CSV file',
    choose: 'Choose CSV', invalid: 'Choose a CSV file.',
    item: 'path', fileType: 'CSV', stationSave: 'Validate & load', submit: importCustomShowResponse },
};

export default function ImportSection({ workspace, format = 'skybrush', onRefresh, children }) {
  const picker = useRef(null);
  const [selection, setSelection] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const spec = formats[format];
  const project = workspace.source === 'project';
  const loaded = format === 'custom' ? workspace.exists : workspace.package.available;
  const revision = workspace.show_revision ?? 0;
  const target = JSON.stringify([workspace.source, workspace.project_id, workspace.workspace_generation,
    revision, project ? null : workspace.sha256 || workspace.plots?.revision]);
  const changed = selection && selection.target !== target;

  function choose(event) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    const valid = file.name.toLowerCase().endsWith(spec.suffix) && file.size > 0;
    setSelection(valid ? { file, target } : null);
    setMessage(valid ? '' : spec.invalid);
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
      const { data } = await spec.submit(body, { params: { view: 'design' }, timeout: 0 });
      if (data?.success !== true || (project && (data.project_id !== workspace.project_id ||
          data.workspace_generation !== workspace.workspace_generation || !Number.isSafeInteger(data.show_revision) ||
          data.show_revision <= revision || data.operational_adoption !== false))) {
        throw new Error('Unconfirmed save');
      }
      setSelection(null);
      setMessage([project ? 'Saved to project.' : 'Imported to station.', ...(data.warnings || [])].join(' '));
      onRefresh();
    } catch (error) {
      const status = error.response?.status;
      if (!status || status >= 500 || [409, 428].includes(status)) {
        setSelection(null);
        setMessage(status === 409 || status === 428 ? `The current ${spec.item} changed. Choose the ${spec.fileType} again.`
          : `Save unconfirmed. Check the ${spec.item} before choosing the ${spec.fileType} again.`);
        onRefresh();
      } else {
        setMessage(await extractApiErrorMessage(error, `Could not import this ${spec.item}.`));
      }
    } finally {
      setBusy(false);
    }
  }

  const saveLabel = loaded && (project || format === 'skybrush') ? `Replace ${spec.item}`
    : project ? `Save ${spec.item}` : spec.stationSave;
  return <div className="show-design__import">
    <input ref={picker} type="file" accept={spec.accept} aria-label={spec.input} hidden onChange={choose} />
    <div className="show-design__actions">
      <button type="button" className={selection || loaded ? 'operator-button' : 'operator-button operator-button--primary'}
        disabled={busy} onClick={() => picker.current?.click()}><MdFolderOpen aria-hidden="true" />{spec.choose}</button>
      {selection ? <>
        <span className="show-design__filename">{selection.file.name}</span>
        <ActionButton phase={busy ? 'pending' : 'idle'} pendingLabel="Processing…" type="button" className="operator-button operator-button--primary" disabled={busy || changed} onClick={save}>
          <MdFileUpload aria-hidden="true" />{saveLabel}
        </ActionButton>
      </> : children}
    </div>
    {busy && <progress className="operator-progress" aria-label={`Processing ${spec.item}`} />}
    {(message || changed) && <p role="status">{changed ? `The current ${spec.item} changed. Choose the ${spec.fileType} again.` : message}</p>}
  </div>;
}
