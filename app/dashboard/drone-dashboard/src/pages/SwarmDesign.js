import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import isEqual from 'lodash/isEqual';
import Papa from 'papaparse';
import { useLocation, useSearchParams } from 'react-router-dom';
import {
  FaCheck,
  FaChevronRight,
  FaDownload,
  FaProjectDiagram,
  FaSave,
  FaUpload,
  FaHistory,
  FaTrashAlt,
} from 'react-icons/fa';
import { toastInfoThrottled } from '../utilities/toastFeedback';
import SwarmRuntimeControls from '../components/SwarmRuntimeControls';
import { StationSyncCount, SwarmSyncProvider } from '../components/SwarmAircraftSync';
import SwarmDesignWorkspace from '../components/SwarmDesignWorkspace';
import { ActionButton } from '../components/ui/ActionButton';
import SwarmCaptureDialog from '../components/SwarmCaptureDialog';
import SwarmJoinFormationDialog from '../components/SwarmJoinFormationDialog';
import { createSwarmCaptureRequest } from '../utilities/swarmCaptureDraft';
import { makeFormationLeader, preservePositionPatch } from '../utilities/swarmFormationGeometry';
import { useAuth } from '../contexts/AuthContext';
import { buildAircraftLabels } from '../utilities/swarmDesignPresentation';
import { isPreviewTransportLoss } from '../utilities/swarmPreview';
import { readSwarmCommandScope, swarmCommandScopeContext, swarmStationKey } from '../features/fleet-overview/useSwarmCommandScope';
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
  fetchGcsResource, getFleetConfigResponse,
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
const EMPTY_FLEET = [];

function matchesFleet(assignments, fleet) {
  const members = new Set(fleet.map(row => String(row.hw_id)));
  const assigned = new Set(assignments.map(row => String(row.hw_id)));
  return assignments.length > 0 && assignments.length === fleet.length
    && assigned.size === assignments.length && [...assigned].every(id => members.has(id));
}

function formationRejection(error) {
  const { status, data } = error.response || {};
  if (![400, 403, 409, 412, 422].includes(status)) return null;
  const detail = data?.detail;
  if (typeof detail === 'string') return detail;
  if (typeof detail?.message === 'string') return detail.message;
  if (status === 403) return 'Check your station permissions.';
  if (status === 409 || status === 412) return 'Formation changed. Reload and review your draft.';
  if (Array.isArray(detail) && detail.some(issue => issue.loc?.includes('ground_capture'))) {
    return 'Check that the dashboard and station versions match, then capture again.';
  }
  return 'Check the aircraft roles and offsets. Your draft is unchanged.';
}

function matchesFormation(rows, expected) {
  if (!Array.isArray(rows) || rows.length !== expected.length) return false;
  const byId = new Map(rows.map(row => [String(row.hw_id), row]));
  // Project receipts serialize IDs as strings. Station receipts use numbers.
  const comparable = row => ({ ...row, hw_id: String(row.hw_id), follow: String(row.follow) });
  return expected.every(row => {
    const saved = byId.get(String(row.hw_id));
    return saved && isEqual(comparable(saved), comparable(row));
  });
}

function hasIncompleteNumericValue(value) {
  if (typeof value !== 'string') {
    return false;
  }

  return ['', '-', '.', '-.'].includes(value.trim());
}

function SwarmDesign({ runtimeMode }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const routeIntent = location.state?.aircraftIntent;
  const inspectFlight = searchParams.get('operate_hw_id')?.trim();
  const auth = useAuth();
  const captureSequence = useRef(0);
  useEffect(() => () => { captureSequence.current += 1; }, []);
  const preferSavedPlanRef = useRef(searchParams.get('plan') === 'saved');
  const [tab, setTab] = useState(() => {
    if (inspectFlight || routeIntent?.action === 'jog') return 'operate';
    if (routeIntent?.id || ['formation', 'design'].includes(searchParams.get('tab'))
      || searchParams.get('drone') || searchParams.get('capture') === '1') return 'formation';
    return 'operate';
  });
  const [designIntent, setDesignIntent] = useState(null);
  const [operateIntent, setOperateIntent] = useState(null);
  const handledIntent = useRef(null);
  const draftHistory = useSwarmDesignDraft();
  const { assignments: workingAssignments, assignmentsRef: workingRef,
    reset: setWorkingAssignments, begin: beginEdit, end: endEdit,
    undo: undoEdit, redo: redoEdit } = draftHistory;
  const handledRouteDroneRef = useRef('');
  const handledCaptureRouteRef = useRef(false);
  const previewHeadings = draftHistory.metadata.previewHeadings || EMPTY_PREVIEW_HEADINGS;
  const draftCapture = draftHistory.metadata.capture;
  const [captureRequest, setCaptureRequest] = useState(null);
  const [joinRequest, setJoinRequest] = useState(null);

  const [configData, setConfigData] = useState(EMPTY_FLEET);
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
  const [stationUnavailable, setStationUnavailable] = useState(false);
  const [stationRead, setStationRead] = useState(0);
  const importFailed = message => setSaveReport({ title: 'Import failed', message });
  const [confirmDialog, setConfirmDialog] = useState(null);
  const requestedDroneId = String(searchParams.get('drone') || '').trim();

  const projectFleet = project?.config.fleet || EMPTY_FLEET;
  const projectAssignments = useMemo(() => {
    if (!projectFleet.length) return [];
    return project.config.swarm.length
      ? project.config.swarm.map(normalizeSwarmAssignment)
      : buildWorkingSwarmAssignments(projectFleet).assignments;
  }, [project, projectFleet]);
  const stationCompatible = matchesFleet(workingAssignments, configData);
  const projectCompatible = matchesFleet(workingAssignments, projectAssignments);
  const editorFleet = stationCompatible || !projectFleet.length ? configData : projectFleet;
  const editorBaseline = projectCompatible && !stationCompatible ? projectAssignments : baselineAssignments;
  const viewModel = useMemo(
    () => buildSwarmViewModel(workingAssignments, editorFleet),
    [editorFleet, workingAssignments]
  );
  const dirtyIds = useMemo(
    () => getDirtyAssignmentIds(workingAssignments, editorBaseline),
    [editorBaseline, workingAssignments]
  );
  const syncChanges = useMemo(
    () => buildWorkingSwarmAssignments(configData, serverSwarmData).syncChanges,
    [configData, serverSwarmData]
  );
  const hasPendingSync = syncChanges.addedIds.length > 0 || syncChanges.removedIds.length > 0;
  const hasStagedChanges = dirtyIds.length > 0;
  const canUpdateSwarm = stationCompatible && (hasStagedChanges || hasPendingSync);
  const projectHasChanges = projectCompatible && (workingAssignments.length !== project.config.swarm.length ||
    getDirtyAssignmentIds(workingAssignments, project.config.swarm).length > 0);
  useEffect(() => {
    if ((saveOperation === 'applied' && canUpdateSwarm) || (saveOperation === 'saved' && projectHasChanges)) {
      setSaveOperation(null);
    }
  }, [saveOperation, canUpdateSwarm, projectHasChanges]);
  const canOpenProject = projectAssignments.length > 0 && (!projectCompatible || projectHasChanges);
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
      const [swarmRead, fleetRead] = await Promise.allSettled([
        getSwarmConfigResponse(),
        getFleetConfigResponse(),
      ]);

      if (!isActive) return;
      const stationAvailable = swarmRead.status === 'fulfilled' && fleetRead.status === 'fulfilled';
      const swarmResponse = stationAvailable ? swarmRead.value : null;
      const configResponse = stationAvailable ? fleetRead.value : null;
      setStationUnavailable(!stationAvailable);

      const normalizedConfig = (Array.isArray(configResponse?.data) ? configResponse.data : [])
        .filter(Boolean).map(entry => normalizeConfigDrone(entry)).filter(Boolean);
      const normalizedSwarm = (unwrapSwarmConfigPayload(swarmResponse?.data) || [])
        .filter(Boolean).map(entry => normalizeSwarmAssignment(entry)).filter(Boolean);
      const { assignments } = buildWorkingSwarmAssignments(normalizedConfig, normalizedSwarm);
      setConfigData(normalizedConfig);
      setServerSwarmData(normalizedSwarm);
      setServerSwarmRevision(String(swarmResponse?.data?.revision || ''));
      setBaselineAssignments(assignments);
      if (workingRef.current.length) return;
      let initialAssignments = assignments;
      let initialMetadata = {};
      try {
        const savedDraft = JSON.parse(window.localStorage.getItem(DRAFT_KEY) || 'null');
        const draft = readSwarmDesignDraft(savedDraft, assignments);
        if (draft?.automatic && !preferSavedPlanRef.current) {
          initialAssignments = draft.assignments;
          initialMetadata = draft.metadata;
        } else if (draft?.changed) {
          setRecoverableDraft(draft);
        }
      } catch {
        // A corrupt browser draft must never block loading the server plan.
      }
      const firstDroneId = assignments[0]?.hw_id || null;

      setWorkingAssignments(initialAssignments, initialMetadata);
      setSelectedDroneId((currentId) => assignments.some((assignment) => assignment.hw_id === currentId) ? currentId : firstDroneId);
    }

    loadSwarmDesignData();

    return () => {
      isActive = false;
    };
  }, [setWorkingAssignments, workingRef, stationRead]);

  useEffect(() => {
    if (!workingAssignments.length || recoverableDraft) return;
    try {
      if (projectCompatible && !stationCompatible && !projectHasChanges) window.localStorage.removeItem(DRAFT_KEY);
      else window.localStorage.setItem(DRAFT_KEY, JSON.stringify({
        base: baselineAssignments,
        assignments: workingAssignments,
        previewHeadings,
        capture: draftCapture,
      }));
    } catch { setDraftStorageError(true); }
  }, [baselineAssignments, workingAssignments, recoverableDraft, previewHeadings, draftCapture,
    projectCompatible, stationCompatible, projectHasChanges]);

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
          setProject({ ...snapshot, id });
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


  const openCapture = useCallback(async (clusterId, explicitTargets) => {
    if (auth.loading || !stationCompatible || !serverSwarmRevision || hasBlockingIssues || hasIncompleteInputs || saving) return;
    const attempt = ++captureSequence.current;
    const frozen = createSwarmCaptureRequest(viewModel, toSwarmApiPayload(workingRef.current), serverSwarmRevision, clusterId, explicitTargets);
    if (!frozen) return;
    if (frozen.error) { setCaptureRequest(frozen); return; }
    if (explicitTargets !== undefined) { setCaptureRequest(frozen); return; }
    let stationKey = swarmStationKey(getBackendURL(), runtimeMode);
    if (!stationKey) {
      setCaptureRequest({ pending: true });
      const readMode = () => fetchGcsResource('/api/v1/swarm/runtime/preview', { timeout: 5000 });
      try {
        const { data } = await readMode().catch(error => {
          if (captureSequence.current !== attempt || !isPreviewTransportLoss(error)) throw error;
          return readMode();
        });
        stationKey = swarmStationKey(getBackendURL(), data?.runtime_mode);
      } catch {
        // Keep the draft and the reviewed cluster available for a manual retry.
      }
      if (captureSequence.current !== attempt) return;
      if (!stationKey) {
        setCaptureRequest({ error: 'Couldn’t load the aircraft selection.', retryable: true, clusterId });
        return;
      }
    }
    try {
      const operatorId = auth.user?.username || auth.user?.id || 'trusted-session';
      const clusters = frozen.clusters.map(scope => {
        const targets = readSwarmCommandScope(swarmCommandScopeContext(stationKey, scope.clusterId, operatorId), scope.clusterHwIds);
        if (targets.some(id => !scope.clusterHwIds.includes(id))) throw new Error('Selected aircraft changed. Review To before Capture.');
        return createSwarmCaptureRequest(viewModel, frozen.assignments, frozen.revision, scope.clusterId, targets)
          .clusters.find(item => item.clusterId === scope.clusterId);
      });
      if (captureSequence.current === attempt) setCaptureRequest({ ...frozen, clusters });
    } catch (failure) {
      if (captureSequence.current === attempt) setCaptureRequest({ error: failure.message || 'Selection unavailable. Try Capture again.' });
    }
  }, [auth.loading, auth.user, runtimeMode, stationCompatible, serverSwarmRevision, hasBlockingIssues, hasIncompleteInputs,
    saving, viewModel, workingRef]);

  useEffect(() => {
    if (auth.loading || handledCaptureRouteRef.current || searchParams.get('capture') !== '1'
      || !serverSwarmRevision || !stationCompatible || hasBlockingIssues || hasIncompleteInputs) return;
    handledCaptureRouteRef.current = true;
    openCapture(viewModel.dronesById[requestedDroneId]?.clusterRootId,
      searchParams.get('capture_targets') === '1' ? searchParams.getAll('target_hw_ids') : undefined);
  }, [searchParams, serverSwarmRevision, workingAssignments, stationCompatible, hasBlockingIssues, hasIncompleteInputs,
    requestedDroneId, viewModel, auth.loading, openCapture]);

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
        setJoinRequest({ hwId: String(hwId), patch, assignments: current });
        return;
      }
      setSaveReport({ title: 'Draft unchanged', message: error.message, tone: 'warning' });
      return;
    }
    draftHistory.edit(hwId, actualPatch);
  };


  const handleSelectDrone = (droneId) => setSelectedDroneId(String(droneId));

  const openDesignAircraft = useCallback((action, id) => {
    setDesignIntent({ action, id: String(id) });
    setTab('formation');
  }, []);

  const enterOperate = (jogId) => {
    setDesignIntent(null);
    setTab('operate');
    if (jogId != null) setOperateIntent({ action: 'jog', id: String(jogId) });

    // A refresh during flight must not replay the Capture link over recovery controls.
    const params = new URLSearchParams(searchParams);
    for (const key of ['tab', 'drone', 'capture', 'capture_targets', 'target_hw_ids']) params.delete(key);
    if (routeIntent || params.toString() !== searchParams.toString()) {
      const state = { ...location.state };
      delete state.aircraftIntent;
      setSearchParams(params, { replace: true, state });
    }
  };

  const openOperateAircraft = useCallback((action, id) => {
    setOperateIntent({ action, id: String(id) });
    setTab('operate');
  }, []);

  useEffect(() => {
    if (inspectFlight && handledIntent.current !== location.key) {
      handledIntent.current = location.key;
      openOperateAircraft('inspect', inspectFlight);
      return;
    }
    const { id, action } = routeIntent || {};
    if (!id || handledIntent.current === location.key) return;
    handledIntent.current = location.key;
    if (action === 'jog') openOperateAircraft(action, id);
    else if (['inspect', 'leader', 'follow', 'edit'].includes(action)) openDesignAircraft(action, id);
  }, [location.key, routeIntent, inspectFlight, openDesignAircraft, openOperateAircraft]);

  useEffect(() => {
    if (tab === 'formation' && designIntent && viewModel.dronesById[designIntent.id]) {
      setSelectedDroneId(designIntent.id);
    }
  }, [tab, designIntent, viewModel.dronesById]);

  const consumeDesignIntent = useCallback(() => setDesignIntent(null), []);
  const consumeOperateIntent = useCallback(() => setOperateIntent(null), []);
  const canJogAircraft = (id) => !saving && stationCompatible && Boolean(serverSwarmRevision)
    && serverSwarmData.some((row) => row.hw_id === String(id));

  const handleMakeLeader = (droneId) => {
    try {
      draftHistory.replace(makeFormationLeader(workingRef.current, droneId, previewHeadings));
      setSaveReport(null);
    } catch (error) {
      setSaveReport({ title: 'Draft unchanged', message: error.message, tone: 'warning' });
    }
  };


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
        importFailed('Unable to read the selected file.');
        return;
      }

      const applyImportedAssignments = (rawAssignments) => {
        const importedAssignments = rawAssignments
          .map((assignment) => normalizeSwarmAssignment(assignment))
          .filter(Boolean);
        const importFleet = projectCompatible && !stationCompatible ? projectAssignments : editorFleet;
        const importedResult = buildWorkingSwarmAssignments(importFleet, importedAssignments);

        draftHistory.replace(importedResult.assignments, { previewHeadings });
        setSaveReport(null);

        const importedCount = importedAssignments.length;
        const defaultedCount = importedResult.syncChanges.addedIds.length;
        const ignoredCount = importedResult.syncChanges.removedIds.length;

        toastInfoThrottled('swarm-import',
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
          importFailed('No swarm assignments found in the JSON file.');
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
              importFailed('The CSV file is empty or incomplete.');
              return;
            }

            const header = data[0].map((cell) => String(cell).trim());
            if (header.join(',') !== CSV_HEADERS.join(',')) {
              importFailed(`CSV header mismatch. Expected: ${CSV_HEADERS.join(', ')}`);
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
            importFailed('Failed to parse the imported CSV file.');
          },
        });
      }
    };

    reader.onerror = () => importFailed('Unable to read the selected file.');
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
        draftHistory.replace(editorBaseline, { previewHeadings });
        try { window.localStorage.removeItem(DRAFT_KEY); } catch { setDraftStorageError(true); }
        setSaveReport(null);
        toastInfoThrottled('swarm-reverted', 'Draft reverted. Undo is available.');
      },
    });
  };

  const applyFormation = async (request, readOnly = false) => {
    setSaveOperation(readOnly ? 'checking' : 'apply');
    setSaving(true);
    setSaveReport(null);
    try {
      let receipt;
      if (!readOnly) {
        try {
          receipt = (await saveSwarmConfigResponse(request.assignments, {
            commit: false, revision: request.revision,
            ...(request.requireInactiveHwIds.length ? { requireInactiveHwIds: request.requireInactiveHwIds } : {}),
          })).data;
        } catch (failure) {
          const message = formationRejection(failure);
          if (message) {
            setSaveOperation('apply-error');
            setSaveReport({ title: 'Station rejected the formation', message });
            return;
          }
          // A missing reply can follow a successful write. Read without replaying it.
          if (!isPreviewTransportLoss(failure)) throw failure;
        }
      }
      setSaveOperation('checking');
      const { data } = await getSwarmConfigResponse({ timeout: 5000 });
      if (!data?.revision || !matchesFormation(data.assignments, request.assignments)
        || (receipt && (receipt.status !== 'success' || receipt.config?.revision !== data.revision))) {
        throw new Error('Station readback did not match the reviewed formation.');
      }
      const normalized = data.assignments.map(normalizeSwarmAssignment);
      const next = buildWorkingSwarmAssignments(configData, normalized).assignments;
      setApplicationStatus(receipt?.application || null);
      setServerSwarmData(normalized);
      setServerSwarmRevision(data.revision);
      setBaselineAssignments(next);
      setWorkingAssignments(next, { previewHeadings });
      setSaveOperation('applied');
    } catch (error) {
      setSaveOperation('apply-error');
      setSaveReport({ title: 'Apply unconfirmed', message: 'Station settings have not been verified against this draft.', checkStation: true });
    } finally {
      setSaving(false);
    }
  };

  const confirmApply = () => {
    if (!canUpdateSwarm || !serverSwarmRevision || hasBlockingIssues || hasIncompleteInputs || saving) return;
    const request = { assignments: toSwarmApiPayload(workingRef.current), revision: serverSwarmRevision,
      requireInactiveHwIds: draftCapture?.hwIds || [] };
    setConfirmDialog({
      title: 'Apply formation to station?', confirmLabel: 'Apply',
      message: <>
        <p>Apply the full formation for {request.assignments.length} aircraft to this station? The project stays unchanged.</p>
        <p>Tracking aircraft may move immediately. Offline aircraft receive changes on reconnect.</p>
      </>,
      onConfirm: () => { setConfirmDialog(null); applyFormation(request); },
    });
  };

  const saveProjectFormation = async () => {
    if (saving || !projectHasChanges || hasBlockingIssues || hasIncompleteInputs) return;
    setSaving(true);
    setSaveOperation('save');
    setSaveReport(null);
    try {
      const data = { ...project.config, swarm: toSwarmApiPayload(workingRef.current),
        ...(project.version === 2 && { schema_version: 2 }) };
      let response;
      try {
        response = await saveProjectConfiguration(project.id, data, project.tag);
      } catch (failure) {
        const message = formationRejection(failure);
        if (message && ![409, 412].includes(failure.response.status)) {
          setSaveOperation(null);
          setSaveReport({ title: 'Project rejected the formation', message });
          return;
        }
        if (!isPreviewTransportLoss(failure)) throw failure;
        response = await getSavedConfiguration(project.id);
      }
      const saved = readProjectConfiguration(response, project.id);
      if (!matchesFormation(saved.config.swarm, data.swarm)) throw new Error('Saved formation differs from this draft.');
      setSaveOperation('saved');
      setProject({ ...project, ...saved });
      setReviewProjectSave(false);
    } catch (error) {
      const stale = [409, 412].includes(error.response?.status);
      setProject(null);
      setSaveOperation(null);
      setReviewProjectSave(true);
      setProjectError(stale ? 'Project changed. Reload its saved formation to review your draft.'
        : 'Save unconfirmed. Reload the project to check the saved formation.');
    } finally {
      setSaving(false);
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
      title: 'Open project formation?', confirmLabel: 'Open formation',
      message: <p>Replace this draft with the saved formation? Undo is available.</p>,
      onConfirm: () => {
        setConfirmDialog(null);
        draftHistory.replace(projectAssignments, {});
        setReviewProjectSave(false);
        setRecoverableDraft(null);
        setSaveReport(null);
      },
    });
  };

  const currentReports = stationCompatible && applicationStatus?.revision === serverSwarmRevision
    ? applicationStatus.nodes || [] : [];
  const reportsById = new Map(currentReports.map(node => [String(node.hw_id), node]));
  const aircraftStatus = currentReports.length ? serverSwarmData.map(row => {
    const report = reportsById.get(String(row.hw_id));
    return report && (report.status !== 'applied' || report.applied_revision === serverSwarmRevision)
      ? report : { hw_id: row.hw_id, status: 'unknown' };
  }) : [];
  const aircraftNames = useMemo(() => buildAircraftLabels(configData), [configData]);
  const synced = aircraftStatus.filter(node => node.status === 'applied').length;
  const unsaved = projectCompatible ? projectHasChanges : canUpdateSwarm;
  let pageStatusLabel = projectCompatible ? 'Project saved' : 'Station plan';
  let pageStatusTone = 'neutral';
  if (unsaved) {
    pageStatusLabel = projectCompatible ? 'Project unsaved' : 'Draft edited';
    pageStatusTone = 'warning';
  }
  if (hasBlockingIssues || hasIncompleteInputs) {
    pageStatusLabel = 'Check draft';
    pageStatusTone = 'danger';
  }
  if (saving) {
    pageStatusLabel = saveOperation === 'apply' ? 'Applying' : saveOperation === 'checking' ? 'Checking station' : 'Saving';
    pageStatusTone = 'info';
  }

  return (
    <SwarmSyncProvider revision={stationCompatible ? serverSwarmRevision : null} draft={canUpdateSwarm}
      admin={!auth.loading && (auth.role === 'admin' || auth.authRequired === false)}>
    <PageShell
      className="swarm-design-page"
      title="Smart Swarm"
      icon={<FaProjectDiagram />}
      docsRoute="/swarm-design"
      status={tab === 'formation' ? <StatusBadge tone={pageStatusTone}>{pageStatusLabel}</StatusBadge> : null}
    >

      <div role="tablist" aria-label="Swarm workspace" className="swarm-workspace-tabs">
        <button type="button" role="tab" aria-selected={tab === 'operate'} onClick={() => enterOperate()}>Operate</button>
        <button type="button" role="tab" aria-selected={tab === 'formation'} onClick={() => { setOperateIntent(null); setTab('formation'); }}>Design Swarm{tab === 'formation' && unsaved ? ' •' : ''}</button>
      </div>
      {tab === 'operate' && <section role="tabpanel" aria-label="Operate">
        <SwarmRuntimeControls aircraftIntent={operateIntent} onAircraftIntentConsumed={consumeOperateIntent}
          onDesignAction={openDesignAircraft} />
      </section>}
      <section role="tabpanel" aria-label="Design Swarm" hidden={tab !== 'formation'} className="swarm-design-workspace operator-console">
      <div className="swarm-design-summary">
        <span>{viewModel.summary.totalDrones} aircraft</span>
        <span>{viewModel.summary.clusterCount} cluster{viewModel.summary.clusterCount === 1 ? '' : 's'}</span>
        {stationCompatible && serverSwarmRevision && <span role="status">{canUpdateSwarm ? 'Not applied to station' : 'Applied to station'}</span>}
        <StationSyncCount assignments={serverSwarmData} />
      {aircraftStatus.length > 0 && <details className="swarm-apply-status" aria-label="Aircraft formation acknowledgement">
        <summary><FaChevronRight aria-hidden="true" />
          {aircraftStatus.every(node => node.status === 'inactive')
            ? `Load on Swarm start · ${aircraftStatus.length} aircraft`
            : synced ? `Running Swarm · ${synced}/${aircraftStatus.length} active` : 'Swarm reports'}
        </summary>
        <div role="status">
        {aircraftStatus.map((node) => <span key={node.hw_id} className={`is-${node.status}`}>
          {aircraftNames[node.hw_id] || `H${node.hw_id}`} · {({ applied: 'Synced', pending: 'Pending', not_reachable: 'Runtime unknown', inactive: 'Next start' })[node.status] || 'Unknown'}
        </span>)}
        </div>
      </details>}

        {draftCapture && <span className="swarm-capture-stamp" role="status" data-help="Frozen aircraft spacing in this browser draft. No aircraft commands sent.">
          Draft capture · {Number.isFinite(new Date(draftCapture.capturedAtMs).getTime())
            ? <time dateTime={new Date(draftCapture.capturedAtMs).toISOString()}>{new Date(draftCapture.capturedAtMs).toLocaleString()}</time>
            : 'Time unavailable'}
        </span>}
      </div>
      <PageActionBar
        className="swarm-design-actions"
        primary={[
          <ActionButton key="save-project" aria-label="Save to project"
            className="operator-action-icon-button operator-action-icon-button--neutral operator-action-icon-button--md"
            phase={saveOperation === 'save' ? 'pending' : saveOperation === 'saved' ? 'success' : 'idle'}
            pendingLabel="Saving…" successLabel="Saved to project" onClick={requestProjectSave}
            disabled={saving || hasBlockingIssues || hasIncompleteInputs || !projectHasChanges}
            data-help="Save this editable draft for reuse. The station formation stays unchanged.">
            <FaSave aria-hidden="true" /> Save to project
          </ActionButton>,
          <ActionButton key="apply" aria-label="Apply to station"
            className="operator-action-icon-button operator-action-icon-button--info operator-action-icon-button--md"
            phase={({ apply: 'pending', checking: 'checking', applied: 'success', 'apply-error': 'error' })[saveOperation]}
            pendingLabel="Applying…" checkingLabel="Checking station…" successLabel="Station updated"
            retryLabel="Review Apply" onClick={confirmApply}
            disabled={saving || hasBlockingIssues || hasIncompleteInputs || !canUpdateSwarm || !serverSwarmRevision}
            data-help="Apply the formation on this station. Running aircraft may observe the change.">
            <FaCheck aria-hidden="true" /> Apply to station
          </ActionButton>,
        ]}
        secondary={[
          ...(canOpenProject ? [
            <ActionIconButton key="open" icon={<FaHistory />}
              label={project.config.swarm.length ? 'Open saved project formation' : 'Open project formation'}
              onClick={loadProjectFormation} disabled={saving}>
              {project.config.swarm.length ? 'Open saved formation' : 'Open project formation'}
            </ActionIconButton>,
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
      {stationUnavailable && <OperatorNotice tone="warning" title="Station formation unavailable"
        action={<button type="button" onClick={() => setStationRead(value => value + 1)}>Retry</button>} />}
      {projectError && <p role="status">{projectError} <button type="button" onClick={() => setProjectRead(value => value + 1)}>Reload project</button></p>}
      {projectFleet.length > 0 && !projectCompatible && <p role="status">Project and station aircraft differ. Open the project formation to edit its aircraft.</p>}
      {projectCompatible && !stationCompatible && <p role="status">Project formation · The station uses a different fleet.</p>}
      {draftStorageError && <p role="status">Draft recovery unavailable in this browser. Export before closing.</p>}
      {recoverableDraft && <details className="swarm-draft-recovery" aria-label="Unsaved draft">
        <summary><FaHistory aria-hidden="true" /> Unsaved draft</summary>
        <div className="swarm-draft-recovery__body">
        <span>Review the browser draft, or keep the saved plan.</span>
        <ActionIconButton label="Restore draft" icon={<FaHistory />} disabled={saving} onClick={() => {
          draftHistory.replace(recoverableDraft.assignments, recoverableDraft.metadata);
          setRecoverableDraft(null);
          setSaveReport(null);
        }}>Restore draft</ActionIconButton>
        <ActionIconButton label="Discard draft" icon={<FaTrashAlt />} disabled={saving}
          onClick={() => setRecoverableDraft(null)}>Discard draft</ActionIconButton>
        </div>
      </details>}
      <section className="swarm-status-strip">
        {stationCompatible && hasPendingSync && (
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

        {saveReport && <OperatorNotice tone={saveReport.tone || "danger"} title={saveReport.title}>
          {saveReport.message}
          {saveReport.checkStation && <button type="button" className="operator-button"
            disabled={saving || hasBlockingIssues || hasIncompleteInputs}
            onClick={() => applyFormation({ assignments: toSwarmApiPayload(workingRef.current) }, true)}>
            Check station
          </button>}
        </OperatorNotice>}
      </section>

      <SwarmDesignWorkspace active={tab === 'formation'} aircraftIntent={designIntent} onIntentConsumed={consumeDesignIntent}
        canJog={canJogAircraft} onJog={enterOperate}
        captureId={draftCapture?.captureId} assignments={workingAssignments} configData={editorFleet}
        selectedId={selectedDroneId} onSelect={handleSelectDrone}
        onChange={handleAssignmentChange} onEditBegin={beginEdit} onEditEnd={endEdit}
        onMakeLeader={handleMakeLeader}
        onUndo={undoEdit} onRedo={redoEdit} canUndo={draftHistory.canUndo} canRedo={draftHistory.canRedo}
        onReset={handleRevert} canReset={hasStagedChanges}
        onCapture={openCapture} captureDisabled={auth.loading || !stationCompatible || hasBlockingIssues || hasIncompleteInputs || !serverSwarmRevision}
        previewHeadings={previewHeadings} onHeadingChange={(id, value) => draftHistory.replace(workingRef.current,
          { ...draftHistory.metadataRef.current, previewHeadings: { ...previewHeadings, [id]: value } })}
        disabled={saving} />

      </section>
      {captureRequest && <SwarmCaptureDialog request={captureRequest} configData={configData}
        onRetry={captureRequest.retryable ? () => openCapture(captureRequest.clusterId) : undefined}
        onUse={handleUseCapture} onClose={() => { captureSequence.current += 1; setCaptureRequest(null); }} />}
      {joinRequest && <SwarmJoinFormationDialog request={joinRequest} configData={editorFleet}
        previewHeadings={previewHeadings} onClose={() => setJoinRequest(null)}
        onUse={(patch) => { draftHistory.edit(joinRequest.hwId, patch); setSelectedDroneId(joinRequest.hwId); setJoinRequest(null); }} />}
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
    </SwarmSyncProvider>
  );
}

export default SwarmDesign;
