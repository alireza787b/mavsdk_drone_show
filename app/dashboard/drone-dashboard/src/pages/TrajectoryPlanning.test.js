import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

import TrajectoryPlanning from './TrajectoryPlanning';
import {
  getSwarmClusterStatus,
  getSwarmTrajectoryPolicy,
  getSwarmTrajectoryElevationBatch,
  uploadSwarmTrajectory,
} from '../services/droneApiService';
import { suggestOptimalTime } from '../utilities/SpeedCalculator';
import { TrajectoryStorage } from '../utilities/TrajectoryStorage';
import { getOriginResponse, listProjectTrajectoriesResponse, getProjectTrajectoryResponse,
  saveProjectTrajectoryResponse, saveProjectTrajectorySourceResponse, getProjectTrajectorySourceResponse } from '../services/gcsApiService';
import {
  resetTrajectoryMissionPolicy,
  TRAJECTORY_SPEED_POLICY,
} from '../constants/trajectoryMissionPolicy';

jest.mock('../utilities/browserUuid', () => ({ browserUuid: () => require('crypto').randomUUID() }));
let mockMapClickIndex = 0;
const originalMapboxToken = process.env.REACT_APP_MAPBOX_ACCESS_TOKEN;

jest.mock('react-map-gl', () => {
  const React = require('react');
  const clickPoints = [
    { lng: 51.2721, lat: 35.7262 },
    { lng: 51.2733, lat: 35.7274 },
    { lng: 51.2745, lat: 35.7286 },
  ];
  const MockMap = React.forwardRef(({ children, onClick, onMove, latitude, longitude, zoom }, ref) => (
    <div ref={ref} data-testid="map-viewport" data-latitude={latitude} data-longitude={longitude} data-zoom={zoom}>
      <button
        type="button"
        data-testid="mock-map"
        onClick={() => {
          const point = clickPoints[mockMapClickIndex] || clickPoints[clickPoints.length - 1];
          mockMapClickIndex += 1;
          onClick?.({ lngLat: point });
        }}
      >
        Mock Map
      </button>
      {children}
      <button type="button" onClick={() => onMove?.({ originalEvent: {}, viewState: { latitude: 40, longitude: 30, zoom: 12, pitch: 0, bearing: 0 } })}>Pan map</button>
    </div>
  ));

  return {
    Map: MockMap,
    Source: ({ children }) => <div>{children}</div>,
    Layer: () => null,
    Marker: ({ children, onClick }) => (
      <div role="button" tabIndex={0} onClick={onClick} onKeyDown={() => {}}>
        {children}
      </div>
    ),
  };
});

jest.mock('../contexts/MapContext', () => ({
  useMapContext: () => ({ provider: 'mapbox', isMapboxAvailable: true }),
}));
jest.mock('../services/gcsApiService', () => ({ getOriginResponse: jest.fn(), listProjectTrajectoriesResponse: jest.fn(), getProjectTrajectoryResponse: jest.fn(), saveProjectTrajectoryResponse: jest.fn(),
  saveProjectTrajectorySourceResponse: jest.fn(), getProjectTrajectorySourceResponse: jest.fn() }));

jest.mock('../components/map/MapProviderToggle', () => () => <div data-testid="map-provider-toggle" />);
jest.mock('../components/map/MapFallbackBanner', () => () => null);
jest.mock('../components/map/LeafletMapBase', () => ({ children }) => <div>{children}</div>);
jest.mock('react-leaflet', () => ({
  Marker: ({ children }) => <div>{children}</div>,
  Polyline: () => null,
  useMapEvents: () => null,
  useMap: () => ({
    invalidateSize: jest.fn(),
    flyTo: jest.fn(),
  }),
}));
jest.mock('leaflet', () => ({
  divIcon: jest.fn(() => ({})),
}));

jest.mock('../components/trajectory/SearchBar', () => () => <div data-testid="search-bar" />);
jest.mock('../components/trajectory/TrajectoryStats', () => ({ stats }) => (
  <div data-testid="trajectory-stats">{stats.totalTime}</div>
));
jest.mock('../components/trajectory/TrajectorySegmentReview', () => ({ segments }) => (
  <div data-testid="trajectory-segment-review">{segments.length}</div>
));
jest.mock('../components/trajectory/TrajectoryToolbar', () => (props) => (
  <div data-testid="trajectory-toolbar">
    <button type="button" onClick={props.onToggleAddWaypoint}>
      Toggle Add
    </button>
    <button type="button" onClick={props.onSendToSwarm} disabled={!props.canSendToSwarm}>
      Assign to Cluster
    </button>
    <button type="button" onClick={props.onUndo} disabled={!props.canUndo}>Undo</button>
    <button type="button" onClick={props.onRedo} disabled={!props.canRedo}>Redo</button>
    <button type="button" onClick={props.onLoad}>Open library</button>
    <button type="button" onClick={props.onSave}>Save draft</button>
    <button type="button" onClick={props.onExportTrajectory}>Export route</button>
    <button type="button" onClick={props.onClearTrajectory}>Clear route</button>
    <span data-testid="toolbar-waypoint-count">{props.waypointCount}</span>
  </div>
));
jest.mock('../components/trajectory/WaypointPanel', () => ({ waypoints, onUpdateWaypoint, onMoveWaypoint }) => (
  <div>
    <div data-testid="waypoint-panel-state">
      {JSON.stringify(
        waypoints.map((waypoint) => ({
          id: waypoint.id,
          name: waypoint.name,
          latitude: waypoint.latitude,
          longitude: waypoint.longitude,
          headingMode: waypoint.headingMode,
          estimatedSpeed: waypoint.estimatedSpeed,
          altitudeReference: waypoint.altitudeReference,
          targetAgl: waypoint.targetAgl,
          altitude: waypoint.altitude,
          timeFromStart: waypoint.timeFromStart,
          timingMode: waypoint.timingMode,
          preferredSpeed: waypoint.preferredSpeed,
          groundElevation: waypoint.groundElevation,
          terrainAccurate: waypoint.terrainAccurate,
          terrainError: waypoint.terrainError,
          terrainSource: waypoint.terrainSource,
        }))
      )}
    </div>
    {waypoints[1] && (
      <button type="button" onClick={() => onMoveWaypoint(waypoints[1].id, 'up')}>Move waypoint 2 up</button>
    )}
    {waypoints[1] && (
      <button
        type="button"
        onClick={() =>
          onUpdateWaypoint(waypoints[1].id, {
            latitude: 35.73,
            longitude: 51.28,
          })
        }
      >
        Refresh terrain on waypoint 2
      </button>
    )}
  </div>
));
jest.mock('../components/trajectory/WaypointModal', () => (props) => {
  if (!props.isOpen) {
    return null;
  }

  const payload = props.waypointIndex === 1
    ? {
        altitude: 150,
        altitudeReference: 'msl',
        targetAgl: 0,
        timeFromStart: 12,
        timingMode: 'manual_time',
        preferredSpeed: 0,
        heading: 45,
        headingMode: 'manual',
        calculatedHeading: 45,
        terrainInfo: null,
        groundElevation: 0,
        terrainAccurate: true,
        terrainError: '',
        terrainSource: 'backend',
      }
    : {
        altitude: 160,
        altitudeReference: 'agl',
        targetAgl: 120,
        timeFromStart: 30,
        timingMode: 'auto_speed',
        preferredSpeed: 8,
        heading: 0,
        headingMode: 'auto',
        calculatedHeading: 0,
        terrainInfo: null,
        groundElevation: 40,
        terrainAccurate: true,
        terrainError: '',
        terrainSource: 'backend',
      };

  return (
    <div data-testid="waypoint-modal">
      <button type="button" onClick={() => props.onConfirm(payload)}>
        Confirm waypoint {props.waypointIndex}
      </button>
    </div>
  );
});
jest.mock('../components/trajectory/SwarmTrajectoryTransferDialog', () => (props) => {
  if (!props.isOpen) {
    return null;
  }

  return (
    <div data-testid="swarm-transfer-dialog">
      <div data-testid="transfer-clusters">{props.clusters.map((cluster) => cluster.leader_id).join(',')}</div>
      <div data-testid="transfer-leader">{props.selectedLeaderId}</div>
      <div data-testid="transfer-lock">{props.lockedLeaderId}</div>
      <div role="alert">{props.error}</div>
      <button type="button" onClick={() => props.onSelectLeaderId(99)}>Select unrelated leader</button>
      <button type="button" onClick={() => props.onSubmit()}>
        Submit transfer
      </button>
    </div>
  );
});
jest.mock('../services/droneApiService', () => ({
  getSwarmClusterStatus: jest.fn().mockResolvedValue({ clusters: [] }),
  getSwarmTrajectoryPolicy: jest.fn().mockResolvedValue({ success: true, policy: {} }),
  getSwarmTrajectoryElevationBatch: jest.fn(),
  uploadSwarmTrajectory: jest.fn().mockResolvedValue({ success: true, message: 'uploaded' }),
}));

describe('TrajectoryPlanning', () => {
  beforeEach(() => {
    mockMapClickIndex = 0;
    process.env.REACT_APP_MAPBOX_ACCESS_TOKEN = 'test-mapbox-token';
    window.localStorage.clear();
    listProjectTrajectoriesResponse.mockReset().mockResolvedValue({ data: { project_id: null, workspace_generation: 0, routes: [] } });
    getProjectTrajectoryResponse.mockReset();
    saveProjectTrajectoryResponse.mockReset();
    saveProjectTrajectorySourceResponse.mockReset();
    getProjectTrajectorySourceResponse.mockReset();
    resetTrajectoryMissionPolicy();
    getOriginResponse.mockResolvedValue({ data: { lat: null, lon: null } });
    getSwarmTrajectoryElevationBatch.mockImplementation(async (points) => ({
      success: true,
      results: points.map((point) => ({ ...point, status: 'ok', elevation_m: 0, source: 'backend' })),
    }));
    getSwarmClusterStatus.mockResolvedValue({
      clusters: [
        {
          leader_id: 1,
          follower_count: 2,
          follower_ids: [2, 3],
          issues: [],
          advisories: [],
        },
      ],
    });
    getSwarmTrajectoryPolicy.mockResolvedValue({ success: true, policy: {} });
    uploadSwarmTrajectory.mockResolvedValue({ success: true, message: 'uploaded' });
  });

  afterAll(() => {
    process.env.REACT_APP_MAPBOX_ACCESS_TOKEN = originalMapboxToken;
    resetTrajectoryMissionPolicy();
  });

  afterEach(() => {
    window.innerWidth = 1024;
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  it('moves from an empty planner to draft and then ready posture as waypoints are authored', async () => {
    render(
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <TrajectoryPlanning />
      </MemoryRouter>
    );

    await waitFor(() => expect(getSwarmTrajectoryPolicy).toHaveBeenCalled());

    expect(screen.getByText('Not ready')).toBeInTheDocument();
    expect(screen.getByText('No path yet')).toBeInTheDocument();
    expect(screen.getByText('Top leaders • Global MSL')).toBeInTheDocument();
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('0');
    expect(screen.getByTestId('trajectory-segment-review')).toHaveTextContent('0');
    expect(screen.getByText('Author top-leader path')).toBeInTheDocument();
    expect(screen.getByText(/Waypoint 1 anchors route-entry delay and heading/i)).toBeInTheDocument();
    expect(screen.getByText(/all current waypoints use direct msl altitude input/i)).toBeInTheDocument();
    expect(screen.getByText(/Waypoint 1 will define route-entry delay and heading/i)).toBeInTheDocument();
    expect(screen.getByText(/authored in global latitude\/longitude with stored MSL altitude/i)).toBeInTheDocument();
    expect(screen.getByText(/instantaneous global position using the current swarm offsets/i)).toBeInTheDocument();

    fireEvent.click(screen.getByText('Toggle Add'));
    fireEvent.click(screen.getByTestId('mock-map'));
    fireEvent.click(await screen.findByText('Confirm waypoint 1'));

    await waitFor(() => {
      expect(screen.getAllByText('Draft only').length).toBeGreaterThan(0);
    });
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('1');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"headingMode":"manual"');

    fireEvent.click(screen.getByText('Toggle Add'));
    fireEvent.click(screen.getByTestId('mock-map'));
    fireEvent.click(await screen.findByText('Confirm waypoint 2'));

    await waitFor(() => {
      expect(screen.getAllByText('Ready to process').length).toBeGreaterThan(0);
    });

    expect(screen.getByText('2 waypoints')).toBeInTheDocument();
    expect(screen.getAllByText(/1 speed-driven leg/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/1 terrain-assisted waypoint/i)).toBeInTheDocument();
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('2');
    expect(screen.getByTestId('trajectory-segment-review')).toHaveTextContent('1');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"altitudeReference":"agl"');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"targetAgl":120');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"terrainSource":"backend"');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"terrainError":""');
  });

  it('uses the compact workflow brief on small viewports so the map stays primary', async () => {
    window.innerWidth = 640;

    render(
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <TrajectoryPlanning />
      </MemoryRouter>
    );

    await waitFor(() => expect(getSwarmTrajectoryPolicy).toHaveBeenCalled());

    expect(screen.getByText('Route review & policy', { selector: 'span' })).toBeInTheDocument();
    expect(screen.getByText(/No route yet .* Not ready/i)).toBeInTheDocument();
    expect(screen.getByTestId('trajectory-toolbar')).toBeInTheDocument();
  });

  it('hydrates planner policy from the backend runtime contract', async () => {
    getSwarmTrajectoryPolicy.mockResolvedValue({
      success: true,
      policy: {
        speed: {
          optimal_max: 10,
          absolute_max: 16,
        },
      },
    });

    render(
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <TrajectoryPlanning />
      </MemoryRouter>
    );

    await waitFor(() => expect(getSwarmTrajectoryPolicy).toHaveBeenCalled());
    await waitFor(() => expect(TRAJECTORY_SPEED_POLICY.ABSOLUTE_MAX).toBe(16));
    expect(TRAJECTORY_SPEED_POLICY.OPTIMAL_MAX).toBe(10);
  });

  it('refreshes terrain context when a waypoint is moved and preserves target AGL intent', async () => {
    getSwarmTrajectoryElevationBatch.mockImplementation(async (points) => ({
      success: true,
      results: points.map((point) => ({ ...point, status: 'ok', elevation_m: 85, source: 'backend' })),
    }));

    render(
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <TrajectoryPlanning />
      </MemoryRouter>
    );

    await waitFor(() => expect(getSwarmTrajectoryPolicy).toHaveBeenCalled());

    fireEvent.click(screen.getByText('Toggle Add'));
    fireEvent.click(screen.getByTestId('mock-map'));
    fireEvent.click(await screen.findByText('Confirm waypoint 1'));

    fireEvent.click(screen.getByText('Toggle Add'));
    fireEvent.click(screen.getByTestId('mock-map'));
    fireEvent.click(await screen.findByText('Confirm waypoint 2'));

    fireEvent.click(screen.getByRole('button', { name: /refresh terrain on waypoint 2/i }));

    const expectedArrivalTime = suggestOptimalTime(
      {
        latitude: 35.7262,
        longitude: 51.2721,
        altitude: 150,
        timeFromStart: 12,
      },
      {
        latitude: 35.73,
        longitude: 51.28,
      },
      8,
      205
    );

    await waitFor(() => {
      expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"groundElevation":85');
    });

    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"targetAgl":120');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"altitude":205');
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent(`"timeFromStart":${expectedArrivalTime}`);
    expect(screen.getByTestId('waypoint-panel-state')).toHaveTextContent('"terrainAccurate":true');
  });

  it('offers a direct handoff into Swarm Trajectory after assigning the current leader path', async () => {
    render(
      <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <TrajectoryPlanning />
      </MemoryRouter>
    );

    await waitFor(() => expect(getSwarmTrajectoryPolicy).toHaveBeenCalled());

    fireEvent.click(screen.getByText('Toggle Add'));
    fireEvent.click(screen.getByTestId('mock-map'));
    fireEvent.click(await screen.findByText('Confirm waypoint 1'));

    fireEvent.click(screen.getByText('Toggle Add'));
    fireEvent.click(screen.getByTestId('mock-map'));
    fireEvent.click(await screen.findByText('Confirm waypoint 2'));

    fireEvent.click(screen.getByRole('button', { name: /assign to cluster/i }));
    fireEvent.click(await screen.findByRole('button', { name: /submit transfer/i }));

    expect(await screen.findByRole('button', { name: /open swarm trajectory/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /stay in planner/i })).toBeInTheDocument();
  });

  const draft = [
    { id: 'a', name: 'Waypoint 1', latitude: 0, longitude: 0, altitude: 100, timeFromStart: 5, timingMode: 'manual_time', headingMode: 'manual', heading: 0, altitudeReference: 'msl' },
    { id: 'b', name: 'Waypoint 2', latitude: 0.001, longitude: 0, altitude: 100, timeFromStart: 30, timingMode: 'auto_speed', preferredSpeed: 5, headingMode: 'auto', altitudeReference: 'msl' },
    { id: 'c', name: 'Waypoint 3', latitude: 0.002, longitude: 0, altitude: 100, timeFromStart: 60, timingMode: 'auto_speed', preferredSpeed: 5, headingMode: 'auto', altitudeReference: 'msl' },
  ];
  const renderEditor = (props) => render(
    <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
      <TrajectoryPlanning {...props} />
    </MemoryRouter>
  );

  const project = { project_id: 'p1', workspace_generation: 6 };
  const existing = {
    name: 'Survey',
    route: { format: 'planner-v1', note: 'reviewed', waypoints: draft.map(point => ({ ...point, extension: true })) },
    layout: null, source: { name: 'original.csv', sha256: 'a'.repeat(64), size_bytes: 3 }, outputs: { processed: [], plots: [{ name: 'preview.jpg' }], session: null },
    summary: { waypoint_count: 3 },
  };
  const indexRow = { resource_id: 'default', name: 'Survey', revision: 3, waypoint_count: 3 };
  function projectLibrary(rows = [indexRow]) {
    listProjectTrajectoriesResponse.mockResolvedValue({ data: { ...project, routes: rows } });
    getProjectTrajectoryResponse.mockResolvedValue({ data: { ...project, resource_id: 'default',
      trajectory_revision: 3, trajectory: existing } });
    saveProjectTrajectoryResponse.mockImplementation(async body => ({ data: { ...project,
      resource_id: body.resource_id, trajectory: body.trajectory, trajectory_revision: body.expected_revision + 1 } }));
    saveProjectTrajectorySourceResponse.mockImplementation(async (body, file) => ({ data: { ...project,
      resource_id: body.resource_id, trajectory_revision: body.expected_revision + 1,
      trajectory: { ...body.trajectory, source: { name: file.name, size_bytes: file.size, sha256: 'b'.repeat(64) } },
    } }));
  }
  async function editorDialog(button) {
    fireEvent.click(screen.getByRole('button', { name: button }));
    await waitFor(() => expect(screen.queryByText('Opening project library…')).not.toBeInTheDocument());
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  }
  async function openOnlyProjectRoute() {
    await editorDialog('Open library');
    fireEvent.click(screen.getByRole('button', { name: 'Load' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  }

  it('saves a named scoped draft in the project while keeping another route intact', async () => {
    projectLibrary();
    renderEditor({ embedded: true, scopedLeaderId: 7, initialWaypoints: draft });
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ridge' } });
    fireEvent.keyDown(screen.getByLabelText('Name'), { key: 'Enter' });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse).toHaveBeenCalledWith({
      ...project, resource_id: expect.stringMatching(/^[0-9a-f-]{36}$/), expected_revision: 0,
      trajectory: expect.objectContaining({ name: 'Ridge', route: expect.objectContaining({
        leader_id: 7, format: 'planner-v1', waypoints: expect.arrayContaining([expect.objectContaining(draft[0])]),
      }) }),
    }, expect.anything());
    expect(new TrajectoryStorage().getAllTrajectories()).toEqual([]);
  });

  it('opens the legacy singleton, preserves its complete original payload on save and keeps edited waypoint extensions', async () => {
    projectLibrary();
    renderEditor({});
    await openOnlyProjectRoute();
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Update Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse.mock.calls[0][0]).toEqual({
      ...project, resource_id: 'default', expected_revision: 3, trajectory: existing,
    });

    listProjectTrajectoriesResponse.mockResolvedValue({ data: { ...project, routes: [{ ...indexRow, revision: 4 }] } });
    fireEvent.click(screen.getByText('Move waypoint 2 up'));
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Update Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const edit = saveProjectTrajectoryResponse.mock.calls[1][0];
    expect(edit.expected_revision).toBe(4);
    expect(edit.trajectory.route).toMatchObject({ note: 'reviewed', waypoints: [{ id: 'b', extension: true }, { id: 'a', extension: true }, { id: 'c', extension: true }] });
    expect(edit.trajectory.outputs).toEqual(existing.outputs);
  });

  it('detaches an imported file from the open project route and keeps its metadata in the new resource', async () => {
    projectLibrary();
    renderEditor({});
    await openOnlyProjectRoute();
    const file = new File([JSON.stringify({ name: 'Survey', metadata: { originNote: 'from file' },
      waypoints: draft.map(point => ({ ...point, external: 'kept' })) })], 'route.json', { type: 'application/json' });
    fireEvent.change(screen.getByLabelText('Import trajectory file'), { target: { files: [file] } });
    expect(await screen.findByText(/Imported Survey as a planner draft/)).toBeInTheDocument();
    await editorDialog('Save draft');
    expect(screen.getByRole('button', { name: 'Save Trajectory' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'File copy' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const [copy, original] = saveProjectTrajectorySourceResponse.mock.calls[0];
    expect(original).toBe(file);
    expect(saveProjectTrajectoryResponse).not.toHaveBeenCalled();
    expect(copy).toMatchObject({ expected_revision: 0, trajectory: { source: null, route: {
      metadata: { originNote: 'from file' }, waypoints: expect.arrayContaining([expect.objectContaining({ external: 'kept' })]),
    }, outputs: { processed: [], plots: [], session: null } } });
    expect(copy.resource_id).not.toBe('default');
  });

  it('saves a new name as a separate project route without inheriting generated file references', async () => {
    projectLibrary();
    renderEditor({});
    await openOnlyProjectRoute();
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Survey copy' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const copy = saveProjectTrajectoryResponse.mock.calls[0][0];
    expect(copy).toMatchObject({ expected_revision: 0, trajectory: { name: 'Survey copy', source: null,
      route: existing.route, outputs: { processed: [], plots: [], session: null } } });
    expect(copy.resource_id).not.toBe('default');
  });

  async function importRoute(name = 'Ridge') {
    const file = new File([JSON.stringify({ name, waypoints: draft })], `${name}.json`, { type: 'application/json' });
    fireEvent.change(screen.getByLabelText('Import trajectory file'), { target: { files: [file] } });
    expect(await screen.findByText(`Imported ${name} as a planner draft.`, { exact: false })).toBeInTheDocument();
    return file;
  }

  it('retries the same original and UUID after an uncertain source save, then uses JSON for edits', async () => {
    projectLibrary([]);
    renderEditor({});
    const file = await importRoute();
    saveProjectTrajectorySourceResponse.mockRejectedValueOnce(new Error('Connection interrupted'));
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Save could not be confirmed');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const [[first, firstFile], [second, secondFile]] = saveProjectTrajectorySourceResponse.mock.calls;
    expect(firstFile).toBe(file);
    expect(secondFile).toBe(file);
    expect(second).toEqual(first);
    listProjectTrajectoriesResponse.mockResolvedValue({ data: { ...project, routes: [
      { ...indexRow, resource_id: second.resource_id, name: 'Ridge', revision: 1 },
    ] } });
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Update Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse.mock.calls[0][0]).toMatchObject({
      resource_id: second.resource_id, expected_revision: 1, trajectory: { source: { name: file.name, size_bytes: file.size } },
    });
    expect(saveProjectTrajectorySourceResponse).toHaveBeenCalledTimes(2);
  });

  it('retains the selected original on a malformed source receipt', async () => {
    projectLibrary([]);
    renderEditor({});
    const file = await importRoute();
    saveProjectTrajectorySourceResponse.mockImplementationOnce(async body => ({ data: { ...project,
      resource_id: body.resource_id, trajectory_revision: 1, trajectory: { ...body.trajectory, source: existing.source },
    } }));
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Save could not be confirmed');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectorySourceResponse.mock.calls[1][1]).toBe(file);
  });

  it('downloads the opened original by exact revision, rejecting mismatched or cancelled downloads', async () => {
    projectLibrary();
    const download = jest.spyOn(TrajectoryStorage.prototype, 'downloadFile').mockImplementation(() => {});
    renderEditor({});
    await openOnlyProjectRoute();
    fireEvent.click(screen.getByRole('button', { name: 'Export route' }));
    const bytes = new Blob(['abc'], { type: 'text/csv' });
    getProjectTrajectorySourceResponse.mockResolvedValueOnce({ data: bytes, headers: { etag: '"other"' } });
    fireEvent.click(screen.getByRole('button', { name: 'Download original' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be verified');
    expect(download).not.toHaveBeenCalled();
    const verified = { data: bytes, headers: { etag: `"${existing.source.sha256}"` } };
    getProjectTrajectorySourceResponse.mockResolvedValueOnce(verified);
    fireEvent.click(screen.getByRole('button', { name: 'Download original' }));
    await waitFor(() => expect(download).toHaveBeenCalledWith(bytes, 'original.csv', 'text/csv'));
    expect(getProjectTrajectorySourceResponse.mock.calls[1][0]).toEqual({ ...project, resource_id: 'default', revision: 3 });
    let finish;
    getProjectTrajectorySourceResponse.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    fireEvent.click(screen.getByRole('button', { name: 'Download original' }));
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await act(async () => finish(verified));
    expect(download).toHaveBeenCalledTimes(1);
  });

  it.each(['clear', 'undo import', 'open browser'])('drops the original on %s and keeps the remaining draft editable', async action => {
    projectLibrary([]);
    await new TrajectoryStorage().saveTrajectory('Browser draft', draft);
    renderEditor({ initialWaypoints: draft });
    await importRoute();
    if (action === 'clear') {
      fireEvent.click(screen.getByRole('button', { name: 'Clear route' }));
      fireEvent.click(screen.getByRole('button', { name: 'Clear Path' }));
      fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    } else if (action === 'undo import') {
      fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    } else {
      await editorDialog('Open library');
      fireEvent.change(screen.getByLabelText('Library'), { target: { value: 'browser' } });
      fireEvent.click(screen.getByRole('button', { name: 'Load' }));
    }
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'New route' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse.mock.calls[0][0].trajectory.source).toBeNull();
    expect(saveProjectTrajectorySourceResponse).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Export route' }));
    expect(screen.queryByRole('button', { name: 'Download original' })).not.toBeInTheDocument();
  });

  it('ignores a file import finishing after the leader editor was replaced', async () => {
    projectLibrary([]);
    let finish;
    jest.spyOn(TrajectoryStorage.prototype, 'importTrajectory').mockImplementationOnce(
      () => new Promise(resolve => { finish = resolve; })
    );
    const { unmount } = renderEditor({ embedded: true, scopedLeaderId: 1 });
    const file = new File(['old source'], 'one.csv');
    fireEvent.change(screen.getByLabelText('Import trajectory file'), { target: { files: [file] } });
    unmount();
    renderEditor({ embedded: true, scopedLeaderId: 2, initialWaypoints: draft });
    await act(async () => finish({ success: true, trajectory: { name: 'Leader one', waypoints: draft } }));
    await editorDialog('Save draft');
    expect(screen.getByLabelText('Name')).toHaveValue('');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Leader two' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse.mock.calls[0][0].trajectory).toMatchObject({ source: null, route: { leader_id: 2 } });
    expect(saveProjectTrajectorySourceResponse).not.toHaveBeenCalled();
  });

  it('checks a lost save receipt by its named resource and updates only the reopened route', async () => {
    projectLibrary([]);
    renderEditor({ initialWaypoints: draft });
    saveProjectTrajectoryResponse.mockRejectedValueOnce(new Error('Connection interrupted'));
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ridge' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Save could not be confirmed');
    const sent = saveProjectTrajectoryResponse.mock.calls[0][0];
    fireEvent.click(screen.getByText('Cancel'));

    // The catalog read can finish before the original write commits.
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ridge' } });
    saveProjectTrajectoryResponse.mockRejectedValueOnce({ response: { status: 409 } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('project or route changed');
    expect(saveProjectTrajectoryResponse.mock.calls[1][0]).toEqual(sent);
    fireEvent.click(screen.getByText('Cancel'));

    listProjectTrajectoriesResponse.mockResolvedValue({ data: { ...project, routes: [
      { ...indexRow, resource_id: sent.resource_id, name: 'Ridge', revision: 1 },
    ] } });
    getProjectTrajectoryResponse.mockResolvedValue({ data: { ...project, resource_id: sent.resource_id,
      trajectory_revision: 1, trajectory: sent.trajectory } });
    await openOnlyProjectRoute();
    expect(getProjectTrajectoryResponse).toHaveBeenCalledWith(sent.resource_id, expect.anything());
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Update Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse.mock.calls[2][0]).toMatchObject({ resource_id: sent.resource_id, expected_revision: 1 });
  });

  it('lets the operator rename a draft when another editor claims its name during save', async () => {
    projectLibrary([]);
    renderEditor({ initialWaypoints: draft });
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ridge' } });
    saveProjectTrajectoryResponse.mockRejectedValueOnce({ response: { status: 409,
      data: { detail: 'A saved route already has this name. Choose another name.' } } });
    listProjectTrajectoriesResponse.mockResolvedValue({ data: { ...project, routes: [{ ...indexRow, name: 'Ridge' }] } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    expect(await screen.findByText(/already uses this name/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save Trajectory' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ridge west' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(saveProjectTrajectoryResponse.mock.calls[1][0]).toMatchObject({
      expected_revision: 0, trajectory: { name: 'Ridge west' },
    });
  });

  it('keeps an in-flight save pinned to the reviewed destination and retains edits on a switched-workspace rejection', async () => {
    projectLibrary([]);
    renderEditor({ initialWaypoints: draft });
    let reject;
    saveProjectTrajectoryResponse.mockImplementationOnce(() => new Promise((_, fail) => { reject = fail; }));
    await editorDialog('Save draft');
    fireEvent.change(screen.getByLabelText('Name'), { target: { value: 'Ridge' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Trajectory' }));
    expect(screen.getByLabelText('Library')).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeDisabled();
    expect(saveProjectTrajectoryResponse.mock.calls[0][0]).toMatchObject(project);
    await act(async () => reject({ response: { status: 409 } }));
    expect(screen.getByRole('alert')).toHaveTextContent('project or route changed');
    expect(screen.getByLabelText('Name')).toHaveValue('Ridge');
    expect(new TrajectoryStorage().getAllTrajectories()).toEqual([]);
  });

  it('keeps the editor draft and reports a conflicting save or a changed workspace', async () => {
    projectLibrary();
    renderEditor({});
    await openOnlyProjectRoute();
    saveProjectTrajectoryResponse.mockRejectedValue({ response: { status: 409 } });
    await editorDialog('Save draft');
    fireEvent.click(screen.getByRole('button', { name: 'Update Trajectory' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/project or route changed/i);
    expect(screen.getByRole('button', { name: 'Update Trajectory' })).toBeDisabled();
    fireEvent.click(screen.getByText('Cancel'));
    listProjectTrajectoriesResponse.mockResolvedValue({ data: { ...project, workspace_generation: 8, routes: [indexRow] } });
    await editorDialog('Save draft');
    expect(screen.getByRole('button', { name: 'Update Trajectory' })).toBeDisabled();
    expect(saveProjectTrajectoryResponse).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('3');
    expect(new TrajectoryStorage().getAllTrajectories()).toEqual([]);
  });

  it('shows a catalog error and opens a same-name browser route only when that location is chosen', async () => {
    await new TrajectoryStorage().saveTrajectory('Survey', draft);
    listProjectTrajectoriesResponse.mockRejectedValue({ response: { status: 403 } });
    renderEditor({});
    await editorDialog('Open library');
    expect(screen.getByRole('alert')).toHaveTextContent('administrator access');
    expect(screen.queryByText('Survey')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText('Library'), { target: { value: 'browser' } });
    fireEvent.click(screen.getByRole('button', { name: 'Load' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    projectLibrary();
    await editorDialog('Save draft');
    expect(screen.getByText(/already uses this name/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save Trajectory' })).toBeDisabled();
    expect(saveProjectTrajectoryResponse).not.toHaveBeenCalled();
  });

  it('ignores a pending project read when the operator changes the library location', async () => {
    projectLibrary();
    let resolve;
    getProjectTrajectoryResponse.mockImplementation(() => new Promise(done => { resolve = done; }));
    renderEditor({});
    await editorDialog('Open library');
    fireEvent.click(screen.getByRole('button', { name: 'Load' }));
    fireEvent.change(screen.getByLabelText('Library'), { target: { value: 'browser' } });
    await act(async () => resolve({ data: { ...project, resource_id: 'default', trajectory_revision: 3, trajectory: existing } }));
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('0');
    expect(screen.getByText('No saved trajectories found.')).toBeInTheDocument();
  });

  it('hydrates the scoped draft once, preserves zero coordinates, and reports edits without resetting history', async () => {
    const onWaypointsChange = jest.fn();
    const { rerender } = renderEditor({ embedded: true, scopedLeaderId: 1, initialWaypoints: draft, onWaypointsChange });
    expect(screen.queryByRole('heading', { name: 'Advanced Route Editor' })).not.toBeInTheDocument();
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('3');
    expect(Number(screen.getByTestId('map-viewport').getAttribute('data-latitude'))).toBeCloseTo(.001);
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-longitude', '0');
    expect(screen.getByRole('button', { name: 'Undo' })).toBeDisabled();

    fireEvent.click(screen.getByText('Move waypoint 2 up'));
    await waitFor(() => expect(onWaypointsChange).toHaveBeenLastCalledWith(expect.arrayContaining([
      expect.objectContaining({ id: 'b', name: 'Waypoint 1', timeFromStart: 5 }),
    ])));
    const reordered = onWaypointsChange.mock.calls.at(-1)[0];
    expect(reordered.map((waypoint) => waypoint.id)).toEqual(['b', 'a', 'c']);
    expect(reordered[0].estimatedSpeed).toBe(0);
    expect(reordered[2].timeFromStart).toBeGreaterThan(reordered[1].timeFromStart);

    rerender(<MemoryRouter><TrajectoryPlanning embedded scopedLeaderId={1} initialWaypoints={[]} onWaypointsChange={onWaypointsChange} /></MemoryRouter>);
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('3');
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }));
    await waitFor(() => expect(onWaypointsChange.mock.calls.at(-1)[0].map((waypoint) => waypoint.id)).toEqual(['a', 'b', 'c']));
    fireEvent.click(screen.getByRole('button', { name: 'Redo' }));
    await waitFor(() => expect(onWaypointsChange.mock.calls.at(-1)[0].map((waypoint) => waypoint.id)).toEqual(['b', 'a', 'c']));
  });

  it('uses a neutral world view for an empty route instead of an arbitrary mission location', () => {
    renderEditor({});
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-latitude', '0');
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-longitude', '0');
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-zoom', '2');
  });

  it('uses configured origin only for an empty draft without replacing its route', async () => {
    getOriginResponse.mockResolvedValue({ data: { lat: 0, lon: 0 } });
    renderEditor({});
    await waitFor(() => expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-zoom', '16'));
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-latitude', '0');
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('0');
  });

  it('does not reset an operator-panned view when configured origin arrives late', async () => {
    let resolveOrigin;
    getOriginResponse.mockImplementationOnce(() => new Promise((resolve) => { resolveOrigin = resolve; }));
    renderEditor({});
    fireEvent.click(screen.getByText('Pan map'));
    await act(async () => { resolveOrigin({ data: { lat: 1, lon: 2 } }); });
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-latitude', '40');
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-longitude', '30');
  });

  it('fits the first late camera reference once, prioritizes it over origin, and never imports it as a draft', async () => {
    let resolveOrigin;
    getOriginResponse.mockImplementationOnce(() => new Promise((resolve) => { resolveOrigin = resolve; }));
    const { rerender } = renderEditor({});
    rerender(<MemoryRouter><TrajectoryPlanning initialMapPoints={[{ latitude: 2, longitude: 3 }, { latitude: 4, longitude: 5 }]} /></MemoryRouter>);
    await act(async () => { resolveOrigin({ data: { lat: 20, lon: 30 } }); });
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-latitude', '3');
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-longitude', '4');
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('0');
    rerender(<MemoryRouter><TrajectoryPlanning initialMapPoints={[{ latitude: 50, longitude: 60 }]} /></MemoryRouter>);
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-latitude', '3');
  });

  it('does not refit a late route reference after the operator navigated the map', () => {
    const { rerender } = renderEditor({});
    fireEvent.click(screen.getByText('Pan map'));
    rerender(<MemoryRouter><TrajectoryPlanning initialMapPoints={[{ latitude: 2, longitude: 3 }]} /></MemoryRouter>);
    expect(screen.getByTestId('map-viewport')).toHaveAttribute('data-latitude', '40');
    expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('0');
  });

  it('does not write a scoped leader draft into the global autosave library', async () => {
    jest.useFakeTimers();
    const autoSave = jest.spyOn(TrajectoryStorage.prototype, 'autoSave');
    renderEditor({ scopedLeaderId: 1, initialWaypoints: draft });
    await act(async () => { await Promise.resolve(); });
    await act(async () => { jest.advanceTimersByTime(60000); });
    expect(autoSave).not.toHaveBeenCalled();
  });

  it('preserves standalone library autosave', async () => {
    jest.useFakeTimers();
    const autoSave = jest.spyOn(TrajectoryStorage.prototype, 'autoSave').mockResolvedValue({ success: true });
    renderEditor({ initialWaypoints: draft });
    await act(async () => { await Promise.resolve(); });
    await act(async () => { jest.advanceTimersByTime(30000); });
    expect(autoSave).toHaveBeenCalledWith(expect.any(Array), expect.any(Object));
  });

  it('locks assignment to its mission leader and acknowledges success without standalone navigation', async () => {
    const onAssigned = jest.fn();
    getSwarmClusterStatus.mockResolvedValue({ clusters: [
      { leader_id: 1, follower_ids: [2], follower_count: 1 },
      { leader_id: 99, follower_ids: [], follower_count: 0 },
    ] });
    renderEditor({ embedded: true, scopedLeaderId: 1, initialWaypoints: draft, onAssigned });
    fireEvent.click(screen.getByRole('button', { name: /assign to cluster/i }));
    await waitFor(() => expect(screen.getByTestId('transfer-clusters')).toHaveTextContent(/^1$/));
    fireEvent.click(screen.getByText('Select unrelated leader'));
    expect(screen.getByTestId('transfer-leader')).toHaveTextContent(/^1$/);
    expect(screen.getByTestId('transfer-lock')).toHaveTextContent(/^1$/);
    fireEvent.click(screen.getByText('Submit transfer'));
    await waitFor(() => expect(onAssigned).toHaveBeenCalledWith(1, expect.objectContaining({ success: true })));
    expect(uploadSwarmTrajectory).toHaveBeenLastCalledWith(1, expect.any(Blob), 'Drone 1.csv');
    expect(screen.queryByRole('button', { name: /open swarm trajectory/i })).not.toBeInTheDocument();
  });

  it.each([
    { terrainAccurate: false },
    { terrainAccurate: undefined },
    { terrainAccurate: true, terrainError: 'Provider unavailable' },
  ])('blocks scoped AGL assignment without verified terrain (%o)', async (terrainContext) => {
    const onAssigned = jest.fn();
    const uploadsBefore = uploadSwarmTrajectory.mock.calls.length;
    renderEditor({ scopedLeaderId: 1, initialWaypoints: draft.map((waypoint) => ({ ...waypoint, altitudeReference: 'agl', ...terrainContext })), onAssigned });
    fireEvent.click(screen.getByRole('button', { name: /assign to cluster/i }));
    await waitFor(() => expect(screen.getByTestId('transfer-clusters')).toHaveTextContent(/^1$/));
    fireEvent.click(screen.getByText('Submit transfer'));
    expect(await screen.findByText(/Resolve terrain elevation for all AGL waypoints/i)).toBeInTheDocument();
    expect(uploadSwarmTrajectory.mock.calls).toHaveLength(uploadsBefore);
    expect(onAssigned).not.toHaveBeenCalled();
  });

  it('does not acknowledge assignment when the server rejects its upload', async () => {
    const onAssigned = jest.fn();
    uploadSwarmTrajectory.mockResolvedValue({ success: false, message: 'Route rejected' });
    renderEditor({ scopedLeaderId: 1, initialWaypoints: draft, onAssigned });
    fireEvent.click(screen.getByRole('button', { name: /assign to cluster/i }));
    await waitFor(() => expect(screen.getByTestId('transfer-clusters')).toHaveTextContent(/^1$/));
    fireEvent.click(screen.getByText('Submit transfer'));
    expect(await screen.findByText('Route rejected')).toBeInTheDocument();
    expect(onAssigned).not.toHaveBeenCalled();
  });

  it('re-resolves legacy verified AGL from the library and cannot assign it when backend terrain is unavailable', async () => {
    const storage = new TrajectoryStorage();
    const onWaypointsChange = jest.fn();
    const uploadsBefore = uploadSwarmTrajectory.mock.calls.length;
    await storage.saveTrajectory('legacy-route', draft.map((waypoint) => ({
      ...waypoint, altitudeReference: 'AGL', targetAgl: 80, groundElevation: 20, terrainAccurate: true,
    })));
    getSwarmTrajectoryElevationBatch.mockResolvedValue({ success: true, results: [] });
    renderEditor({ embedded: true, scopedLeaderId: 1, onWaypointsChange });
    fireEvent.click(screen.getByText('Open library'));
    fireEvent.click(await screen.findByRole('button', { name: 'Load' }));
    await waitFor(() => expect(screen.getByTestId('toolbar-waypoint-count')).toHaveTextContent('3'));
    expect(onWaypointsChange.mock.calls.at(-1)[0]).toEqual(expect.arrayContaining([
      expect.objectContaining({ altitude: 100, altitudeReference: 'agl', terrainAccurate: false, terrainError: 'Terrain elevation unavailable.' }),
    ]));
    fireEvent.click(screen.getByRole('button', { name: /assign to cluster/i }));
    await waitFor(() => expect(screen.getByTestId('transfer-clusters')).toHaveTextContent(/^1$/));
    fireEvent.click(screen.getByText('Submit transfer'));
    expect(await screen.findByText(/Resolve terrain elevation for all AGL waypoints/i)).toBeInTheDocument();
    expect(uploadSwarmTrajectory.mock.calls).toHaveLength(uploadsBefore);
  });
});
