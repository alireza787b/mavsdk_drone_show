import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { FaArchive, FaCheck, FaExchangeAlt, FaPen, FaPlus, FaSave, FaSearch } from 'react-icons/fa';
import {
  getCurrentProject,
  getSavedConfiguration,
  saveProjectConfiguration,
} from '../../services/gcsApiService';
import { catalogRehearsalEnabled } from '../../features/fleet-ops/ReconnectRehearsalContext';
import { AircraftMenuProvider } from '../AircraftMenu';
import { ActionButton } from '../ui/ActionButton';
import ProjectImport from './ProjectImport';
import ProjectFleetTransfer from './ProjectFleetTransfer';
import ProjectMembership from './ProjectMembership';
import ProjectOrigin from './ProjectOrigin';
import ProjectBenchAssignment from './ProjectBenchAssignment';
import StationFilesPreview from './StationFilesPreview';
import ProjectAircraftRow from './ProjectAircraftRow';
import ProjectHardwareIdentity from './ProjectHardwareIdentity';
import {
  readProjectConfiguration,
  reviewAircraftEdits,
  unchangedAircraftInput,
  validateAircraftEdits,
} from './projectAircraftFields';

export default function ProjectAircraftEditor({ workspace, mode, aircraftId, onSelected, onWorkspaceChanged }) {
  const project = workspace.project;
  const id = project.project_id;
  const [, setSearchParams] = useSearchParams();
  const focusAfterRename = useRef(null);
  const [snapshot, setSnapshot] = useState(null);
  const [expanded, setExpanded] = useState(aircraftId);
  const [filter, setFilter] = useState('');
  const [backup, setBackup] = useState(false);
  const [transfer, setTransfer] = useState(false);
  const [compare, setCompare] = useState(false);
  const [origin, setOrigin] = useState(false);
  const [membership, setMembership] = useState(null);
  const [edits, setEdits] = useState(() => new Map());
  const [loadError, setLoadError] = useState('');
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState('');
  const [replaced, setReplaced] = useState(false);
  const [message, setMessage] = useState('');
  const [needsReview, setNeedsReview] = useState(false);
  const [reviewed, setReviewed] = useState(false);
  const controller = useRef(null);
  const openRow = useRef(null);
  const saveButton = useRef(null);
  const inFlight = useRef(false);
  const dirty = edits.size > 0;
  const validation = useMemo(
    () => (snapshot?.editable ? validateAircraftEdits(snapshot.config.fleet, edits) : null),
    [snapshot, edits]
  );
  const removed = snapshot?.editable
    ? [...edits.keys()].filter(hwId => !snapshot.config.fleet.some(row => String(row.hw_id) === hwId))
    : [];
  const canSave = validation && !validation.errors.size && !removed.length;

  useEffect(() => {
    const request = new AbortController();
    controller.current = request;
    setLoadError('');
    getSavedConfiguration(id, request.signal)
      .then(response => {
        if (!request.signal.aborted) setSnapshot(readProjectConfiguration(response, id));
      })
      .catch(() => {
        if (!request.signal.aborted) setLoadError('Aircraft settings unavailable.');
      });
    return () => request.abort();
  }, [id, reload]);

  useEffect(() => {
    if (!dirty) return undefined;
    const warn = event => {
      event.preventDefault();
      event.returnValue = '';
    };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  useEffect(() => {
    if (!expanded || busy) return undefined;
    const dismiss = event => {
      if (event.target.closest('.aircraft-menu, .aircraft-actions')) return;
      if (!openRow.current?.contains(event.target) && !saveButton.current?.contains(event.target)) setExpanded(null);
    };
    document.addEventListener('pointerdown', dismiss);
    return () => document.removeEventListener('pointerdown', dismiss);
  }, [expanded, busy]);

  function edit(row, field, value) {
    setEdits(previous => {
      const hardware = String(row.hw_id);
      const next = new Map(previous);
      const fields = new Map(next.get(hardware));
      if (value === undefined || unchangedAircraftInput(row, field, value)) fields.delete(field);
      else fields.set(field, value);
      if (fields.size) next.set(hardware, fields);
      else next.delete(hardware);
      return next;
    });
    setMessage('');
  }

  async function perform(action, replacement, select) {
    if (inFlight.current || !snapshot) return;
    inFlight.current = true;
    setBusy(action);
    setMessage('');
    const signal = controller.current.signal;
    try {
      if (action === 'review') {
        const current = await getCurrentProject(signal);
        if (signal.aborted) return;
        if (current.data.project?.project_id !== id) {
          setReplaced(true);
          setMessage('Another operator restored Mission Config. Your draft is still visible.');
          setMembership(null);
          setOrigin(false);
          return false;
        }
        const next = readProjectConfiguration(await getSavedConfiguration(id, signal), id);
        if (signal.aborted) return;
        setSnapshot(next);
        if (next.editable) setEdits(current => reviewAircraftEdits(next.config.fleet, current));
        else {
          setMembership(null);
          setOrigin(false);
        }
        setNeedsReview(false);
        setReviewed(true);
      } else {
        if (!canSave || needsReview || replaced) return false;
        const config = replacement || { ...snapshot.config, fleet: validation.fleet };
        const { fleet } = config;
        const portable = snapshot.version === 2 || fleet.some(row => row.extensions) || config.origin?.extensions;
        const next = readProjectConfiguration(
          await saveProjectConfiguration(id, { ...config, ...(portable && { schema_version: 2 }) }, snapshot.tag),
          id
        );
        if (signal.aborted) return;
        setSnapshot(next);
        setMembership(null);
        setOrigin(false);
        setExpanded(null);
        if (membership?.renaming && select) {
          focusAfterRename.current = select;
          setFilter('');
          setSearchParams(previous => {
            const params = new URLSearchParams(previous);
            params.set('drone', select);
            return params;
          }, { replace: true });
        }
        setEdits(new Map());
        setReviewed(false);
        setMessage('');
      }
      return true;
    } catch (error) {
      if (signal.aborted) return;
      const status = error.response?.status;
      if (action === 'save' && status !== 422 && status !== 413) {
        setNeedsReview(true);
        setMessage(
          [409, 412, 428].includes(status)
            ? 'Project changed. Your edits are here.'
            : 'Save unconfirmed. Check the saved copy.'
        );
      } else {
        setMessage(
          action === 'review'
            ? 'Could not check the saved copy. Try again.'
            : status === 413
              ? 'This project exceeds the storage size limit.'
              : 'Some setup fields were rejected. Check the values and additional field names.'
        );
      }
      return false;
    } finally {
      inFlight.current = false;
      if (!signal.aborted) setBusy('');
    }
  }

  if (loadError) {
    return (
      <p className="project-feedback" role="status">
        {loadError}{' '}
        <button className="project-action" onClick={() => setReload(value => value + 1)}>
          Retry
        </button>
      </p>
    );
  }
  if (!snapshot) return <p role="status">Opening aircraft settings…</p>;
  const rows = snapshot.config.fleet;
  const query = filter.trim().toLowerCase();
  const visible = rows.filter(row => {
    const callsign = edits.get(String(row.hw_id))?.get('callsign') ?? row.callsign;
    return (
      !query ||
      [`H${row.hw_id}`, String(row.hw_id), `P${row.pos_id}`, callsign, row.ip].some(value =>
        String(value || '')
          .toLowerCase()
          .includes(query)
      )
    );
  });

  const MembershipDialog = membership?.renaming ? ProjectHardwareIdentity : ProjectMembership;
  function openMembership(action) {
    setMembership(action);
    setReviewed(false);
    setMessage('');
  }
  function toolbarAction() {
    if (replaced)
      return (
        <button type="button" className="operator-button operator-button--primary" onClick={onWorkspaceChanged}>
          Discard draft and open current setup
        </button>
      );
    if (needsReview)
      return (
        <ActionButton
          phase={busy === 'review' ? 'checking' : 'idle'}
          className="operator-button operator-button--primary"
          disabled={!!busy}
          onClick={() => perform('review')}
        >
          Review changes
        </ActionButton>
      );
    if (dirty)
      return (
        <ActionButton
          phase={busy === 'save' ? 'pending' : 'idle'} pendingLabel="Saving…"
          ref={saveButton}
          type="button"
          className="operator-button operator-button--primary"
          disabled={!!busy || !canSave}
          onClick={() => perform('save')}
        >
          <FaSave aria-hidden="true" />
          Save
        </ActionButton>
      );
    return (
      <ActionButton
        className="operator-button operator-button--primary"
        disabled={!!busy || !snapshot.editable}
        onClick={() => openMembership({})}
      >
        <FaPlus aria-hidden="true" /> Add aircraft
      </ActionButton>
    );
  }
  return (
    <section className="project-setup" aria-label="Mission configuration">
      <header className="project-heading project-fleet-toolbar">
        <h2>
          Aircraft <small>{rows.length}</small>
        </h2>
        <button
          type="button"
          className="project-action"
          disabled={dirty || !!busy || needsReview || !snapshot.editable}
          onClick={() => {
            setMessage('');
            setReviewed(false);
            setOrigin(true);
          }}
        >
          Origin
        </button>
        <div className="project-heading__end project-toolbar">
          <span role="status" className={'project-state ' + (dirty ? 'is-dirty' : '')}>
            {dirty ? <FaPen /> : <FaCheck />}
            {dirty ? 'Unsaved' : 'Saved'}
          </span>
          {toolbarAction()}
          <button type="button" className="project-action"
            disabled={!!busy || dirty || needsReview || !snapshot.editable || replaced}
            onClick={() => { setMessage(''); setTransfer(true); }}>
            <FaExchangeAlt aria-hidden="true" /> Transfer fleet
          </button>
          <button
            type="button"
            className="project-action"
            disabled={!!busy || dirty || needsReview}
            onClick={() => {
              setBackup(true);
              setMessage('');
            }}
          >
            <FaArchive aria-hidden="true" /> Backup
          </button>
        </div>
      </header>
      {message && !backup && !membership && !origin && !transfer && (
        <p className="project-feedback" role="status">
          {message}
        </p>
      )}
      {!snapshot.editable && (
        <p className="project-feedback" role="status">
          Some saved numbers exceed browser precision. Export a backup to view the exact values.
        </p>
      )}
      {catalogRehearsalEnabled && snapshot.editable && (
        <ProjectBenchAssignment
          name={project.name}
          saved={snapshot.saved}
          fleet={snapshot.config.fleet}
          onRefresh={() => perform('review')}
          disabled={dirty || !!busy}
        />
      )}
      {snapshot.editable && (
        <div className="project-fleet" aria-label="Project aircraft">
          {rows.length > 0 && (
            <>
              <label className="project-fleet-filter">
                <FaSearch aria-hidden="true" />
                <input
                  type="search"
                  aria-label="Find aircraft"
                  placeholder="Find aircraft"
                  value={filter}
                  onChange={event => setFilter(event.target.value)}
                />
              </label>
              <div className="project-fleet__head" aria-hidden="true">
                <span>Aircraft</span>
                <span>Hardware</span>
                <span>Slot</span>
              </div>
            </>
          )}
          <AircraftMenuProvider rowMenus scope={id} members={visible.map(row => ({
            ...row, callsign: edits.get(String(row.hw_id))?.get('callsign') ?? row.callsign,
          }))}>
            {visible.map(row => (
              <ProjectAircraftRow
                key={row.hw_id}
                row={row}
                fields={edits.get(String(row.hw_id))}
                errors={validation.errors.get(String(row.hw_id))}
                disabled={!!busy}
                reviewed={reviewed}
                open={expanded === String(row.hw_id)}
                rowRef={expanded === String(row.hw_id) ? openRow : undefined}
                onOpen={() => setExpanded(String(row.hw_id))}
                onToggle={() => setExpanded(expanded === String(row.hw_id) ? null : String(row.hw_id))}
                disableMembership={dirty || needsReview}
                onRemove={() => openMembership({ removing: row })}
                onChangeIdentity={() => openMembership({ renaming: row })}
                summaryRef={focusAfterRename.current === String(row.hw_id) ? button => {
                  if (button) {
                    button.focus();
                    focusAfterRename.current = null;
                  }
                } : undefined}
                onEdit={(field, value) => edit(row, field, value)}
                onReset={field => edit(row, field, undefined)}
              />
            ))}
          </AircraftMenuProvider>
          {!visible.length && (
            <p className="project-empty-message">
              {rows.length ? 'No matching aircraft.' : 'No aircraft defined.'}
            </p>
          )}
        </div>
      )}
      {removed.map(hwId => (
        <p className="project-feedback" key={hwId}>
          Aircraft H{hwId} was removed.
          <button
            className="project-action"
            onClick={() =>
              setEdits(current => {
                const next = new Map(current);
                next.delete(hwId);
                return next;
              })
            }
          >
            Discard this edit
          </button>
        </p>
      ))}
      {origin && (
        <ProjectOrigin
          origin={snapshot.config.origin}
          fleet={rows}
          mode={mode}
          revision={snapshot.tag}
          busy={!!busy}
          message={message}
          requiresReview={needsReview}
          reviewed={reviewed}
          onReview={() => perform('review')}
          onCancel={() => {
            setOrigin(false);
            setMessage('');
          }}
          onSave={value => perform('save', { ...snapshot.config, origin: value })}
        />
      )}
      {membership && (
        <MembershipDialog
          config={snapshot.config}
          {...membership}
          busy={!!busy}
          message={message}
          requiresReview={needsReview}
          onReview={() => perform('review')}
          onCancel={() => {
            setMembership(null);
            setMessage('');
          }}
          onSave={(config, selected) => perform('save', config, selected)}
        />
      )}
      {transfer && (
        <ProjectFleetTransfer fleet={rows} busy={Boolean(busy)} message={message} blocked={needsReview || replaced}
          onClose={() => setTransfer(false)}
          onApply={async fleet => {
            if (await perform('save', { ...snapshot.config, fleet })) {
              setTransfer(false);
              setMessage('Fleet imported.');
            }
          }}
        />
      )}
      {backup && (
        <ProjectImport
          workspace={workspace}
          mode={mode}
          onSelected={onSelected}
          onWorkspaceChanged={onWorkspaceChanged}
          onClose={() => setBackup(false)}
          onCompare={() => {
            setBackup(false);
            setCompare(true);
          }}
        />
      )}
      {compare && (
        <StationFilesPreview
          openDialog
          projectId={id}
          projectName={project.name}
          mode={mode}
          onClose={() => setCompare(false)}
        />
      )}
    </section>
  );
}
