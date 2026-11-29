import React, { useEffect, useMemo, useRef, useState } from 'react';
import Papa from 'papaparse';
import { useSearchParams } from 'react-router-dom';
import {
  FaCheck,
  FaDownload,
  FaProjectDiagram,
  FaSave,
  FaUpload,
  FaHistory,
  FaTrashAlt,
} from 'react-icons/fa';
import { toast } from 'react-toastify';
import SwarmRuntimeControls from '../components/SwarmRuntimeControls';
import SwarmDesignWorkspace from '../components/SwarmDesignWorkspace';
import SwarmCaptureDialog from '../components/SwarmCaptureDialog';
import { createSwarmCaptureRequest } from '../utilities/swarmCaptureDraft';
import { preservePositionPatch } from '../utilities/swarmFormationGeometry';
import { getBackendURL } from '../config/apiConfig';
import useSwarmDesignDraft from '../hooks/useSwarmDesignDraft';
import { readProjectConfiguration } from '../components/missionConfig/projectAircraftFields';
import { readSwarmDesignDraft } from '../utilities/swarmDesignDraftStorage';
import {
  ActionIconButton,
  ConfirmDialog,
  OperatorNotice,
  PageActionBar,
  PageShell,
  StatusBadge,
} from '../components/ui/OperatorPrimitives';
import '../styles/SwarmDesign.css';
import {
  getFleetConfigResponse,
  getSwarmConfigResponse,
  getCurrentProject, getSavedConfiguration, saveProjectConfiguration, saveSwarmConfigResponse,
  getSwarmDesignStatusResponse,
  unwrapSwarmConfigPayload,
} from '../services/gcsApiService';
import {
  buildSwarmViewModel,
  buildWorkingSwarmAssignments,
  getDirtyAssignmentIds,
  normalizeConfigDrone,
  normalizeSwarmAssignment,
  toSwarmApiPayload,
} from '../utilities/swarmDesignUtils';

const CSV_HEADERS = ['hw_id', 'follow', 'offset_x', 'offset_y', 'offset_z', 'frame'];
const DRAFT_KEY = `mds.swarmDesign.draft.v2:${getBackendURL()}`;
const EMPTY_PREVIEW_HEADINGS = {};

function hasIncompleteNumericValue(value) {
  if (typeof value !== 'string') {
    return false;
  }

  return ['', '-', '.', '-.'].includes(value.trim());
}

function SwarmDesign() {
  const [searchParams] = useSearchParams();
  const preferSavedPlanRef = useRef(searchParams.get('plan') === 'saved');
  const [tab, setTab] = useState(searchParams.get('tab') === 'formation' || searchParams.get('tab') === 'design' || searchParams.get('drone') || searchParams.get('capture') === '1' ? 'formation' : 'operate');
  const draftHistory = useSwarmDesignDraft();
  const { assignments: workingAssignments, assignmentsRef: workingRef,
    reset: setWorkingAssignments, begin: beginEdit, end: endEdit,
    undo: undoEdit, redo: redoEdit } = draftHistory;
  const handledRouteDroneRef = useRef('');
  const handledCaptureRouteRef = useRef(false);
  const previewHeadings = draftHistory.metadata.previewHeadings || EMPTY_PREVIEW_HEADINGS;
  const draftCapture = draftHistory.metadata.capture;
  const [captureRequest, setCaptureRequest] = useState(null);

  const [configData, setConfigData] = useState([]);
  const [serverSwarmData, setServerSwarmData] = useState([]);
  const [serverSwarmRevision, setServerSwarmRevision] = useState('');
  const [applicationStatus, setApplicationStatus] = useState(null);
  const [recoverableDraft, setRecoverableDraft] = useState(null);
  const [draftStorageError, setDraftStorageError] = useState(false);
  const [baselineAssignments, setBaselineAssignments] = useState([]);
  const [selectedDroneId, setSelectedDroneId] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saveOperation, setSaveOperation] = useState(null);
  const [project, setProject] = useState(null);
  const [projectError, setProjectError] = useState('');
  const [projectRead, setProjectRead] = useState(0);
  const [reviewProjectSave, setReviewProjectSave] = useState(false);
  const [saveReport, setSaveReport] = useState(null);
  const [confirmDialog, setConfirmDialog] = useState(null);
  const requestedDroneId = String(searchParams.get('drone') || '').trim();

  const viewModel = useMemo(
    () => buildSwarmViewModel(workingAssignments, configData),
    [configData, workingAssignments]
  );
  const dirtyIds = useMemo(
    () => getDirtyAssignmentIds(workingAssignments, baselineAssignments),
    [baselineAssignments, workingAssignments]
  );
  const syncChanges = useMemo(
    () => buildWorkingSwarmAssignments(configData, serverSwarmData).syncChanges,
    [configData, serverSwarmData]
  );
  const hasPendingSync = syncChanges.addedIds.length > 0 || syncChanges.removedIds.length > 0;
  const hasStagedChanges = dirtyIds.length > 0;
  const canUpdateSwarm = hasStagedChanges || hasPendingSync;
  const projectFleet = project?.config.fleet;
  const compatibleFleet = Boolean(projectFleet && workingAssignments.length > 0 &&
    projectFleet.length === workingAssignments.length &&
    workingAssignments.every(row => project.memberIds.has(String(row.hw_id))));
  const projectHasChanges = compatibleFleet && (workingAssignments.length !== project.config.swarm.length ||
    getDirtyAssignmentIds(workingAssignments, project.config.swarm).length > 0);
  const hasBlockingIssues = viewModel.summary.blockingIssueCount > 0;
  const hasIncompleteInputs = workingAssignments.some((assignment) =>
    ['offset_x', 'offset_y', 'offset_z'].some((field) => hasIncompleteNumericValue(assignment[field]) || !Number.isFinite(Number(assignment[field])))
  );
  const pendingSyncIds = useMemo(
    () => [...new Set([...syncChanges.addedIds, ...syncChanges.removedIds].map((value) => String(value)))],
    [syncChanges.addedIds, syncChanges.removedIds]
  );
  useEffect(() => {
    let isActive = true;

    async function loadSwarmDesignData() {
      try {
        const [swarmResponse, configResponse] = await Promise.all([
          getSwarmConfigResponse(),
          getFleetConfigResponse(),
        ]);

        if (!isActive) {
          return;
        }

        const normalizedConfig = (Array.isArray(configResponse?.data) ? configResponse.data : [])
          .map((entry) => normalizeConfigDrone(entry))
          .filter(Boolean);
        const normalizedSwarm = (unwrapSwarmConfigPayload(swarmResponse?.data) || [])
          .map((entry) => normalizeSwarmAssignment(entry))
          .filter(Boolean);
        const { assignments } = buildWorkingSwarmAssignments(normalizedConfig, normalizedSwarm);
        let initialAssignments = assignments;
        let initialMetadata = {};
        try {
          const savedDraft = JSON.parse(window.localStorage.getItem(DRAFT_KEY) || 'null');
          const draft = readSwarmDesignDraft(savedDraft, assignments);
          if (draft?.automatic && !preferSavedPlanRef.current) {
            initialAssignments = buildWorkingSwarmAssignments(normalizedConfig, draft.assignments).assignments;
            initialMetadata = draft.metadata;
          } else if (draft?.changed) {
            setRecoverableDraft(draft);
          }
        } catch {
          // A corrupt browser draft must never block loading the server plan.
        }
        const firstDroneId = assignments[0]?.hw_id || null;

        setConfigData(normalizedConfig);
        setServerSwarmData(normalizedSwarm);
        setServerSwarmRevision(String(swarmResponse?.data?.revision || ''));
        setBaselineAssignments(assignments);
        setWorkingAssignments(initialAssignments, initialMetadata);
        setSelectedDroneId((currentId) => assignments.some((assignment) => assignment.hw_id === currentId) ? currentId : firstDroneId);
      } catch (error) {
        console.error('Error fetching Smart Swarm data:', error);
        toast.error('Failed to load Smart Swarm configuration.');
      }
    }

    loadSwarmDesignData();

    return () => {
      isActive = false;
    };
  }, [setWorkingAssignments]);

  useEffect(() => {
    if (workingAssignments.length > 0 && !recoverableDraft) {
      try { window.localStorage.setItem(DRAFT_KEY, JSON.stringify({
        base: baselineAssignments,
        assignments: workingAssignments,
        previewHeadings,
        capture: draftCapture,
      })); } catch { setDraftStorageError(true); }
    }
  }, [baselineAssignments, workingAssignments, recoverableDraft, previewHeadings, draftCapture]);

  useEffect(() => {
    if (tab !== 'formation') return undefined;
    const controller = new AbortController();
    async function read() {
      try {
        const { data } = await getCurrentProject(controller.signal);
        const id = data?.project?.project_id;
        if (!id) throw new Error('Set up the station project in Mission Config.');
        const snapshot = readProjectConfiguration(await getSavedConfiguration(id, controller.signal), id);
        if (!snapshot.editable) throw new Error('This project contains values the browser cannot edit.');
        if (!controller.signal.aborted) {
          setProject({ ...snapshot, id, memberIds: new Set(snapshot.config.fleet.map(row => String(row.hw_id))) });
          setProjectError('');
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setProject(null);
          setProjectError(error.response ? 'Project unavailable.' : error.message || 'Project unavailable.');
        }
      }
    }
    read();
    return () => controller.abort();
  }, [projectRead, tab]);

  useEffect(() => {
    if (tab !== 'formation' || !serverSwarmRevision) return undefined;
    let cancelled = false;
    let timer;
    const poll = async () => {
      try {
        const response = await getSwarmDesignStatusResponse({ timeout: 4000 });
        if (!cancelled) setApplicationStatus(response.data);
      } catch {
        if (!cancelled) setApplicationStatus(null);
      }
      if (!cancelled) timer = setTimeout(poll, 3000);
    };
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [tab, serverSwarmRevision]);

  useEffect(() => {
    if (requestedDroneId && viewModel.dronesById[requestedDroneId] && handledRouteDroneRef.current !== requestedDroneId) {
      handledRouteDroneRef.current = requestedDroneId;
      setSelectedDroneId(requestedDroneId);
    } else if (!viewModel.dronesById[selectedDroneId]) {
      setSelectedDroneId(viewModel.drones[0]?.hw_id || null);
    }
  }, [requestedDroneId, selectedDroneId, viewModel.drones, viewModel.dronesById]);

  useEffect(() => {
    if (handledCaptureRouteRef.current || searchParams.get('capture') !== '1'
      || !serverSwarmRevision || !workingAssignments.length || hasBlockingIssues || hasIncompleteInputs) return;
    handledCaptureRouteRef.current = true;
    setCaptureRequest(createSwarmCaptureRequest(viewModel, toSwarmApiPayload(workingAssignments),
      serverSwarmRevision, viewModel.dronesById[requestedDroneId]?.clusterRootId));
  }, [searchParams, serverSwarmRevision, workingAssignments, hasBlockingIssues, hasIncompleteInputs,
    requestedDroneId, viewModel]);

  const openCapture = (clusterId) => {
    if (hasBlockingIssues || hasIncompleteInputs || saving) return;
    setCaptureRequest(createSwarmCaptureRequest(viewModel, toSwarmApiPayload(workingRef.current), serverSwarmRevision, clusterId));
  };

  const handleUseCapture = (candidate, snapshot, settings) => {
    // Snapshot and draft must still belong to the reviewed revision.
    if (!captureRequest || snapshot.revision !== serverSwarmRevision) return;
    draftHistory.replace(candidate.assignments.map(normalizeSwarmAssignment), {
      previewHeadings: { ...previewHeadings, ...candidate.headings },
      capture: { captureId: snapshot.capture_id, capturedAtMs: snapshot.captured_at_ms,
        heightMode: settings.heightMode,
        hwIds: [...new Set([...(draftCapture?.hwIds || []), ...candidate.hwIds])] },
    });
    setSelectedDroneId(candidate.clusterId);
    setSaveReport(null);
    setCaptureRequest(null);
  };

  const handleAssignmentChange = (hwId, patch) => {
    setSaveReport(null);
    const current = workingRef.current;
    let actualPatch = patch;
    try {
      if ('follow' in patch || 'frame' in patch) actualPatch = preservePositionPatch(current, String(hwId), patch, previewHeadings);
    } catch (error) {
      if (error.message.startsWith('Independent clusters')) {
        setConfirmDialog({ title: 'Join this formation?', confirmLabel: 'Join formation',
          message: <p>These leaders have no shared position reference. Keep this aircraft’s existing spacing relative to the new leader, then adjust it in the canvas.</p>,
          onConfirm: () => {
            setConfirmDialog(null);
            draftHistory.edit(hwId, patch);
          } });
        return;
      }
      toast.warning(error.message);
      return;
    }
    draftHistory.edit(hwId, actualPatch);
  };


  const handleSelectDrone = (droneId) => setSelectedDroneId(String(droneId));


  const handleImport = (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';

    if (!file) {
      return;
    }

    const reader = new FileReader();
    reader.onload = (loadEvent) => {
      const fileText = loadEvent.target?.result;
      if (typeof fileText !== 'string') {
        toast.error('Unable to read the selected file.');
        return;
      }

      const applyImportedAssignments = (rawAssignments) => {
        const importedAssignments = rawAssignments
          .map((assignment) => normalizeSwarmAssignment(assignment))
          .filter(Boolean);
        const importedResult = buildWorkingSwarmAssignments(configData, importedAssignments);

        draftHistory.replace(importedResult.assignments, { previewHeadings });
        setSaveReport(null);

        const importedCount = importedAssignments.length;
        const defaultedCount = importedResult.syncChanges.addedIds.length;
        const ignoredCount = importedResult.syncChanges.removedIds.length;

        toast.success(
          `Imported ${importedCount} assignment${importedCount === 1 ? '' : 's'}`
          + `${defaultedCount > 0 ? `, added ${defaultedCount} default fleet entr${defaultedCount === 1 ? 'y' : 'ies'}` : ''}`
          + `${ignoredCount > 0 ? `, ignored ${ignoredCount} non-fleet entr${ignoredCount === 1 ? 'y' : 'ies'}` : ''}.`
        );
      };

      try {
        const parsedJson = JSON.parse(fileText);
        const rawAssignments = Array.isArray(parsedJson)
          ? parsedJson
          : parsedJson.assignments || [];

        if (rawAssignments.length === 0) {
          toast.error('No swarm assignments found in the JSON file.');
          return;
        }

        applyImportedAssignments(rawAssignments);
        return;
      } catch {
        Papa.parse(fileText, {
          header: false,
          skipEmptyLines: true,
          complete: ({ data }) => {
            if (!Array.isArray(data) || data.length < 2) {
              toast.error('The CSV file is empty or incomplete.');
              return;
            }

            const header = data[0].map((cell) => String(cell).trim());
            if (header.join(',') !== CSV_HEADERS.join(',')) {
              toast.error(`CSV header mismatch. Expected: ${CSV_HEADERS.join(', ')}`);
              return;
            }

            const rows = data.slice(1).map((row) => ({
              hw_id: row[0],
              follow: row[1],
              offset_x: row[2],
              offset_y: row[3],
              offset_z: row[4],
              frame: row[5],
            }));

            applyImportedAssignments(rows);
          },
          error: () => {
            toast.error('Failed to parse the imported CSV file.');
          },
        });
      }
    };

    reader.readAsText(file);
  };

  const handleJsonExport = () => {
    const payload = {
      version: 1,
      assignments: toSwarmApiPayload(workingAssignments),
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'swarm.json';
    link.click();
    URL.revokeObjectURL(url);
  };

  const handleCsvExport = () => {
    const payload = toSwarmApiPayload(workingAssignments);
    const csv = Papa.unparse(payload, { columns: CSV_HEADERS });
    const blob = new Blob([csv], { type: 'text/csv' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = 'swarm_assignments.csv';
    link.click();
    URL.revokeObjectURL(url);
  };

  const handleRevert = () => {
    if (!hasStagedChanges) {
      return;
    }

    setConfirmDialog({
      title: 'Revert to saved plan?',
      confirmLabel: 'Revert draft',
      message: (
        <p>Replace {dirtyIds.length} draft change{dirtyIds.length === 1 ? '' : 's'} with the saved plan? Undo remains available.</p>
      ),
      onConfirm: () => {
        setConfirmDialog(null);
        draftHistory.replace(baselineAssignments, { previewHeadings });
        try { window.localStorage.removeItem(DRAFT_KEY); } catch { setDraftStorageError(true); }
        setSaveReport(null);
        toast.info('Draft reverted. Undo is available.');
      },
    });
  };

  const applyFormation = async (request, acknowledgedUnavailableIds = []) => {
    setSaveOperation('apply');
    setSaving(true);
    setSaveReport(null);
    try {
      const response = await saveSwarmConfigResponse(request.assignments, {
        commit: false, revision: request.revision, acknowledgedUnavailableIds,
        ...(request.requireInactiveHwIds.length ? { requireInactiveHwIds: request.requireInactiveHwIds } : {}),
      });
      const data = response.data;
      const normalized = data.config.assignments.map(normalizeSwarmAssignment).filter(Boolean);
      const next = buildWorkingSwarmAssignments(configData, normalized).assignments;
      setApplicationStatus(data.application || null);
      setServerSwarmData(normalized);
      setServerSwarmRevision(data.config.revision);
      setBaselineAssignments(next);
      setWorkingAssignments(next, { previewHeadings });
      toast.success('Formation applied on this station.');
    } catch (error) {
      const detail = error.response?.data?.detail;
      if (detail?.code === 'unavailable_confirmation_required') {
        const ids = detail.unavailable_hw_ids || [];
        setConfirmDialog({
          title: 'Some aircraft are unreachable', confirmLabel: 'Apply anyway',
          message: <p>{ids.map(id => viewModel.dronesById[id]?.callsign || viewModel.dronesById[id]?.title || `Aircraft ${id}`).join(', ')}. Reachable aircraft may change first; others can pick up this plan when they reconnect.</p>,
          onConfirm: () => { setConfirmDialog(null); applyFormation(request, ids); },
        });
      } else {
        setSaveReport({ title: 'Apply unconfirmed', message: typeof detail === 'string' ? detail : detail?.message || 'Check station readback before retrying.' });
      }
    } finally {
      setSaving(false);
      setSaveOperation(null);
    }
  };

  const confirmApply = () => {
    const request = { assignments: toSwarmApiPayload(workingRef.current), revision: serverSwarmRevision,
      requireInactiveHwIds: draftCapture?.hwIds || [] };
    setConfirmDialog({
      title: 'Apply plan?', confirmLabel: 'Apply plan',
      message: <p>Update the formation used on this station?</p>,
      onConfirm: () => { setConfirmDialog(null); applyFormation(request); },
    });
  };

  const saveProjectFormation = async () => {
    if (saving || !projectHasChanges || !project) return;
    setSaving(true);
    setSaveOperation('save');
    setSaveReport(null);
    try {
      const data = { ...project.config, swarm: toSwarmApiPayload(workingRef.current),
        ...(project.version === 2 && { schema_version: 2 }) };
      const saved = readProjectConfiguration(await saveProjectConfiguration(project.id, data, project.tag), project.id);
      setProject({ ...project, ...saved });
      setReviewProjectSave(false);
    } catch (error) {
      const stale = [409, 412].includes(error.response?.status);
      setProject(null);
      setReviewProjectSave(true);
      setProjectError(stale ? 'Project changed. Reload its saved formation to review your draft.'
        : 'Save unconfirmed. Reload the project to check the saved formation.');
    } finally {
      setSaving(false);
      setSaveOperation(null);
    }
  };

  const requestProjectSave = () => {
    if (!reviewProjectSave) return saveProjectFormation();
    setConfirmDialog({
      title: 'Replace saved formation?', confirmLabel: 'Save this draft',
      message: <p>Save this draft over the current project formation?</p>,
      onConfirm: () => { setConfirmDialog(null); saveProjectFormation(); },
    });
  };

  const loadProjectFormation = () => {
    setConfirmDialog({
      title: 'Open saved formation?', confirmLabel: 'Open formation',
      message: <p>Replace this draft with the saved formation? Undo is available.</p>,
      onConfirm: () => {
        setConfirmDialog(null);
        draftHistory.replace(buildWorkingSwarmAssignments(configData, project.config.swarm).assignments, draftHistory.metadataRef.current);
        setReviewProjectSave(false);
        setRecoverableDraft(null);
        setSaveReport(null);
      },
    });
  };

  const unsaved = compatibleFleet ? projectHasChanges : canUpdateSwarm;
  let pageStatusLabel = compatibleFleet ? 'Saved' : 'Station plan';
  let pageStatusTone = compatibleFleet ? 'success' : 'neutral';
  if (unsaved) {
    pageStatusLabel = 'Unsaved';
    pageStatusTone = 'warning';
  }
  if (hasBlockingIssues || hasIncompleteInputs) {
    pageStatusLabel = 'Check draft';
    pageStatusTone = 'danger';
  }
  if (saving) {
    pageStatusLabel = saveOperation === 'apply' ? 'Applying' : 'Saving';
    pageStatusTone = 'info';
  }

  return (
    <PageShell
      className="swarm-design-page"
      eyebrow="Smart swarm"
      title="Smart Swarm"
      subtitle={tab === 'operate' ? 'Live formation control.' : 'Set who follows whom and where.'}
      icon={<FaProjectDiagram />}
      docsRoute="/swarm-design"
      status={tab === 'formation' ? <StatusBadge tone={pageStatusTone}>{pageStatusLabel}</StatusBadge> : null}
      actions={tab === 'formation' && (
        <PageActionBar
          className="swarm-design-actions"
          primary={[
            <ActionIconButton key="save-project" icon={<FaSave />} label="Save to project"
              onClick={requestProjectSave} tone="info" aria-busy={saveOperation === 'save'}
              disabled={saving || hasBlockingIssues || hasIncompleteInputs || !projectHasChanges}
              data-help="Store this formation in the station project.">
              {saveOperation === 'save' ? 'Saving…' : 'Save'}
            </ActionIconButton>,
            <ActionIconButton key="apply" icon={<FaCheck />} label="Apply plan"
              onClick={confirmApply} tone="neutral" aria-busy={saveOperation === 'apply'}
              disabled={saving || hasBlockingIssues || hasIncompleteInputs || !canUpdateSwarm || !serverSwarmRevision}
              data-help="Apply the formation on this station. Running aircraft may observe the change.">
              {saveOperation === 'apply' ? 'Applying…' : 'Apply plan'}
            </ActionIconButton>,
          ]}
          secondary={[
            ...(projectHasChanges && project.config.swarm.length ? [
              <ActionIconButton key="open" icon={<FaHistory />} label="Open saved project formation"
                onClick={loadProjectFormation} disabled={saving}>Open saved formation</ActionIconButton>,
            ] : []),
            <label
              key="import"
              className="operator-action-icon-button operator-action-icon-button--neutral operator-action-icon-button--md swarm-action-file-button"
              aria-label="Import Smart Swarm assignments from JSON or CSV"
              role="button"
              tabIndex={0}
              onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') {
                  event.preventDefault();
                  event.currentTarget.querySelector('input[type="file"]')?.click();
                }
              }}
            >
              <span className="operator-action-icon-button__icon" aria-hidden="true"><FaUpload /></span>
              <span className="operator-action-icon-button__text">Import</span>
              <input type="file" accept=".json,.csv" onChange={handleImport} />
            </label>,
            <ActionIconButton
              key="json"
              icon={<FaDownload />}
              label="Export Smart Swarm assignments as JSON"
              onClick={handleJsonExport}
              disabled={workingAssignments.length === 0}
            >
              JSON
            </ActionIconButton>,
            <ActionIconButton
              key="csv"
              icon={<FaDownload />}
              label="Export Smart Swarm assignments as CSV"
              onClick={handleCsvExport}
              disabled={workingAssignments.length === 0}
            >
              CSV
            </ActionIconButton>,
          ]}
          overflowLabel="Files"
        />
      )}
    >

      <div role="tablist" aria-label="Swarm workspace" className="swarm-workspace-tabs">
        <button type="button" role="tab" aria-selected={tab === 'operate'} onClick={() => setTab('operate')}>Operate</button>
        <button type="button" role="tab" aria-selected={tab === 'formation'} onClick={() => setTab('formation')}>Design Swarm{tab === 'formation' && unsaved ? ' •' : ''}</button>
      </div>
      {tab === 'operate' && <section role="tabpanel" aria-label="Operate">
        <SwarmRuntimeControls />
      </section>}
      <section role="tabpanel" aria-label="Design Swarm" hidden={tab !== 'formation'} className="swarm-design-workspace operator-console">
      <div className="swarm-design-summary">
        <span>{viewModel.summary.totalDrones} aircraft</span>
        <span>{viewModel.summary.clusterCount} cluster{viewModel.summary.clusterCount === 1 ? '' : 's'}</span>
        <span>{canUpdateSwarm ? 'Awaiting Apply' : 'Applied on station'}</span>
        {draftCapture && <span className="swarm-capture-stamp" role="status" data-help="Frozen aircraft spacing in this browser draft. No aircraft commands sent.">
          Draft capture · {Number.isFinite(new Date(draftCapture.capturedAtMs).getTime())
            ? <time dateTime={new Date(draftCapture.capturedAtMs).toISOString()}>{new Date(draftCapture.capturedAtMs).toLocaleString()}</time>
            : 'Time unavailable'}
        </span>}
      </div>
      {projectError && <p role="status">{projectError} <button type="button" onClick={() => setProjectRead(value => value + 1)}>Reload project</button></p>}
      {project && workingAssignments.length > 0 && !compatibleFleet && <p role="status">Project and station aircraft differ. Review the fleet in Mission Config to save this formation.</p>}
      {draftStorageError && <p role="status">Draft recovery unavailable in this browser. Export before closing.</p>}
      {recoverableDraft && <details className="swarm-draft-recovery">
        <summary><FaHistory aria-hidden="true" /> Unsaved draft</summary>
        <div className="swarm-draft-recovery__body">
        <span>Review the browser draft, or keep the saved plan.</span>
        <ActionIconButton label="Restore draft" icon={<FaHistory />} disabled={saving} onClick={() => {
          draftHistory.replace(buildWorkingSwarmAssignments(configData, recoverableDraft.assignments).assignments,
            recoverableDraft.metadata);
          setRecoverableDraft(null);
          setSaveReport(null);
        }}>Restore draft</ActionIconButton>
        <ActionIconButton label="Discard draft" icon={<FaTrashAlt />} disabled={saving}
          onClick={() => setRecoverableDraft(null)}>Discard draft</ActionIconButton>
        </div>
      </details>}
      {applicationStatus && <div className="swarm-apply-status" aria-label="Aircraft formation acknowledgement" role="status">
        {applicationStatus.nodes?.map((node) => <span key={node.hw_id} className={`is-${node.status}`}>
          {viewModel.dronesById[node.hw_id]?.callsign || viewModel.dronesById[node.hw_id]?.title || `Aircraft ${node.hw_id}`} · {({ applied: 'Applied', pending: 'Pending', not_reachable: 'Unreachable', inactive: 'Next start' })[node.status] || 'Unknown'}
        </span>)}
      </div>}

      <section className="swarm-status-strip">
        {hasPendingSync && (
          <OperatorNotice tone="warning" title="Fleet sync pending" className="swarm-status-card sync">
            <span
              data-help={`${syncChanges.addedIds.length > 0 ? `Add default assignments for drones ${syncChanges.addedIds.join(', ')}. ` : ''}${syncChanges.removedIds.length > 0 ? `Prune legacy assignments for drones ${syncChanges.removedIds.join(', ')}.` : ''}`.trim()}
            >
              {pendingSyncIds.length} fleet assignment update{pendingSyncIds.length === 1 ? '' : 's'}
            </span>
          </OperatorNotice>
        )}

        {viewModel.summary.roleSwapCount > 0 && (
          <OperatorNotice tone="info" title="Slot reassignments active" className="swarm-status-card note">
            <span data-help="One or more drones are assigned to a show slot that differs from their hardware ID.">
              {viewModel.summary.roleSwapCount} slot swap{viewModel.summary.roleSwapCount === 1 ? '' : 's'}
            </span>
          </OperatorNotice>
        )}

        {(hasBlockingIssues || hasIncompleteInputs) && (
          <OperatorNotice tone="danger" title="Save blocked" className="swarm-status-card attention">
            <span>
              {hasBlockingIssues ? 'Resolve self-follow, missing leader, or cycle issues.' : ''}
              {hasBlockingIssues && hasIncompleteInputs ? ' ' : ''}
              {hasIncompleteInputs ? 'Complete partial offset values before applying or saving.' : ''}
            </span>
          </OperatorNotice>
        )}

        {saveReport && <OperatorNotice tone="danger" title={saveReport.title}>{saveReport.message}</OperatorNotice>}
      </section>

      <SwarmDesignWorkspace assignments={workingAssignments} configData={configData}
        selectedId={selectedDroneId} onSelect={handleSelectDrone}
        onChange={handleAssignmentChange} onEditBegin={beginEdit} onEditEnd={endEdit}
        onUndo={undoEdit} onRedo={redoEdit} canUndo={draftHistory.canUndo} canRedo={draftHistory.canRedo}
        onReset={handleRevert} canReset={hasStagedChanges}
        onCapture={openCapture} captureDisabled={hasBlockingIssues || hasIncompleteInputs || !serverSwarmRevision}
        previewHeadings={previewHeadings} onHeadingChange={(id, value) => draftHistory.replace(workingRef.current,
          { ...draftHistory.metadataRef.current, previewHeadings: { ...previewHeadings, [id]: value } })}
        disabled={saving} />

      </section>
      {captureRequest && <SwarmCaptureDialog request={captureRequest} configData={configData}
        onUse={handleUseCapture} onClose={() => setCaptureRequest(null)} />}
      <ConfirmDialog
        open={Boolean(confirmDialog)}
        title={confirmDialog?.title || 'Confirm Smart Swarm action'}
        message={confirmDialog?.message || ''}
        confirmLabel={confirmDialog?.confirmLabel || 'Confirm'}
        busy={saving}
        onConfirm={() => confirmDialog?.onConfirm?.()}
        appearance="console"
        onCancel={() => setConfirmDialog(null)}
      />
    </PageShell>
  );
}

export default SwarmDesign;
