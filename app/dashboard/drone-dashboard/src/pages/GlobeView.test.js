import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';

import GlobeView from './GlobeView';
import {
  fetchGcsResource,
  getFleetConfigResponse,
  getFleetTelemetryResponse,
  unwrapFleetTelemetryPayload,
  GCS_ROUTE_KEYS,
} from '../services/gcsApiService';
import {
  buildGlobeDroneViewModels,
} from '../utilities/globeTelemetryViewModel';
import { GIT_BRANCH, GIT_REPO } from '../version';

jest.mock('../components/Globe', () => ({
  __esModule: true,
  default: ({ drones }) => <div data-testid="globe-scene">{drones.length} drones in 3D scene</div>,
}));

jest.mock('../components/GlobeMapView', () => ({
  __esModule: true,
  default: ({ drones, selectedDroneId }) => <div data-testid="globe-map">{drones.length} drones on map, inspecting {selectedDroneId}</div>,
}));

jest.mock('../components/IdentityDoctrineStrip', () => ({
  __esModule: true,
  default: () => <div data-testid="identity-doctrine" />,
}));

jest.mock('../services/gcsApiService', () => {
  const actual = jest.requireActual('../services/gcsApiService');
  return {
    ...actual,
    buildTelemetryWebSocketUrl: jest.fn(() => 'ws://localhost/ws/telemetry'),
    getFleetConfigResponse: jest.fn(),
    getFleetTelemetryResponse: jest.fn(),
    fetchGcsResource: jest.fn(),
    unwrapFleetTelemetryPayload: jest.fn((payload) => payload),
  };
});

jest.mock('../utilities/globeTelemetryViewModel', () => ({
  buildGlobeDroneViewModels: jest.fn(),
}));

function renderGlobe(children) {
  return render(<MemoryRouter initialEntries={['/globe-view']} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <GlobeView />{children}
  </MemoryRouter>);
}

describe('GlobeView', () => {
  const originalWebSocket = window.WebSocket;

  beforeEach(() => {
    jest.clearAllMocks();
    window.WebSocket = undefined;
    getFleetConfigResponse.mockResolvedValue({ data: [] });
    getFleetTelemetryResponse.mockResolvedValue({ data: { drones: [] } });
    fetchGcsResource.mockResolvedValue({ data: {} });
    unwrapFleetTelemetryPayload.mockImplementation((payload) => payload);
    buildGlobeDroneViewModels.mockReturnValue([]);
  });

  afterAll(() => {
    window.WebSocket = originalWebSocket;
  });

  test('uses the operator shell and compact loading state while telemetry connects', () => {
    getFleetTelemetryResponse.mockReturnValue(new Promise(() => {}));

    renderGlobe();

    expect(screen.getByRole('heading', { name: /fleet map/i })).toBeInTheDocument();
    expect(screen.getByText(/loading telemetry/i)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /map setup/i })).toHaveAttribute(
      'href', `https://github.com/${GIT_REPO}/blob/${GIT_BRANCH}/docs/guides/mapbox-setup.md`,
    );
  });

  test('shows a compact no-targets state for empty telemetry', async () => {
    renderGlobe();

    expect(await screen.findByText(/no telemetry targets/i)).toBeInTheDocument();
    expect(screen.getByText(/no configured or live drones/i)).toBeInTheDocument();
  });

  test('renders 3D scene and selection chips for live drones', async () => {
    buildGlobeDroneViewModels.mockReturnValue([
      {
        hw_id: '1',
        pos_id: 1,
        marker_color: '#ffaa00',
        runtime_indicator_class: 'ready',
      },
    ]);

    renderGlobe();

    expect(await screen.findByTestId('globe-scene')).toHaveTextContent('1 drones in 3D scene');
    expect(screen.getByRole('button', { name: /select.*h1/i })).toBeInTheDocument();
    expect(screen.getByText('1 aircraft')).toBeInTheDocument();
  });

  test('uses the Globe inspector for any aircraft and opens Swarm intents only for saved members', async () => {
    fetchGcsResource.mockImplementation((route) => Promise.resolve({ data: route === GCS_ROUTE_KEYS.swarmConfig
      ? { assignments: [{ hw_id: 2, follow: 1 }] } : {} }));
    buildGlobeDroneViewModels.mockReturnValue([
      { hw_id: '1', pos_id: 1, flightState: 'Airborne' },
      { hw_id: '2', pos_id: 2, flightState: 'Airborne' },
    ]);
    function Location() {
      const location = useLocation();
      return <output aria-label="Location">{JSON.stringify({ path: location.pathname, state: location.state })}</output>;
    }
    renderGlobe(<Location />);
    await screen.findByTestId('globe-scene');
    fireEvent.click(screen.getByRole('button', { name: 'Map View' }));
    fireEvent.contextMenu(screen.getByRole('button', { name: /select.*h1/i }));
    expect(screen.getAllByRole('menuitem')).toHaveLength(1);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
    expect(screen.getByTestId('globe-map')).toHaveTextContent('inspecting 1');

    fireEvent.click(screen.getByRole('button', { name: 'Actions for D2' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Jog…' }));
    expect(JSON.parse(screen.getByLabelText('Location').textContent)).toEqual({
      path: '/swarm-design', state: { aircraftIntent: { id: '2', action: 'jog' } },
    });
  });
});
