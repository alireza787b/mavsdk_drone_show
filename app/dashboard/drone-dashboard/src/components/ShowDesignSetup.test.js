import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ShowDesignSetup from './ShowDesignSetup';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { fetchGcsResource, GCS_ROUTE_KEYS, postGcsResource } from '../services/gcsApiService';

jest.mock('../hooks/useGcsResourcePolling');
jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'), fetchGcsResource: jest.fn(), postGcsResource: jest.fn()
}));
jest.mock('./ShowMetrics', () => ({ __esModule: true, ...jest.requireActual('./ShowMetrics'), default: () => null }));
jest.mock('./ImportSection', () => () => <div>Import controls</div>);
jest.mock('./VisualizationSection', () => () => null);
jest.mock('./ExportSection', () => () => null);
jest.mock('./ShowPlotImage', () => () => null);

const project = { filename: 'show.zip', sha256: 'source', content_revision: 'project-content', drone_count: 5, duration_ms: 32000, has_metrics: true };
const station = { filename: null, sha256: null, content_revision: 'legacy-content', drone_count: 1, duration_ms: null, has_metrics: false };
const snapshot = { project_id: 'project-a', workspace_generation: 7, show_revision: 2, station_revision: 'before',
  project, station, previous: null, matches: false, can_rollback: false };
const design = { source: 'project', project_id: 'project-a', workspace_generation: 7, show_revision: 2,
  package: { available: true, filename: 'show.zip', slots: [] } };
const installed = { package: { available: true, content_revision: 'before' } };
const onRefresh = jest.fn();
const view = (observation = installed) => <MemoryRouter><ShowDesignSetup station={observation}
  revision={0} onRefresh={onRefresh} /></MemoryRouter>;
const openReview = async (data = snapshot) => {
  fetchGcsResource.mockResolvedValue({ data });
  fireEvent.click(screen.getByRole('button', { name: 'Station copy' }));
  const dialog = within(await screen.findByRole('dialog', { name: 'Review station copy' }));
  await dialog.findByText('Station show');
  return dialog;
};
beforeEach(() => {
  jest.clearAllMocks();
  useGcsResourcePolling.mockReturnValue({ data: design });
});

test('reviews both Skybrush copies without inventing duration for the legacy station', async () => {
  render(view());
  expect(fetchGcsResource).not.toHaveBeenCalled();
  const dialog = await openReview();
  expect(dialog.getByText('Aircraft copies')).toBeVisible();
  expect(dialog.getByText('Unverified')).toBeVisible();
  expect(fetchGcsResource).toHaveBeenCalledWith(GCS_ROUTE_KEYS.skybrushShowInstallation, { timeout: 120000 });
  expect(dialog.getByText('show.zip')).toBeVisible();
  expect(dialog.getByText('5 slots · 0:32')).toBeVisible();
  expect(dialog.getByText('1 slot')).toBeVisible();
  expect(dialog.getByText('Installed show')).toBeVisible();
  expect(postGcsResource).not.toHaveBeenCalled();
  postGcsResource.mockResolvedValue({ data: { ...snapshot, station: project, previous: station,
    matches: true, can_rollback: true, station_revision: 'after' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Install on station' }));
  expect(await screen.findByText('Installed on station.')).toBeVisible();
  expect(postGcsResource.mock.calls[0].slice(0, 2)).toEqual([GCS_ROUTE_KEYS.skybrushShowInstallation, {
    action: 'install', project_id: 'project-a', workspace_generation: 7, show_revision: 2, station_revision: 'before'
  }]);
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

test('explicit rollback to empty is available even with no saved project', async () => {
  useGcsResourcePolling.mockReturnValue({ data: { source: 'project', project_id: null, package: { available: false } } });
  render(view());
  expect(screen.getByRole('link', { name: 'Set up Mission Config' })).toBeVisible();
  expect(screen.queryByText('Import controls')).toBeNull();
  const data = { ...snapshot, project_id: null, show_revision: null, project: null, can_rollback: true };
  const dialog = await openReview(data);
  fireEvent.click(dialog.getByRole('radio', { name: 'Restore empty station' }));
  expect(dialog.getByText('The installed show will be removed.')).toBeVisible();
  postGcsResource.mockResolvedValue({ data: { ...data, station: null, station_revision: 'after', can_rollback: false } });
  fireEvent.click(dialog.getByRole('button', { name: 'Restore previous copy' }));
  expect(await screen.findByText('Previous station copy restored.')).toBeVisible();
  expect(postGcsResource.mock.calls[0][1]).toEqual({ action: 'rollback', project_id: null,
    workspace_generation: 7, show_revision: null, station_revision: 'before' });
});

test('background station changes invalidate a review and refreshed reviews require a new choice', async () => {
  const { rerender } = render(view());
  const dialog = await openReview();
  rerender(view({ package: { available: true, content_revision: 'changed' } }));
  expect(dialog.getByRole('button', { name: 'Install on station' })).toBeDisabled();
  fetchGcsResource.mockResolvedValue({ data: { ...snapshot, station_revision: 'changed' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Refresh review' }));
  await waitFor(() => expect(dialog.getByRole('radio', { name: 'Install project show' })).toBeEnabled());
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
  expect(postGcsResource).not.toHaveBeenCalled();
});

test('legacy file-backed setup does not show an installation action', () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...design, source: 'station' } });
  render(view());
  expect(screen.queryByRole('button', { name: 'Station copy' })).toBeNull();
});

test('matching ZIP hash without the reviewed content revision is unconfirmed', async () => {
  render(view());
  const dialog = await openReview();
  const changed = { ...snapshot, station: { ...project, content_revision: 'unexpected' }, previous: station,
    matches: true, can_rollback: true, station_revision: 'after' };
  fetchGcsResource.mockResolvedValue({ data: changed });
  postGcsResource.mockResolvedValue({ data: changed });
  fireEvent.click(dialog.getByRole('button', { name: 'Install on station' }));
  expect(await dialog.findByText(/Update unconfirmed/)).toBeVisible();
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
  expect(screen.queryByText('Installed on station.')).toBeNull();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});

test('legacy rollback confirms the reviewed content revision, not a missing ZIP hash', async () => {
  render(view());
  const matching = { ...snapshot, station: project, previous: station, matches: true, can_rollback: true };
  const dialog = await openReview(matching);
  fireEvent.click(dialog.getByRole('radio', { name: 'Restore previous copy' }));
  const changed = { ...matching, station: { ...station, content_revision: 'different-legacy' },
    matches: false, previous: null, can_rollback: false, station_revision: 'after' };
  fetchGcsResource.mockResolvedValue({ data: changed });
  postGcsResource.mockResolvedValue({ data: changed });
  fireEvent.click(dialog.getByRole('button', { name: 'Restore previous copy' }));
  expect(await dialog.findByText(/Update unconfirmed/)).toBeVisible();
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
});
