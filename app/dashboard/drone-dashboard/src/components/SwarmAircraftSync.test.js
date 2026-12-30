import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { useObservationResource } from '../contexts/ObservationContext';
import { resyncFleetConfigurationResponse } from '../services/gcsApiService';
import SwarmFlightRows from './SwarmFlightRows';
import SwarmAircraftSync, { StationSyncCount, SwarmSyncProvider } from './SwarmAircraftSync';

jest.mock('../contexts/ObservationContext', () => ({ useObservationResource: jest.fn() }));
jest.mock('../services/gcsApiService', () => ({ resyncFleetConfigurationResponse: jest.fn() }));
const refresh = jest.fn();
function report(options = {}) {
  useObservationResource.mockReturnValue({ refresh, receivedAtMs: Date.now(),
    response: { data: { heartbeats: [{ hw_id: '2', online: true,
      data_settings: { state: 'current', formation_revision: 'A', can_resync: true }, ...options }] } } });
}
const view = (revision, admin = true, pending = false) => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <SwarmSyncProvider revision={revision} draft admin={admin}>
    <StationSyncCount assignments={[{ hw_id: '2' }]} />
    <SwarmAircraftSync id="2" pending={pending} />
  </SwarmSyncProvider>
</MemoryRouter>;
const badge = label => screen.getByRole('button', { name: `H2 station settings · ${label}` });

test.each([
  [{ online: false }, 'Last seen'],
  [{ data_settings: undefined }, 'Unknown'],
  [{ data_settings: { state: 'review' } }, 'Review'],
])('the station count never calls missing or mismatched evidence synced (%s)', (record, label) => {
  report(record);
  render(view('A'));
  expect(badge(label)).toBeVisible();
  expect(screen.getByText('Station settings · 0/1 confirmed')).toBeVisible();
  expect(screen.queryByText(/settings synced/i)).not.toBeInTheDocument();
});

test('saving a draft leaves station evidence intact, Apply invalidates the old receipt until matching readback', async () => {
  report();
  const utils = render(view('A'));
  expect(badge('Synced')).toBeVisible();
  expect(screen.getByText('Station settings synced · 1/1')).toBeVisible();
  utils.rerender(view('B'));
  expect(screen.getByText('Settings · 0/1 confirmed · Waiting for aircraft')).toBeVisible();
  fireEvent.click(badge('Pending'));
  expect(screen.getByText(/Draft changes are excluded/)).toBeVisible();
  resyncFleetConfigurationResponse.mockResolvedValue({ data: { results: [{ hw_id: '2', detail: 'Waiting for aircraft.' }] } });
  fireEvent.click(screen.getByRole('button', { name: 'Resync data' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(resyncFleetConfigurationResponse).toHaveBeenCalledWith({ hw_ids: ['2'] }, expect.anything());
  expect(screen.getByText('Pending')).toBeVisible();
  report({ data_settings: { state: 'current', formation_revision: 'B' } });
  utils.rerender(view('B'));
  expect(screen.getByText('Synced')).toBeVisible();
});

test('missing evidence, older stations, lost reports and outstanding live updates cannot show a green badge', () => {
  report({ data_settings: { state: 'current' } });
  const utils = render(view('A'));
  expect(badge('Unknown')).toBeVisible();
  report({ online: false });
  utils.rerender(view('A'));
  expect(badge('Last seen')).toBeVisible();
  report();
  utils.rerender(view('A', false, true));
  fireEvent.click(badge('Pending'));
  expect(screen.queryByRole('button', { name: 'Resync data' })).toBeNull();
});

test('waiting for a leader or retry never erases a matching installation receipt', () => {
  report();
  const roster = (phase, retry, revision = 'A', applied = null) => <SwarmSyncProvider revision={revision}>
    <SwarmFlightRows revision={revision} members={[{ hw_id: '2', callsign: 'WEST', follow: '0', available: true }]}
      nodes={{ 2: { has_session: true, retry_available: retry, report: { phase, applied_revision: applied } } }}
      statuses={{ 2: { label: 'Retry available', tone: 'warning' } }} links={{}} />
  </SwarmSyncProvider>;
  const utils = render(roster('stopped', true));
  expect(screen.getByText('Retry available')).toBeVisible();
  expect(screen.getByRole('button', { name: /station settings · Synced/ })).toBeVisible();
  utils.rerender(roster('stopped', true, 'B'));
  expect(screen.getByRole('button', { name: /station settings · Pending/ })).toBeVisible();
  utils.rerender(roster('acquiring', false));
  expect(screen.getByRole('button', { name: /station settings · Synced/ })).toBeVisible();
  for (const phase of ['holding', 'failed', 'review_required']) {
    utils.rerender(roster(phase, false));
    expect(screen.getByRole('button', { name: /station settings · Synced/ })).toBeVisible();
  }
  utils.rerender(roster('active', false, 'A', 'B'));
  expect(screen.getByRole('button', { name: /station settings · Pending/ })).toBeVisible();
});

test('missing formation readback on an earlier station is not a settings transfer', () => {
  report({ data_settings: { state: 'pending', reason: 'formation_activation' } });
  render(view('A'));
  expect(badge('Unconfirmed')).toBeVisible();
});
