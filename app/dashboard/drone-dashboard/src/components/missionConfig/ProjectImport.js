import React, { useEffect, useRef, useState } from 'react';
import { FaFileImport } from 'react-icons/fa';
import { getProjectImport, importProjectCopy } from '../../services/gcsApiService';
import { browserUuid } from '../../utilities/browserUuid';

const MAX_FILE_BYTES = 16 * 1024 * 1024;

export default function ProjectImport({ onSaved, openSample, sampleBusy }) {
  const picker = useRef(null);
  const busy = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const [job, setJob] = useState(null);
  const [status, setStatus] = useState({ phase: 'idle', message: '' });

  const saved = (data, id) => {
    const project = data?.project;
    if (project?.project_id !== id || typeof project.name !== 'string' || data.operational_adoption !== false) {
      throw new Error('Missing saved copy receipt');
    }
    setJob(null);
    setStatus({ phase: 'idle', message: `Saved copy: ${project.name}` });
    onSaved(project);
  };

  const choose = (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    if (!/\.zip$/i.test(file.name) || !file.size) {
      setStatus({ phase: 'idle', message: 'Choose an exported MDS project ZIP.' });
    } else if (file.size > MAX_FILE_BYTES) {
      setStatus({ phase: 'idle', message: 'File is too large. Choose a project ZIP under 16 MB.' });
    } else {
      try {
        setJob({ file, id: browserUuid() });
        setStatus({ phase: 'review', message: '' });
      } catch {
        setStatus({ phase: 'idle', message: 'Could not prepare the import. Reload and try again.' });
      }
    }
  };

  const submit = async (checkOnly = false) => {
    if (!job || busy.current) return;
    busy.current = true;
    setStatus({ phase: 'busy', message: checkOnly ? 'Checking saved projects…' : 'Saving project copy…' });
    try {
      const { data } = checkOnly ? await getProjectImport(job.id) : await importProjectCopy(job.id, job.file);
      if (mounted.current) saved(data, job.id);
    } catch (error) {
      if (!mounted.current) return;
      const code = error?.response?.status;
      if (code === 401 || code === 403) {
        setJob(null);
        setStatus({ phase: 'idle', message: 'Project import is unavailable for this session.' });
      } else if (!checkOnly && [413, 415, 422, 409].includes(code)) {
        setJob(null);
        setStatus({ phase: 'idle', message: code === 413 ? 'File is too large. Choose a smaller project ZIP.'
          : code === 409 ? 'This import is already in use. Choose the file again.'
            : 'Could not read this project. Choose an exported MDS project ZIP.' });
      } else if ((checkOnly && code === 404) || code === 429) {
        setStatus({ phase: 'retry', message: code === 429 ? 'Imports are busy. Try again shortly.'
          : 'No saved copy found yet. You can try again.' });
      } else {
        setStatus({ phase: 'check', message: 'Could not confirm the import. Check for the saved copy.' });
      }
    } finally {
      busy.current = false;
    }
  };

  return (
    <div className="saved-projects__import">
      <input ref={picker} type="file" accept=".zip,application/zip" aria-label="Project ZIP" hidden onChange={choose} />
      {status.phase === 'idle' && openSample}
      {job && ['review', 'retry'].includes(status.phase) ? (
        <div className="saved-projects__import-actions">
          <span className="saved-projects__filename">{job.file.name}</span>
          <button type="button" className="operator-button operator-button--primary" onClick={() => submit()}>
            {status.phase === 'retry' ? 'Try again' : 'Save copy'}
          </button>
          <button type="button" className="operator-button operator-button--ghost" onClick={() => {
            setJob(null);
            setStatus({ phase: 'idle', message: '' });
          }}>Cancel</button>
        </div>
      ) : status.phase === 'check' ? (
        <button type="button" className="operator-button operator-button--ghost" onClick={() => submit(true)}>Check import</button>
      ) : status.phase !== 'busy' ? (
        <button type="button" className="operator-button operator-button--ghost" disabled={sampleBusy} onClick={() => picker.current?.click()}>
          <FaFileImport aria-hidden="true" /> Import project
        </button>
      ) : null}
      {status.message ? <p className="saved-projects__state" role="status">{status.message}</p> : null}
    </div>
  );
}
