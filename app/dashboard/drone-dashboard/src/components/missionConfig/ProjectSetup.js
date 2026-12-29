import { ActionButton } from '../ui/ActionButton';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'react-toastify';
import { FaFileImport, FaSatelliteDish } from 'react-icons/fa';
import {
  buildGcsUrl,
  getCurrentProject,
  PROJECT_TRANSFER_LIMIT_MIB,
  getProjectImport,
  getSavedConfiguration,
  selectCurrentProject,
} from '../../services/gcsApiService';
import { ConfirmDialog } from '../ui';
import ProjectImport from './ProjectImport';
import ProjectAircraftEditor from './ProjectAircraftEditor';
import StationFilesPreview from './StationFilesPreview';
import '../../styles/ProjectSetup.css';

function checkedWorkspace(response, mode) {
  const data = response?.data;
  const valid = item => item && typeof item.name === 'string' && typeof item.project_id === 'string';
  if (
    data?.mode !== mode ||
    data.operational_adoption !== false ||
    typeof data.etag !== 'string' ||
    (data.project !== null && !valid(data.project)) ||
    !Array.isArray(data.candidates) ||
    !data.candidates.every(valid)
  ) {
    throw new Error('Invalid station configuration');
  }
  return data;
}

export default function ProjectSetup({ mode, aircraftId, onStation }) {
  const [workspace, setWorkspace] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [reload, setReload] = useState(0);
  const [restore, setRestore] = useState(false);
  const [candidate, setCandidate] = useState('');
  const [operation, setOperation] = useState('');
  const busy = Boolean(operation);
  const [notice, setNotice] = useState('');
  const [showRecovery, setShowRecovery] = useState(true);
  const key =
    'mds:current-project:' +
    new URL(buildGcsUrl('/api/v1/system/projects/current'), window.location.href).origin +
    ':' +
    mode;
  const [pending, setPending] = useState(() => {
    try {
      const job = JSON.parse(window.sessionStorage.getItem(key));
      if (
        typeof job?.id === 'string' &&
        typeof job.tag === 'string' &&
        ['zip', 'station', 'existing'].includes(job.kind)
      )
        return job;
    } catch {
      /* The current session can still recover while this page is open. */
    }
    return null;
  });
  const active = useRef(true);
  const running = useRef(false);
  useEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    setLoadError(false);
    getCurrentProject(controller.signal)
      .then(response => {
        if (!controller.signal.aborted) {
          setWorkspace(checkedWorkspace(response, mode));
          setCandidate('');
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoadError(true);
      });
    return () => controller.abort();
  }, [mode, reload]);

  function remember(job) {
    try {
      if (job) window.sessionStorage.setItem(key, JSON.stringify(job));
      else window.sessionStorage.removeItem(key);
    } catch {
      /* In-memory state continues to hold the pending receipt. */
    }
    if (active.current) setPending(job);
  }
  const reloadWorkspace = useCallback(() => setReload(count => count + 1), []);
  function finish(data, selectedId) {
    remember(null);
    if (active.current) {
      setWorkspace(data);
      setRestore(false);
      if (selectedId && data.project?.project_id === selectedId) {
        toast.success(`Opened ${data.project.name}`, { role: 'status' });
      }
      setNotice('');
      setCandidate('');
    }
  }
  // Staging and selecting are distinct. A lost response is recovered only by the
  // same identity and the station revision reviewed before staging.
  async function select(job, stage, recovery = false) {
    if (running.current) return false;
    if (pending && !recovery) {
      setShowRecovery(true);
      return false;
    }
    running.current = true;
    setOperation(recovery ? 'check' : job.kind);
    setNotice('');
    try {
      if (!recovery) {
        remember(job);
        setShowRecovery(true);
      }
      if (recovery) {
        const current = checkedWorkspace(await getCurrentProject(), mode);
        if (current.project?.project_id === job.id) {
          finish(current, job.id);
          return true;
        }
        if (current.etag !== job.tag) {
          finish(current);
          setNotice('Mission Config changed. Review the current setup before restoring.');
          return false;
        }
        if (job.kind === 'zip' || job.kind === 'station') {
          const receipt = await getProjectImport(job.id, job.digest);
          if (receipt.data?.project?.project_id !== job.id || receipt.data.operational_adoption !== false) {
            throw new Error('Unconfirmed import receipt');
          }
        } else {
          const record = await getSavedConfiguration(job.id);
          if (record.data?.metadata?.project_id !== job.id) throw new Error('Unconfirmed saved setup');
        }
      } else if (stage) await stage();
      if (!active.current) return false;
      const selected = checkedWorkspace(await selectCurrentProject(job.id, job.tag, job.candidateTag), mode);
      if (selected.project?.project_id !== job.id) throw new Error('Unconfirmed restore');
      finish(selected, job.id);
      return true;
    } catch (error) {
      if (!active.current) return false;
      const status = error.response?.status;
      if ([404, 409, 412, 422, 413, 415, 428].includes(status)) {
        remember(null);
        let reason = 'This setup could not be restored.';
        if (status === 413) reason = `Backup exceeds the ${PROJECT_TRANSFER_LIMIT_MIB} MiB transfer limit.`;
        if (status === 404) reason = 'The pending setup was not saved. Choose the source again.';
        if ([409, 412, 428].includes(status))
          reason = 'Station data changed. Review the current setup and try again.';
        setNotice(reason);
        reloadWorkspace();
      } else
        setNotice(
          status === 401 || status === 403
            ? 'Sign in and check the pending setup.'
            : 'Save unconfirmed. Check the pending setup.'
        );
      return false;
    } finally {
      running.current = false;
      if (active.current) setOperation('');
    }
  }
  function choose(job, stage) {
    return select({ ...job, tag: job.tag || workspace.etag }, stage);
  }
  function selectLegacySetup() {
    const record = workspace.candidates.find(item => item.project_id === candidate);
    if (record) choose({ id: record.project_id, candidateTag: record.etag, kind: 'existing' });
  }
  return (
    <>
      {notice && (
        <p className="project-feedback" role="status">
          {notice}
        </p>
      )}
      {loadError ? (
        <p role="status" className="project-feedback">
          Mission Config unavailable.{' '}
          <button type="button" className="project-action" onClick={reloadWorkspace}>
            Retry
          </button>
        </p>
      ) : !workspace ? (
        <p role="status">Opening Mission Config…</p>
      ) : workspace.project ? (
        <ProjectAircraftEditor
          key={workspace.project.project_id}
          workspace={workspace}
          mode={mode}
          aircraftId={aircraftId}
          onSelected={choose}
          onWorkspaceChanged={reloadWorkspace}
        />
      ) : (
        <section className="project-setup project-first-use" aria-label="Set up Mission Config">
          <FaSatelliteDish className="project-setup-mark" aria-hidden="true" />
          <h2>Set up Mission Config</h2>
          {workspace.candidates.length > 0 ? (
            <div className="project-setup-legacy">
              <label>
                Existing setup
                <select value={candidate} onChange={event => setCandidate(event.target.value)}>
                  <option value="">Choose a saved setup</option>
                  {workspace.candidates.map(row => (
                    <option key={row.project_id} value={row.project_id}>
                      {row.name} · {row.project_id.slice(0, 8)}
                    </option>
                  ))}
                </select>
              </label>
              <ActionButton phase={operation === 'existing' ? 'pending' : 'idle'} pendingLabel="Opening…"
                type="button"
                className="operator-button operator-button--primary"
                disabled={!candidate || busy}
                onClick={selectLegacySetup}
              >
                Use selected setup
              </ActionButton>
            </div>
          ) : null}
          <div className="project-actions">
            <StationFilesPreview mode={mode} onSelect={choose} onStation={onStation} disabled={busy} />
            <button type="button" className="project-action" disabled={busy} onClick={() => setRestore(true)}>
              <FaFileImport aria-hidden="true" /> Restore backup
            </button>
          </div>
          {restore && (
            <ProjectImport
              workspace={workspace}
              mode={mode}
              onSelected={choose}
              onClose={() => setRestore(false)}
            />
          )}
        </section>
      )}
      {pending && !showRecovery && !busy && (
        <button type="button" className="project-action" onClick={() => setShowRecovery(true)}>
          Check pending setup
        </button>
      )}
      {pending && showRecovery && (!busy || operation === 'check') && workspace && (
        <ConfirmDialog
          open
          appearance="console"
          title="Pending setup"
          busy={busy} confirmPhase={busy ? 'checking' : 'idle'}
          message="Check whether your last save reached this station."
          cancelLabel="Close"
          confirmLabel="Check saved setup"
          onCancel={() => setShowRecovery(false)}
          onConfirm={() => select(pending, null, true)}
        />
      )}
    </>
  );
}
