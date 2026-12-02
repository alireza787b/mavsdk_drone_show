import { useCallback, useEffect, useRef, useState } from 'react';
import {
  getProjectTrajectoryResponse,
  listProjectTrajectoriesResponse,
  saveProjectTrajectoryResponse,
  saveProjectTrajectorySourceResponse,
  getProjectTrajectorySourceResponse,
} from '../services/gcsApiService';
import { browserUuid } from '../utilities/browserUuid';
import { resolveImportedTrajectoryTerrainContext } from '../utilities/trajectoryTerrainContext';

const emptyOutputs = { processed: [], plots: [], session: null };

function revisionReference(record) {
  return { project_id: record.project_id, workspace_generation: record.workspace_generation,
    resource_id: record.resource_id, revision: record.trajectory_revision };
}

function checkedIndex({ data }) {
  if (!data || !(data.project_id === null || (typeof data.project_id === 'string' && data.project_id))
      || !Number.isSafeInteger(data.workspace_generation) || !Array.isArray(data.routes)
      || !data.routes.every(row => typeof row?.resource_id === 'string' && typeof row.name === 'string'
        && Number.isSafeInteger(row.revision) && row.revision > 0 && Number.isSafeInteger(row.waypoint_count))) {
    throw new Error('The station returned an incomplete route library.');
  }
  return data;
}

function checkedRoute({ data }, workspace, id) {
  if (data?.resource_id !== id || data.project_id !== workspace.project_id
      || data.workspace_generation !== workspace.workspace_generation
      || !Number.isSafeInteger(data.trajectory_revision) || data.trajectory_revision < 1
      || typeof data.trajectory?.name !== 'string' || !Array.isArray(data.trajectory.route?.waypoints)) {
    throw new Error('The project or route changed. Reopen the library and review the route.');
  }
  return data;
}

function errorMessage(error) {
  const status = error.response?.status;
  if (status === 401 || status === 403) return 'Project routes require station administrator access.';
  const detail = error.response?.data?.detail;
  if (status === 409) return typeof detail === 'string' ? detail
    : 'The project or route changed. Reopen the library and review the saved route.';
  return typeof detail === 'string' ? detail : (error.message || 'The station could not confirm the route.');
}

export default function useTrajectoryLibrary({ storage, waypoints, stats, leaderId, applyRoute, onSaved, onTerrainWarning }) {
  const [dialog, setDialog] = useState(null);
  const request = useRef(null);
  // Only an explicitly opened route (or its confirmed save receipt) may be updated.
  const opened = useRef(null);
  const sourceRoute = useRef(null);
  const importedFile = useRef(null);
  // A retry after a lost creation receipt must address the same resource,
  // even when a refresh races the station's outstanding write.
  const pendingCreates = useRef(new Map());

  const cancel = useCallback(() => {
    request.current?.abort();
    request.current = null;
  }, []);
  useEffect(() => cancel, [cancel]);
  const close = () => { cancel(); setDialog(null); };

  const nextRequest = useCallback(() => {
    cancel();
    const controller = new AbortController();
    request.current = controller;
    return controller.signal;
  }, [cancel]);

  async function open(mode) {
    const signal = nextRequest();
    setDialog({ mode, source: 'project', loading: true });
    try {
      const workspace = checkedIndex(await listProjectTrajectoriesResponse({ signal }));
      if (signal.aborted) return;
      if (!workspace.project_id && opened.current) {
        setDialog({ mode, workspace, source: 'project', error: 'The current project was closed. Choose a browser copy or reopen the project.' });
      } else {
        setDialog({ mode, workspace, source: workspace.project_id ? 'project' : 'browser' });
      }
    } catch (error) {
      if (!signal.aborted) setDialog({ mode, source: 'project', error: errorMessage(error) });
    }
  }

  function changeSource(source) {
    if (source === 'project') {
      open(dialog.mode);
      return;
    }
    cancel();
    setDialog(current => ({ ...current, source, busy: false, actionError: '', blocked: false }));
  }

  const rememberDraft = useCallback((trajectory, file = null) => {
    cancel();
    importedFile.current = file;
    opened.current = null;
    sourceRoute.current = trajectory;
  }, [cancel]);

  const active = opened.current;
  const workspace = dialog?.workspace;
  const sameWorkspace = active && workspace?.project_id === active.project_id
    && workspace.workspace_generation === active.workspace_generation;
  const activeRow = sameWorkspace && workspace.routes.find(row => row.resource_id === active.resource_id);
  const stale = active && (!activeRow || activeRow.revision !== active.trajectory_revision);

  async function load(id) {
    const signal = nextRequest();
    setDialog(current => ({ ...current, busy: true, actionError: '' }));
    try {
      let record = null;
      let trajectory;
      if (dialog.source === 'browser') {
        const result = await storage.loadTrajectory(id);
        if (!result.success) throw new Error(result.error);
        trajectory = result.trajectory;
      } else {
        record = checkedRoute(await getProjectTrajectoryResponse(id, { signal }), workspace, id);
        if (record.trajectory_revision !== workspace.routes.find(row => row.resource_id === id)?.revision) {
          throw new Error('The route changed. Reopen the library to review the latest revision.');
        }
        trajectory = { ...record.trajectory.route, name: record.trajectory.name };
      }
      if (signal.aborted) return;
      const points = trajectory.waypoints.map((point, index) => point.id ? point : { ...point, id: `waypoint-${index + 1}-${browserUuid()}` });
      const terrain = await resolveImportedTrajectoryTerrainContext(points);
      if (signal.aborted) return;
      const shown = applyRoute({ ...trajectory, waypoints: terrain.waypoints }, 'Loaded');
      importedFile.current = null;
      sourceRoute.current = record?.trajectory.route || trajectory;
      opened.current = record && { ...record, editorWaypoints: shown };
      if (terrain.unavailableCount > 0) onTerrainWarning();
      close();
    } catch (error) {
      if (!signal.aborted) setDialog(current => ({ ...current, busy: false, actionError: errorMessage(error) }));
    }
  }

  async function save(name) {
    if (dialog.busy || dialog.loading || dialog.blocked || !name.trim()) return;
    if (dialog.source === 'project' && !workspace?.project_id) return;
    const signal = nextRequest();
    setDialog(current => ({ ...current, busy: true, actionError: '' }));
    try {
      if (dialog.source === 'browser') {
        const result = await storage.saveTrajectory(name, waypoints, { createdWith: 'MDS Swarm Trajectory', stats });
        if (!result.success) throw new Error(result.error);
        if (signal.aborted) return;
        opened.current = null;
        importedFile.current = null;
        onSaved(name, result.message);
      } else {
        const updating = active?.trajectory.name === name;
        if (updating && stale) throw new Error('The project or route changed. Load it again or enter a new name to save a copy.');
        if (!updating && workspace.routes.some(row => row.name === name)) {
          throw new Error('Open the existing project route to edit it, or enter a new name.');
        }
        const original = active?.trajectory;
        const createKey = JSON.stringify([workspace.project_id, workspace.workspace_generation, name]);
        let id = active?.resource_id;
        if (!updating) {
          if (!pendingCreates.current.has(createKey)) pendingCreates.current.set(createKey, browserUuid());
          id = pendingCreates.current.get(createKey);
        }
        const previous = original?.route || sourceRoute.current || {};
        // Preserve the saved representation when reopening an older route adds editor-only defaults.
        const points = active && active.editorWaypoints === waypoints ? original.route.waypoints : waypoints;
        const route = { ...previous, format: previous.format || 'planner-v1', waypoints: points };
        if (!updating && leaderId != null && route.leader_id == null) route.leader_id = leaderId;
        const trajectory = {
          name, route, layout: original?.layout ?? null, source: updating ? original.source : null,
          outputs: updating ? original.outputs : emptyOutputs, summary: updating ? original.summary : {},
        };
        const revision = updating ? active.trajectory_revision : 0;
        const review = {
          project_id: workspace.project_id, workspace_generation: workspace.workspace_generation,
          resource_id: id, expected_revision: revision, trajectory,
        };
        const file = importedFile.current;
        const response = file ? await saveProjectTrajectorySourceResponse(review, file, { signal })
          : await saveProjectTrajectoryResponse(review, { signal });
        const record = checkedRoute(response, workspace, id);
        const source = record.trajectory.source;
        if (file && (source?.name !== file.name || source.size_bytes !== file.size || !/^[a-f0-9]{64}$/.test(source.sha256))) {
          throw new Error('Unconfirmed original file receipt.');
        }
        if (record.trajectory_revision !== revision + 1 || record.trajectory.name !== name) {
          throw new Error('Save could not be confirmed. Reopen the library to check the route.');
        }
        if (signal.aborted) return;
        pendingCreates.current.delete(createKey);
        importedFile.current = null;
        opened.current = { ...record, editorWaypoints: waypoints };
        sourceRoute.current = record.trajectory.route;
        onSaved(name, 'Route saved to the current project.');
      }
      close();
    } catch (error) {
      if (error.response?.status === 409 && active?.trajectory.name !== name && !signal.aborted) {
        try {
          const latest = checkedIndex(await listProjectTrajectoriesResponse({ signal }));
          if (signal.aborted) return;
          // Another editor can claim the proposed name after this dialog opened.
          // Keep the draft and allow a new name only in the same reviewed workspace.
          if (latest.project_id === workspace.project_id && latest.workspace_generation === workspace.workspace_generation
              && latest.routes.some(row => row.name === name)) {
            setDialog({ mode: 'save', source: 'project', workspace: latest });
            return;
          }
        } catch {
          // A failed refresh leaves the original conflict visible.
        }
      }
      if (!signal.aborted) setDialog(current => ({ ...current, busy: false,
        actionError: dialog.source === 'project' && !error.response
          ? 'Save could not be confirmed. Reopen the library and check the route before retrying.'
          : errorMessage(error),
        blocked: dialog.source === 'project' && error.response?.status !== 422 }));
    }
  }

  async function downloadOriginal(signal) {
    const record = opened.current;
    const source = record?.trajectory.source;
    if (!source) return;
    const response = await getProjectTrajectorySourceResponse(revisionReference(record), { signal });
    if (signal.aborted || record !== opened.current) return;
    if (!(response.data instanceof Blob) || response.data.size !== source.size_bytes
        || response.headers?.etag !== `"${source.sha256}"`) {
      throw new Error('Original file could not be verified. Reopen the project route and try again.');
    }
    storage.downloadFile(response.data, source.name, response.data.type);
  }

  const isProject = dialog?.source === 'project';
  return {
    open, close, save, load, rememberDraft, beginImport: nextRequest,
    original: active?.trajectory.source, downloadOriginal,
    dialogProps: dialog && {
      mode: dialog.mode, isOpen: true, source: dialog.source, onSourceChange: changeSource,
      showSourceChoice: !dialog.loading && Boolean(workspace?.project_id || dialog.error),
      projectId: workspace?.project_id, projectRoutes: workspace?.routes,
      activeId: active?.resource_id, activeName: active?.trajectory.name, stale: Boolean(stale), busy: Boolean(dialog.busy || dialog.loading),
      blocked: Boolean(dialog.blocked || (isProject && !workspace?.project_id)),
      status: dialog.loading ? 'Opening project library…' : '',
      error: dialog.actionError || (isProject ? dialog.error : ''),
    },
  };
}
