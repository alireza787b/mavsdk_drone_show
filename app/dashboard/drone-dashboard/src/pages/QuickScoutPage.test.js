import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { toast } from 'react-toastify';
import QuickScoutPage from './QuickScoutPage';
import * as sarApi from '../services/sarApiService';
import {
  getFleetConfigResponse,
  getFleetTelemetryResponse,
  getOriginResponse,
  unwrapFleetTelemetryPayload,
} from '../services/gcsApiService';

let mockMapContextValue = {
  provider: 'leaflet',
  isMapboxAvailable: false,
  mapboxToken: '',
};

let mockMapboxCenter = { lat: 37.77, lng: -122.44 };

jest.mock('react-toastify', () => ({
  toast: {
    success: jest.fn(),
    error: jest.fn(),
    info: jest.fn(),
    warning: jest.fn(),
  },
}));

jest.mock('leaflet', () => ({
  divIcon: jest.fn(() => ({})),
}));

jest.mock('react-leaflet', () => ({
  Circle: () => <div data-testid="leaflet-circle" />,
  Marker: ({ children }) => <div data-testid="leaflet-marker">{children}</div>,
  Polygon: () => <div data-testid="leaflet-polygon" />,
  Polyline: () => <div data-testid="leaflet-polyline" />,
  useMap: () => ({ flyTo: jest.fn() }),
}));

jest.mock('../services/sarApiService', () => ({
  computePlan: jest.fn(),
  createPlanningJob: jest.fn(),
  getPlanningJob: jest.fn(),
  cancelPlanningJob: jest.fn(),
  listMissions: jest.fn(),
  revalidateLaunch: jest.fn(),
  launchMission: jest.fn(),
  getMissionWorkspace: jest.fn(),
  getMissionStatus: jest.fn(),
  getMissionHandoff: jest.fn(),
  pauseMission: jest.fn(),
  abortMission: jest.fn(),
  createFinding: jest.fn(),
  getFindings: jest.fn(),
  updateFinding: jest.fn(),
  deleteFinding: jest.fn(),
  batchElevation: jest.fn(),
}));

jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'),
  fetchGcsResource: jest.fn(() => Promise.resolve({ data: {} })),
  getFleetConfigResponse: jest.fn(),
  getFleetTelemetryResponse: jest.fn(),
  getOriginResponse: jest.fn(),
  unwrapFleetTelemetryPayload: jest.fn(),
}));

jest.mock('../contexts/MapContext', () => ({
  useMapContext: () => mockMapContextValue,
}));

jest.mock('../components/map/mapboxRuntime', () => ({ version: 'test' }));
jest.mock('react-map-gl', () => {
  const React = require('react');
  const Map = React.forwardRef(({ children, onClick, onMove }, ref) => {
    React.useImperativeHandle(ref, () => ({
      getMap: () => ({
        getCenter: () => mockMapboxCenter,
        getZoom: () => 12,
        flyTo: jest.fn(),
      }),
    }));
    return (
      <div data-testid="mapbox-map">
        <button
          type="button"
          onClick={() => onMove?.({ viewState: { latitude: 38.01, longitude: -123.02, zoom: 11 } })}
        >
          Move Mapbox
        </button>
        <button
          type="button"
          onClick={() => onClick?.({ lngLat: { lat: 37.55, lng: -122.31 } })}
        >
          Mapbox click
        </button>
        {children}
      </div>
    );
  });
  return {
    __esModule: true,
    default: Map,
    Map,
    Marker: ({ children }) => <div data-testid="mapbox-marker">{children}</div>,
    Source: ({ children }) => <div data-testid="mapbox-source">{children}</div>,
    Layer: () => <div data-testid="mapbox-layer" />,
  };
});

jest.mock('../components/sar/PlanMonitorToggle', () => ({ mode, onModeChange }) => (
  <div>
    <button type="button" onClick={() => onModeChange('plan')}>Plan</button>
    <button type="button" onClick={() => onModeChange('monitor')}>Monitor</button>
    <span data-testid="mode-toggle">{mode}</span>
  </div>
));

jest.mock('../components/sar/MissionStatsBar', () => ({ missionStatus }) => (
  <div data-testid="mission-stats">{missionStatus?.mission_id || 'none'}</div>
));

jest.mock('../components/sar/MissionPlanSidebar', () => (props) => (
  <div data-testid="plan-sidebar">
    <div data-testid="plan-current">{props.currentMissionId || ''}</div>
    <div data-testid="plan-catalog">{props.missionCatalog.length}</div>
    <div data-testid="plan-loading">{String(props.loadingMissionCatalog)}</div>
    <div data-testid="plan-template">{props.missionTemplate}</div>
    <div data-testid="plan-return-behavior">{props.returnBehavior}</div>
    <div data-testid="plan-position-source-mode">{props.positionSourceMode}</div>
    <div data-testid="plan-label">{props.missionLabel}</div>
    <div data-testid="plan-brief">{props.missionBrief}</div>
    <div data-testid="plan-needs-recompute">{String(props.planNeedsRecompute)}</div>
    <div data-testid="plan-launch-ready">{String(props.launchReadiness?.canLaunch ?? false)}</div>
    <div data-testid="plan-target-count">{props.targetHwIds?.length || 0}</div>
    <div data-testid="origin-state">{props.originStatus?.state || ''}</div>
    <div data-testid="origin-message">{props.originStatus?.message || ''}</div>
    <div data-testid="drone-statuses">
      {(props.drones || []).map((drone) => (
        <span key={drone.hw_ID || drone.hw_id}>
          {drone.pos_id ?? drone.pos_ID}:{drone.quickScoutStatus?.label || 'none'}
        </span>
      ))}
    </div>
    <button
      type="button"
      onClick={() => props.onRecoverMission(props.missionCatalog[0]?.mission_id)}
      disabled={!props.missionCatalog.length}
    >
      Recover first mission
    </button>
    <button type="button" onClick={() => props.onMissionProfileChange('detailed_sweep')}>
      Use detailed profile
    </button>
    <button type="button" onClick={() => props.onMissionTemplateChange('last_known_point')}>
      Use last known point
    </button>
    <button type="button" onClick={() => props.onMissionTemplateChange('point_dispatch')}>
      Use point dispatch
    </button>
    <button type="button" onClick={() => props.onMissionTemplateChange('corridor_search')}>
      Use corridor search
    </button>
    <button
      type="button"
      onClick={() => props.onSearchCenterChange({ lat: 37.25, lng: -122.15 })}
    >
      Set search center
    </button>
    <button type="button" onClick={props.onUseMapCenter}>
      Use map center
    </button>
    <button type="button" onClick={() => props.onSearchRadiusChange(180)}>
      Set search radius
    </button>
    <button
      type="button"
      onClick={() => props.onSearchPathChange([
        { lat: 37.25, lng: -122.15 },
        { lat: 37.255, lng: -122.145 },
        { lat: 37.26, lng: -122.14 },
      ])}
    >
      Set corridor path
    </button>
    <button type="button" onClick={() => props.onCorridorWidthChange(110)}>
      Set corridor width
    </button>
    <button type="button" onClick={props.onAppendMapCenterToPath}>
      Add map center
    </button>
    <button type="button" onClick={() => props.onReturnBehaviorChange('hold_position')}>
      Set hold return
    </button>
    <button type="button" onClick={() => props.onPositionSourceModeChange('configured_origin')}>
      Use origin slots
    </button>
    <button type="button" onClick={() => props.onMissionLabelChange('Harbor sweep')}>
      Set mission label
    </button>
    <button type="button" onClick={() => props.onMissionLabelChange('Updated label')}>
      Change mission label
    </button>
    <button type="button" onClick={() => props.onMissionBriefChange('Search quay perimeter')}>
      Set mission brief
    </button>
    <button type="button" onClick={() => props.onDroneToggle(1)}>
      Select drone 1
    </button>
    <button type="button" onClick={props.onComputePlan}>
      Compute plan
    </button>
    <button type="button" onClick={props.onLaunchMission}>
      Launch mission
    </button>
    <button type="button" onClick={props.onStartFreshPlan}>New Search</button>
  </div>
));

jest.mock('../components/sar/MissionMonitorSidebar', () => (props) => (
  <div data-testid="monitor-sidebar">
    <div data-testid="monitor-current">{props.currentMissionId || ''}</div>
    <div data-testid="monitor-catalog">{props.missionCatalog.length}</div>
    <button
      type="button"
      onClick={() => props.onFocusFinding?.({ id: 'finding-1', lat: 37.0, lng: -122.0, summary: 'Dock contact' })}
    >
      Focus finding
    </button>
    <button
      type="button"
      onClick={() => props.onSeedFollowUpFromFinding?.({ id: 'finding-1', lat: 37.0, lng: -122.0, summary: 'Dock contact' })}
    >
      Seed follow-up
    </button>
  </div>
));

jest.mock('../components/sar/MissionActionBar', () => () => <div data-testid="mission-action-bar" />);
jest.mock('../components/sar/CoveragePreview', () => () => <div data-testid="coverage-preview" />);
jest.mock('../components/sar/FindingMarkerSystem', () => () => <div data-testid="finding-marker-system" />);
jest.mock('../components/sar/SearchAreaDrawer', () => {
  const DrawControl = () => <div data-testid="draw-control" />;
  const MapboxSetupInstructions = () => <div data-testid="mapbox-setup" />;
  const MapboxDrawActionBar = () => <div data-testid="mapbox-action-bar" />;
  return {
    __esModule: true,
    default: DrawControl,
    MapboxSetupInstructions,
    MapboxDrawActionBar,
  };
});
jest.mock('../components/trajectory/SearchBar', () => () => <div data-testid="search-bar" />);
jest.mock('../components/map/LeafletMapBase', () => ({ children, onClick }) => (
  <div data-testid="leaflet-map">
    <button
      type="button"
      onClick={() => onClick?.({ latlng: { lat: 37.33, lng: -122.22 } })}
    >
      Map click
    </button>
    {children}
  </div>
));
jest.mock('../components/map/LeafletDrawControl', () => () => <div data-testid="leaflet-draw" />);
jest.mock('../components/map/LeafletCoveragePreview', () => () => <div data-testid="leaflet-coverage" />);
jest.mock('../components/map/LeafletFindingMarkers', () => () => <div data-testid="leaflet-finding" />);
jest.mock('../components/map/MapFallbackBanner', () => () => <div data-testid="map-fallback" />);
jest.mock('../components/map/MapProviderToggle', () => () => <div data-testid="map-provider-toggle" />);

const buildMissionSummary = (overrides = {}) => ({
  mission_id: 'mission-ready',
  mission_label: 'Recovered mission',
  mission_profile: 'rapid_search',
  state: 'ready',
  created_at: 1_700_000_000,
  updated_at: 1_700_000_100,
  started_at: null,
  drone_count: 1,
  pos_ids: [1],
  total_area_sq_m: 1200,
  estimated_coverage_time_s: 180,
  algorithm_used: 'boustrophedon',
  return_behavior: 'return_home',
  total_coverage_percent: 0,
  finding_count: 0,
  latest_command_batch: null,
  ...overrides,
});

const buildWorkspace = (overrides = {}) => {
  const missionId = overrides.mission_id || 'mission-ready';
  const state = overrides.state || 'ready';

  return {
    operation: {
      mission_id: missionId,
      mission_label: 'Recovered mission',
      mission_profile: 'rapid_search',
      mission_brief: 'Recovered operator brief',
      state,
      search_area: {
        type: 'polygon',
        points: [
          { lat: 37.0, lng: -122.0 },
          { lat: 37.001, lng: -122.0 },
          { lat: 37.001, lng: -122.001 },
        ],
        area_sq_m: 1200,
      },
      survey_config: {
        algorithm: 'boustrophedon',
        sweep_width_m: 30,
        overlap_percent: 10,
        cruise_altitude_msl: 50,
        survey_altitude_agl: 40,
        cruise_speed_ms: 10,
        survey_speed_ms: 5,
        use_terrain_following: true,
        camera_interval_s: 2,
      },
      pos_ids: [1],
      plans: [
        {
          hw_id: '1',
          pos_id: 1,
          assigned_area_sq_m: 1200,
          estimated_duration_s: 180,
          total_distance_m: 500,
          waypoints: [{ lat: 37.0, lng: -122.0, alt_msl: 50, speed_ms: 5, sequence: 0 }],
        },
      ],
      total_area_sq_m: 1200,
      estimated_coverage_time_s: 180,
      algorithm_used: 'boustrophedon',
      created_at: 1_700_000_000,
      updated_at: 1_700_000_100,
    },
    status: {
      mission_id: missionId,
      state,
      drone_states: {},
      findings: [],
      total_coverage_percent: state === 'executing' ? 22 : 0,
      elapsed_time_s: state === 'executing' ? 45 : 0,
      started_at: state === 'executing' ? 1_700_000_110 : null,
    },
  };
};

const renderPage = async () => {
  await act(async () => {
    render(<QuickScoutPage />);
  });
};

const flushAsyncState = async () => {
  await act(async () => {
    await Promise.resolve();
  });
};

describe('QuickScoutPage', () => {
  let realConsoleError;

  beforeEach(() => {
    jest.useFakeTimers();
    mockMapContextValue = {
      provider: 'leaflet',
      isMapboxAvailable: false,
      mapboxToken: '',
    };
    mockMapboxCenter = { lat: 37.77, lng: -122.44 };
    jest.spyOn(console, 'warn').mockImplementation(() => {});
    realConsoleError = console.error;
    jest.spyOn(console, 'error').mockImplementation((...args) => {
      if (typeof args[0] === 'string' && args[0].includes('not wrapped in act')) {
        return;
      }
      realConsoleError(...args);
    });

    getFleetTelemetryResponse.mockResolvedValue({ data: {}, headers: {} });
    unwrapFleetTelemetryPayload.mockReturnValue({});
    getFleetConfigResponse.mockResolvedValue({ data: [] });
    getOriginResponse.mockResolvedValue({ data: { lat: null, lon: null } });
    sarApi.computePlan.mockResolvedValue({
      mission_id: 'mission-ready',
      plans: [],
      total_area_sq_m: 1200,
      estimated_coverage_time_s: 180,
      algorithm_used: 'boustrophedon',
    });
    sarApi.createPlanningJob.mockResolvedValue({
      job_id: 'job-ready',
      status: 'succeeded',
      phase: 'complete',
      progress_percent: 100,
      mission_id: 'mission-ready',
      result: {
        mission_id: 'mission-ready',
        plans: [],
        total_area_sq_m: 1200,
        estimated_coverage_time_s: 180,
        algorithm_used: 'boustrophedon',
      },
      warnings: [],
    });
    sarApi.getPlanningJob.mockResolvedValue({
      job_id: 'job-ready',
      status: 'succeeded',
      phase: 'complete',
      progress_percent: 100,
      mission_id: 'mission-ready',
      result: {
        mission_id: 'mission-ready',
        plans: [],
        total_area_sq_m: 1200,
        estimated_coverage_time_s: 180,
        algorithm_used: 'boustrophedon',
      },
      warnings: [],
    });
    sarApi.cancelPlanningJob.mockResolvedValue({
      job_id: 'job-ready',
      status: 'canceled',
      phase: 'canceled',
      progress_percent: 0,
      message: 'Planning canceled',
      warnings: [],
    });
    sarApi.launchMission.mockResolvedValue({
      mission_id: 'mission-ready',
      latest_command_batch: {
        action: 'launch',
        state: 'queued',
        receipt: { command_id: 'command-launch-1' },
      },
      message: 'Mission launch queued',
    });
    sarApi.revalidateLaunch.mockResolvedValue({
      mission_id: 'mission-ready',
      launchable: true,
      token: 'token-ready',
      expires_at: Date.now() / 1000 + 120,
      blockers: [],
      warnings: [],
      slot_errors_m: {},
      message: 'Live revalidation passed',
    });
    sarApi.getMissionStatus.mockResolvedValue({
      mission_id: 'mission-exec',
      state: 'executing',
      drone_states: {},
      findings: [],
      total_coverage_percent: 22,
      elapsed_time_s: 45,
      started_at: 1_700_000_110,
    });
    sarApi.getMissionHandoff.mockResolvedValue({
      mission_id: 'mission-exec',
      brief_text: 'Harbor sweep is executing in searching phase.',
      finding_count: 0,
      reviewed_finding_count: 0,
      unresolved_finding_count: 0,
      evidence_ref_count: 0,
      findings: [],
    });
  });

  afterEach(() => {
    jest.clearAllTimers();
    jest.useRealTimers();
    jest.restoreAllMocks();
    jest.clearAllMocks();
  });

  it('reopens a saved ready mission from the mission catalog', async () => {
    sarApi.listMissions.mockResolvedValue({
      missions: [buildMissionSummary()],
      count: 1,
    });
    sarApi.getMissionWorkspace.mockResolvedValue(buildWorkspace());

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-catalog')).toHaveTextContent('1'));
    fireEvent.click(screen.getByRole('button', { name: 'Recover first mission' }));

    await waitFor(() => {
      expect(sarApi.getMissionWorkspace).toHaveBeenCalledWith('mission-ready');
      expect(screen.getByTestId('plan-current')).toHaveTextContent('mission-ready');
      expect(screen.getByTestId('plan-label')).toHaveTextContent('Recovered mission');
      expect(screen.getByTestId('plan-brief')).toHaveTextContent('Recovered operator brief');
    });
  });

  it('seeds a follow-up plan from a reviewed finding in monitor mode', async () => {
    sarApi.listMissions.mockResolvedValue({
      missions: [buildMissionSummary({ mission_id: 'mission-exec', mission_label: 'Harbor sweep', pos_ids: [1] })],
      count: 1,
    });
    sarApi.getMissionWorkspace.mockResolvedValue(buildWorkspace({
      mission_id: 'mission-exec',
      state: 'executing',
      mission_label: 'Harbor sweep',
      pos_ids: [1],
    }));

    await renderPage();
    await flushAsyncState();

    fireEvent.click(screen.getByRole('button', { name: 'Monitor' }));
    fireEvent.click(screen.getByRole('button', { name: 'Seed follow-up' }));

    await waitFor(() => expect(screen.getByTestId('mode-toggle')).toHaveTextContent('plan'));
    expect(screen.getByTestId('plan-template')).toHaveTextContent('last_known_point');
    expect(screen.getByTestId('plan-label')).toHaveTextContent('Harbor sweep follow-up');
    expect(screen.getByTestId('plan-brief')).toHaveTextContent('Follow-up search seeded from finding: Dock contact.');
  });

  it('auto-recovers an active mission into monitor mode after refresh', async () => {
    sarApi.listMissions.mockResolvedValue({
      missions: [buildMissionSummary({ mission_id: 'mission-exec', state: 'executing' })],
      count: 1,
    });
    sarApi.getMissionWorkspace.mockResolvedValue(buildWorkspace({
      mission_id: 'mission-exec',
      state: 'executing',
    }));

    await renderPage();
    await flushAsyncState();

    await waitFor(() => {
      expect(sarApi.getMissionWorkspace).toHaveBeenCalledWith('mission-exec');
      expect(screen.getByTestId('monitor-sidebar')).toBeInTheDocument();
      expect(screen.getByTestId('monitor-current')).toHaveTextContent('mission-exec');
    });

    expect(sarApi.getFindings).not.toHaveBeenCalled();
  });

  it('includes the configured return behavior when computing a plan', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Set hold return' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set mission label' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set mission brief' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          return_behavior: 'hold_position',
          mission_label: 'Harbor sweep',
          mission_brief: 'Search quay perimeter',
          mission_profile: 'rapid_search',
        })
      )
    );
    expect(screen.getByTestId('plan-return-behavior')).toHaveTextContent('hold_position');
    expect(screen.getByTestId('plan-label')).toHaveTextContent('Harbor sweep');
    expect(screen.getByTestId('plan-brief')).toHaveTextContent('Search quay perimeter');
  });

  it('sends configured-origin staged planning mode when selected', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use origin slots' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          position_source_mode: 'configured_origin',
        })
      )
    );
    expect(screen.getByTestId('plan-position-source-mode')).toHaveTextContent('configured_origin');
  });

  it('does not mark configured or stale GPS rows as live for QuickScout planning', async () => {
    const now = Date.now();
    getFleetConfigResponse.mockResolvedValue({
      data: [
        { hw_id: '1', pos_id: 1 },
        { hw_id: '2', pos_id: 2 },
      ],
    });
    getFleetTelemetryResponse.mockResolvedValue({
      data: {
        '1': {
          hw_ID: '1',
          hw_id: '1',
          pos_id: 1,
          position_lat: 37.0,
          position_long: -122.0,
          global_position_valid: true,
          global_position_age_ms: 120_000,
          update_time: now,
          timestamp: now,
          heartbeat_last_seen: now,
        },
      },
      headers: {},
    });
    unwrapFleetTelemetryPayload.mockImplementation((payload) => payload);
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => {
      expect(screen.getByTestId('drone-statuses')).toHaveTextContent('1:Stale GPS');
      expect(screen.getByTestId('drone-statuses')).toHaveTextContent('2:Offline');
      expect(screen.getByTestId('drone-statuses')).not.toHaveTextContent('1:Live GPS');
      expect(screen.getByTestId('drone-statuses')).not.toHaveTextContent('2:Live GPS');
    });
  });

  it('shows configured-origin missing state when no origin is set', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    getOriginResponse.mockResolvedValue({ data: { lat: null, lon: null } });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use origin slots' }));

    await waitFor(() => {
      expect(screen.getByTestId('origin-state')).toHaveTextContent('missing');
      expect(screen.getByTestId('origin-message')).toHaveTextContent('Set an origin before using Origin Slots.');
    });
  });

  it('suggests Origin Slots when Live GPS planning has no connected drone position', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });
    sarApi.createPlanningJob.mockRejectedValue({
      response: {
        data: {
          detail: {
            code: 'quickscout_position_unavailable',
            message: 'No fresh valid drone global positions are available for QuickScout planning.',
          },
        },
      },
    });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(
      expect.stringContaining('Use Origin Slots to draft from the configured launch origin')
    ));
  });

  it('sends a point-centered request for last known point missions', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use last known point' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set search center' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set search radius' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          mission_template: 'last_known_point',
          search_area: expect.objectContaining({
            type: 'point',
            center: { lat: 37.25, lng: -122.15 },
            radius_m: 180,
          }),
        })
      )
    );
    expect(sarApi.createPlanningJob.mock.calls[0][0].search_area.area_sq_m).toBeCloseTo(Math.PI * 180 * 180, 6);
    expect(screen.getByTestId('plan-template')).toHaveTextContent('last_known_point');
  });

  it('uses the live Mapbox map center when seeding point missions', async () => {
    mockMapContextValue = {
      provider: 'mapbox',
      isMapboxAvailable: true,
      mapboxToken: 'token',
    };
    mockMapboxCenter = { lat: 37.8123, lng: -122.4567 };
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('mapbox-map')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use last known point' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Use map center' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set search radius' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          mission_template: 'last_known_point',
          search_area: expect.objectContaining({
            type: 'point',
            center: { lat: 37.8123, lng: -122.4567 },
            radius_m: 180,
          }),
        })
      )
    );
  });

  it('uses map clicks to set last-known point missions', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use last known point' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Map click' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          mission_template: 'last_known_point',
          search_area: expect.objectContaining({
            type: 'point',
            center: { lat: 37.33, lng: -122.22 },
          }),
        })
      )
    );
  });

  it('sends a point-dispatch request with operator-selected destination', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use point dispatch' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set search center' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          mission_template: 'point_dispatch',
          search_area: expect.objectContaining({
            type: 'point',
            center: { lat: 37.25, lng: -122.15 },
            area_sq_m: 0,
          }),
        })
      )
    );
  });

  it('sends a corridor-search request with route geometry and width', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });

    await renderPage();
    await flushAsyncState();

    await waitFor(() => expect(screen.getByTestId('plan-sidebar')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Use corridor search' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set corridor path' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Set corridor width' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() =>
      expect(sarApi.createPlanningJob).toHaveBeenCalledWith(
        expect.objectContaining({
          mission_template: 'corridor_search',
          search_area: expect.objectContaining({
            type: 'line',
            corridor_width_m: 110,
            path: [
              { lat: 37.25, lng: -122.15 },
              { lat: 37.255, lng: -122.145 },
              { lat: 37.26, lng: -122.14 },
            ],
          }),
        })
      )
    );
    expect(sarApi.createPlanningJob.mock.calls[0][0].search_area.area_sq_m).toBeGreaterThan(0);
    expect(screen.getByTestId('plan-template')).toHaveTextContent('corridor_search');
  });

  it('lets operators cancel an active planning job from the progress dialog', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });
    sarApi.createPlanningJob.mockResolvedValue({
      job_id: 'job-running',
      status: 'running',
      phase: 'computing_coverage',
      progress_percent: 42,
      message: 'Computing coverage tracks.',
      warnings: [],
    });
    sarApi.getPlanningJob.mockImplementation(() => new Promise(() => {}));
    sarApi.cancelPlanningJob.mockResolvedValue({
      job_id: 'job-running',
      status: 'canceled',
      phase: 'canceled',
      progress_percent: 42,
      message: 'Planning canceled',
      warnings: [],
    });

    await renderPage();
    await flushAsyncState();

    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Compute QuickScout Plan' })).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText('Computing coverage tracks.')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    await waitFor(() => expect(sarApi.cancelPlanningJob).toHaveBeenCalledWith('job-running'));
  });

  it.each(['current', 'missing'])('reviews the saved mission with %s cached telemetry before dispatch', async (state) => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    getFleetTelemetryResponse.mockResolvedValue({
      data: {
        '1': {
          hw_ID: '1',
          hw_id: '1',
          pos_id: 1,
          position_lat: 37.0,
          position_long: -122.0,
          update_time: Date.now(),
          timestamp: Date.now(),
          heartbeat_last_seen: Date.now(),
          last_seen: Date.now(),
          readiness_status: 'ready',
          readiness_summary: 'Ready to fly',
          is_ready_to_arm: true,
          is_armed: false,
          readiness_checks: [],
          preflight_blockers: [],
          preflight_warnings: [],
          status_messages: [],
        },
      },
    });
    if (state === 'missing') getFleetTelemetryResponse.mockResolvedValue({ data: {} });
    unwrapFleetTelemetryPayload.mockImplementation((payload) => payload);
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });
    sarApi.createPlanningJob.mockResolvedValue({
      job_id: 'job-ready',
      status: 'succeeded',
      phase: 'complete',
      progress_percent: 100,
      mission_id: 'mission-ready',
      warnings: [],
      result: {
        mission_id: 'mission-ready',
        plans: [
          {
            hw_id: '1',
            pos_id: 1,
            assigned_area_sq_m: 1200,
            estimated_duration_s: 180,
            total_distance_m: 500,
            waypoints: [{ lat: 37.0, lng: -122.0, alt_msl: 50, speed_ms: 5, sequence: 0 }],
          },
        ],
        total_area_sq_m: 1200,
        estimated_coverage_time_s: 180,
        algorithm_used: 'boustrophedon',
      },
    });

    await renderPage();
    await flushAsyncState();

    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() => expect(screen.getByTestId('plan-target-count')).toHaveTextContent('1'));
    await waitFor(() => expect(screen.getByTestId('plan-launch-ready')).toHaveTextContent('true'));
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    fireEvent.click(screen.getByRole('button', { name: 'Launch mission' }));

    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review QuickScout Launch' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Launch Mission' }));

    await waitFor(() => expect(sarApi.launchMission).toHaveBeenCalledWith('mission-ready'));
  });

  it('revalidates configured-origin plans before launch dispatch', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    getFleetTelemetryResponse.mockResolvedValue({
      data: {
        '1': {
          hw_ID: '1',
          hw_id: '1',
          pos_id: 1,
          position_lat: 37.0,
          position_long: -122.0,
          update_time: Date.now(),
          timestamp: Date.now(),
          heartbeat_last_seen: Date.now(),
          last_seen: Date.now(),
          readiness_status: 'ready',
          readiness_summary: 'Ready to fly',
          is_ready_to_arm: true,
          is_armed: false,
          readiness_checks: [],
          preflight_blockers: [],
          preflight_warnings: [],
          status_messages: [],
        },
      },
    });
    unwrapFleetTelemetryPayload.mockImplementation((payload) => payload);
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });
    sarApi.createPlanningJob.mockResolvedValue({
      job_id: 'job-staged',
      status: 'succeeded',
      phase: 'complete',
      progress_percent: 100,
      mission_id: 'mission-staged',
      warnings: [],
      result: {
        mission_id: 'mission-staged',
        plans: [
          {
            hw_id: '1',
            pos_id: 1,
            assigned_area_sq_m: 1200,
            estimated_duration_s: 180,
            total_distance_m: 500,
            waypoints: [{ lat: 37.0, lng: -122.0, alt_msl: 50, speed_ms: 5, sequence: 0 }],
          },
        ],
        total_area_sq_m: 1200,
        estimated_coverage_time_s: 180,
        algorithm_used: 'boustrophedon',
        position_source_mode: 'configured_origin',
        requires_revalidation: true,
        launchable: false,
      },
    });
    sarApi.revalidateLaunch.mockResolvedValue({
      mission_id: 'mission-staged',
      launchable: true,
      token: 'token-staged',
      blockers: [],
      warnings: [],
      slot_errors_m: { 1: 0 },
      message: 'Live revalidation passed',
    });

    await renderPage();
    await flushAsyncState();

    fireEvent.click(screen.getByRole('button', { name: 'Use origin slots' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() => expect(screen.getByTestId('plan-launch-ready')).toHaveTextContent('true'));
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    fireEvent.click(screen.getByRole('button', { name: 'Launch mission' }));

    await waitFor(() => expect(screen.getByRole('dialog', { name: 'Review QuickScout Launch' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Launch Mission' }));

    await waitFor(() => expect(sarApi.revalidateLaunch).toHaveBeenCalledWith('mission-staged'));
    await waitFor(() => expect(sarApi.launchMission).toHaveBeenCalledWith('mission-staged', { revalidationToken: 'token-staged' }));
  });

  it('marks the launch package stale when planning inputs change after compute', async () => {
    getFleetConfigResponse.mockResolvedValue({
      data: [{ hw_id: '1', pos_id: 1 }],
    });
    sarApi.listMissions.mockResolvedValue({ missions: [], count: 0 });
    sarApi.createPlanningJob.mockResolvedValue({
      job_id: 'job-ready',
      status: 'succeeded',
      phase: 'complete',
      progress_percent: 100,
      mission_id: 'mission-ready',
      warnings: [],
      result: {
        mission_id: 'mission-ready',
        plans: [
          {
            hw_id: '1',
            pos_id: 1,
            assigned_area_sq_m: 1200,
            estimated_duration_s: 180,
            total_distance_m: 500,
            waypoints: [{ lat: 37.0, lng: -122.0, alt_msl: 50, speed_ms: 5, sequence: 0 }],
          },
        ],
        total_area_sq_m: 1200,
        estimated_coverage_time_s: 180,
        algorithm_used: 'boustrophedon',
      },
    });
    getFleetTelemetryResponse.mockResolvedValue({
      data: {
        '1': {
          hw_ID: '1',
          hw_id: '1',
          pos_id: 1,
          position_lat: 37.0,
          position_long: -122.0,
          last_seen: Date.now(),
          readiness_status: 'ready',
          readiness_summary: 'Ready to fly',
          is_ready_to_arm: true,
          is_armed: false,
          readiness_checks: [],
          preflight_blockers: [],
          preflight_warnings: [],
          status_messages: [],
        },
      },
    });
    unwrapFleetTelemetryPayload.mockImplementation((payload) => payload);

    await renderPage();
    await flushAsyncState();

    fireEvent.click(screen.getByRole('button', { name: 'Select drone 1' }));
    await flushAsyncState();
    fireEvent.click(screen.getByRole('button', { name: 'Compute plan' }));

    await waitFor(() => {
      expect(screen.getByTestId('plan-needs-recompute')).toHaveTextContent('false');
      expect(screen.getByTestId('plan-target-count')).toHaveTextContent('1');
    });

    fireEvent.click(screen.getByRole('button', { name: 'Change mission label' }));

    await waitFor(() => {
      expect(screen.getByTestId('plan-needs-recompute')).toHaveTextContent('true');
    });
  });
});
