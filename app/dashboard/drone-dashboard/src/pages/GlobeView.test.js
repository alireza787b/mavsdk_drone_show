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
import { getBackendURL } from '../config/apiConfig';
import { displaySnapshotKey, publishDisplaySnapshot, readDisplaySnapshot } from '../features/fleet-overview/fleetDisplay';
import { GIT_BRANCH, GIT_REPO } from '../version';

jest.mock('../components/Globe', () => ({
  __esModule: true,
  default: ({ drones }) => <div data-testid="globe-scene">{drones.length} drones in 3D scene</div>,
}));

jest.mock('../components/GlobeMapView', () => ({
  __esModule: true,
  default: ({ drones, selectedDroneId, showTrajectories, onToggleTrajectories }) => <div data-testid="globe-map">
    {drones.length} drones on map, inspecting {selectedDroneId}
    <label><input type="checkbox" checked={showTrajectories} onChange={onToggleTrajectories} /> Paths</label>
  </div>,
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

jest.mock('../components/AircraftSoftwareStatus', () => () => 'Software');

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
    getFleetTelemetryResponse.mockResolvedValue({ data: {} });
    fetchGcsResource.mockResolvedValue({ data: {} });
    unwrapFleetTelemetryPayload.mockImplementation((payload) => payload);
    localStorage.clear();
    localStorage.setItem('mds:globe-view', 'map');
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

  test('a first visit starts in Map and remembers Scene when chosen', async () => {
    localStorage.removeItem('mds:globe-view');
    getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: '1' }] });
    renderGlobe();
    expect(await screen.findByTestId('globe-map')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Scene' }));
    expect(await screen.findByTestId('globe-scene')).toBeVisible();
    expect(localStorage.getItem('mds:globe-view')).toBe('3d');
  });

  test('keeps recent aircraft paths off until the operator enables them', async () => {
    getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: '1' }] });
    renderGlobe();
    const toggle = await screen.findByLabelText('Paths');
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    expect(toggle).toBeChecked();
  });

  test('restores Map with no inspector and keeps hardware selected when switching to Scene', async () => {
    getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: '1', pos_id: 7 }] });
    renderGlobe();
    expect(await screen.findByTestId('globe-map')).toHaveTextContent('1 drones on map');
    expect(screen.queryByLabelText('Aircraft inspector')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Select P7 · H1/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Scene' }));
    expect(screen.getByTestId('globe-scene')).toHaveTextContent('1 drones in 3D scene');
    expect(screen.getByLabelText('Aircraft inspector')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Close aircraft details' }));
    expect(screen.queryByLabelText('Aircraft inspector')).toBeNull();
  });

  test('roster height toggling and exiting fullscreen leave inspection closed', async () => {
    getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: '1', pos_id: 7 }] });
    renderGlobe();
    fireEvent.click(await screen.findByRole('button', { name: /REL · Show altitude/ }));
    expect(screen.getByLabelText('MSL altitude')).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Fullscreen' }));
    expect(screen.getByRole('button', { name: 'Exit fullscreen' })).toBeVisible();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.getByRole('button', { name: 'Fullscreen' })).toBeVisible();
    expect(screen.queryByLabelText('Aircraft inspector')).toBeNull();
  });

  test('copies the display once, including explicit recipient IDs, without writing command choices', async () => {
    getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: '1', pos_id: 7 }, { hw_id: '2', pos_id: 1 }] });
    const key = displaySnapshotKey(getBackendURL(), 'unknown', '');
    publishDisplaySnapshot(key, { filter: 'selected', selectedIds: ['2'], query: '2', grouped: true });
    const targets = 'mds:fleet-targets:v1:test';
    localStorage.setItem(targets, 'reviewed');
    renderGlobe();
    expect(await screen.findByRole('button', { name: /Select P1 · H2/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: /Select P7 · H1/ })).toBeNull();
    expect(screen.getByLabelText('Find aircraft')).toHaveValue('2');
    publishDisplaySnapshot(key, { filter: 'all', selectedIds: ['1'] });
    fireEvent.change(screen.getByLabelText('Find aircraft'), { target: { value: '' } });
    expect(screen.getByLabelText('Show aircraft')).toHaveValue('selected');
    fireEvent.change(screen.getByLabelText('Show aircraft'), { target: { value: 'unavailable' } });
    expect(readDisplaySnapshot(key)).toMatchObject({ filter: 'all', selectedIds: ['1'] });
    expect(localStorage.getItem(targets)).toBe('reviewed');
  });

  test('uses the Globe inspector for any aircraft and opens Swarm intents only for saved members', async () => {
    fetchGcsResource.mockImplementation((route) => Promise.resolve({ data: route === GCS_ROUTE_KEYS.swarmConfig
      ? { assignments: [{ hw_id: 2, follow: 1 }] } : {} }));
    getFleetConfigResponse.mockResolvedValue({ data: [{ hw_id: '1' }, { hw_id: '2' }] });
    const now = Math.floor(Date.now() / 1000);
    getFleetTelemetryResponse.mockResolvedValue({ data: {
      1: { hw_id: '1', update_time: now, landed_state: 2 },
      2: { hw_id: '2', update_time: now, landed_state: 2 },
    } });
    function Location() {
      const location = useLocation();
      return <output aria-label="Location">{JSON.stringify({ path: location.pathname, state: location.state })}</output>;
    }
    renderGlobe(<Location />);
    await screen.findByRole('button', { name: /select.*h1/i });
    fireEvent.contextMenu(screen.getByRole('button', { name: /select.*h1/i }));
    expect(screen.getAllByRole('menuitem')).toHaveLength(1);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Aircraft details' }));
    expect(screen.getByTestId('globe-map')).toHaveTextContent('inspecting 1');

    fireEvent.click(screen.getByRole('button', { name: 'Actions for H2' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Jog…' }));
    expect(JSON.parse(screen.getByLabelText('Location').textContent)).toEqual({
      path: '/swarm-design', state: { aircraftIntent: { id: '2', action: 'jog' } },
    });
  });
});
