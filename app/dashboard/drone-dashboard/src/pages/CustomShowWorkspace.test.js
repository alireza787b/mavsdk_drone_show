import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CustomShowWorkspace from './CustomShowWorkspace';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { fetchGcsResource, GCS_ROUTE_KEYS, importCustomShowResponse, postGcsResource } from '../services/gcsApiService';
jest.mock('../hooks/useGcsResourcePolling');
jest.mock('../contexts/ThemeContext', () => ({ useTheme: () => ({ theme: 'dark' }) }));
jest.mock('../components/CustomShowOperate', () => () => <input aria-label="Persistent operation state" defaultValue="Reviewed targets" />);
jest.mock('../services/gcsApiService', () => ({ ...jest.requireActual('../services/gcsApiService'), fetchGcsResource: jest.fn(), importCustomShowResponse: jest.fn(), postGcsResource: jest.fn() }));
const metadata = { source: 'station', exists: true, filename: 'active.csv', sha256: 'test-revision', row_count: 120,
  duration_sec: 70, elapsed_duration_sec: 70, path_count: 1, max_altitude: 8, preview_exists: true, preview_themes: { light: true, dark: true } };
const mount = route => render(<MemoryRouter initialEntries={[route || '/custom-show']}><CustomShowWorkspace runtimeMode="sitl" /></MemoryRouter>);
beforeEach(() => { jest.clearAllMocks(); useGcsResourcePolling.mockReturnValue({ data: metadata }); });
test('setup uses the actual dark variant and tabs retain operation state', () => {
  mount();
  fireEvent.change(screen.getByLabelText('Persistent operation state'), { target: { value: 'Deliberate selection' } });
  fireEvent.click(screen.getByRole('tab', { name: 'Design / Setup' }));
  expect(screen.getByRole('img')).toHaveAttribute('src', expect.stringContaining('theme=dark'));
  expect(screen.getByText('1:10')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  expect(screen.getByLabelText('Persistent operation state')).toHaveValue('Deliberate selection');
});
test('invalid replacement clears the prior pending file, and loading never launches', async () => {
  mount('/custom-show?tab=setup');
  const input = screen.getByLabelText('CSV file');
  fireEvent.change(input, { target: { files: [new File(['csv'], 'valid.csv')] } });
  expect(screen.getByRole('button', { name: 'Validate & load' })).toBeEnabled();
  fireEvent.change(input, { target: { files: [new File(['wrong'], 'wrong.zip')] } });
  expect(screen.queryByRole('button', { name: 'Validate & load' })).not.toBeInTheDocument();
  expect(screen.getByText('Choose a CSV file.')).toBeVisible();
  importCustomShowResponse.mockResolvedValue({ data: { success: true, warnings: ['Source replaced'] } });
  fireEvent.change(input, { target: { files: [new File(['csv'], 'valid.csv')] } });
  fireEvent.click(screen.getByRole('button', { name: 'Validate & load' }));
  await waitFor(() => expect(importCustomShowResponse).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByText(/Imported to station.*Source replaced/)).toBeVisible());
  expect(postGcsResource).not.toHaveBeenCalled();
});
test('legacy light-only preview offers explicit refresh, not a white fallback', async () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, preview_themes: { light: true, dark: false } } });
  postGcsResource.mockResolvedValue({ data: { success: true } });
  mount('/custom-show?tab=setup');
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledTimes(1));
  expect(importCustomShowResponse).not.toHaveBeenCalled();
});
test('a project replacement pins the download, preview and save to the reviewed path', async () => {
  const project = { ...metadata, source: 'project', project_id: 'project-a', workspace_generation: 7,
    show_revision: 2, filename: 'Circle.csv' };
  useGcsResourcePolling.mockImplementation(route => ({ data: route.includes('?view=design') ? project : metadata }));
  mount('/custom-show?tab=setup');
  expect(screen.getByRole('heading', { name: 'Circle.csv' })).toBeVisible();
  for (const url of [screen.getByRole('img').src, screen.getByRole('link', { name: 'Download CSV' }).href]) {
    expect(new URL(url).searchParams.get('project_id')).toBe('project-a');
    expect(new URL(url).searchParams.get('show_revision')).toBe('2');
  }
  fireEvent.change(screen.getByLabelText('CSV file'), { target: { files: [new File(['csv'], 'Curve.csv')] } });
  importCustomShowResponse.mockResolvedValue({ data: { success: true, project_id: 'other-project',
    workspace_generation: 7, show_revision: 3, operational_adoption: false } });
  fireEvent.click(screen.getByRole('button', { name: 'Replace path' }));
  expect(await screen.findByText(/Save unconfirmed/)).toBeVisible();
  const [body, options] = importCustomShowResponse.mock.calls[0];
  expect(Object.fromEntries(['project_id', 'expected_workspace_generation', 'expected_revision'].map(k => [k, body.get(k)])))
    .toEqual({ project_id: 'project-a', expected_workspace_generation: '7', expected_revision: '2' });
  expect(options.params.view).toBe('design');
});
test('empty project design does not display the installed CSV or offer it for download', () => {
  useGcsResourcePolling.mockImplementation(route => ({ data: route.includes('?view=design')
    ? { source: 'project', project_id: 'project-a', workspace_generation: 2, exists: false } : metadata }));
  mount('/custom-show?tab=setup');
  expect(screen.getByText('Import a custom path')).toBeVisible();
  expect(screen.queryByRole('link', { name: 'Download CSV' })).toBeNull();
  expect(screen.queryByRole('img')).toBeNull();
  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  expect(screen.getByText('Path preview')).toBeVisible();
});
test('retrying a project preview reads the project without regenerating an installed image', async () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, source: 'project', project_id: 'p',
    workspace_generation: 1, show_revision: 1 } });
  mount('/custom-show?tab=setup');
  fireEvent.error(screen.getByRole('img'));
  fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
  expect(await screen.findByRole('img')).toBeVisible();
  expect(postGcsResource).not.toHaveBeenCalled();
});

const projectPath = { filename: 'project.csv', duration_sec: 35, sha256: 'p' };
const stationPath = { filename: 'station.csv', duration_sec: 60, sha256: 's' };
const installation = { project_id: 'project-a', workspace_generation: 7, show_revision: 2, station_revision: 'station-a',
  project: projectPath, station: stationPath, previous: null, matches: false, can_rollback: false };
const managedDesign = { ...metadata, ...projectPath, source: 'project', project_id: 'project-a', workspace_generation: 7, show_revision: 2 };
async function openInstallation(snapshot = installation, design = managedDesign) {
  useGcsResourcePolling.mockImplementation(route => ({ data: route.includes('?view=design') ? design : metadata }));
  fetchGcsResource.mockResolvedValue({ data: snapshot });
  mount('/custom-show?tab=setup');
  expect(fetchGcsResource).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Station copy' }));
  expect(await screen.findByText('Station CSV')).toBeVisible();
  return within(screen.getByRole('dialog', { name: 'Review station copy' }));
}
test('installation reviews the station and project copies, sends only reviewed identity and refreshes both views', async () => {
  const dialog = await openInstallation();
  expect(dialog.getByText('Aircraft copies')).toBeVisible();
  expect(dialog.getByText('Unverified')).toBeVisible();
  expect(dialog.getByText('project.csv')).toBeVisible();
  expect(dialog.getByText('station.csv')).toBeVisible();
  expect(dialog.getByText('35 s')).toBeVisible();
  expect(dialog.getByText('60 s')).toBeVisible();
  expect(postGcsResource).not.toHaveBeenCalled();
  postGcsResource.mockResolvedValue({ data: { ...installation, station: projectPath, previous: stationPath, matches: true,
    can_rollback: true, station_revision: 'station-b' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Install on station' }));
  expect(await screen.findByText('Installed on station.')).toBeVisible();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
  expect(postGcsResource.mock.calls[0].slice(0, 2)).toEqual([GCS_ROUTE_KEYS.customShowInstallation, {
    action: 'install', project_id: 'project-a', workspace_generation: 7, show_revision: 2, station_revision: 'station-a' }]);
  expect(useGcsResourcePolling).toHaveBeenCalledWith(GCS_ROUTE_KEYS.customShowInfo, 15000, 1);
  expect(useGcsResourcePolling).toHaveBeenCalledWith(`${GCS_ROUTE_KEYS.customShowInfo}?view=design`, 15000, 1);
});
test('can explicitly roll back to empty with no current project', async () => {
  const snapshot = { ...installation, project: null, project_id: null, show_revision: null, workspace_generation: 8,
    can_rollback: true };
  const dialog = await openInstallation(snapshot, { source: 'project', project_id: null, exists: false });
  expect(dialog.getByText('Previous station copy')).toBeVisible();
  expect(dialog.getAllByText('Empty')).toHaveLength(2);
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
  fireEvent.click(dialog.getByRole('radio', { name: 'Restore empty station' }));
  expect(dialog.getByText('The installed CSV will be removed.')).toBeVisible();
  postGcsResource.mockResolvedValue({ data: { ...snapshot, station: null, station_revision: 'station-b', can_rollback: false } });
  fireEvent.click(dialog.getByRole('button', { name: 'Restore previous copy' }));
  expect(await screen.findByText('Previous station copy restored.')).toBeVisible();
  expect(postGcsResource.mock.calls[0][1]).toEqual({ action: 'rollback', project_id: null,
    workspace_generation: 8, show_revision: null, station_revision: 'station-a' });
});
test.each([409, undefined, 500])('an uncertain or stale installation (%s) fetches a new review without replaying', async status => {
  const dialog = await openInstallation();
  postGcsResource.mockRejectedValue(status ? { response: { status } } : new Error('Network error'));
  fetchGcsResource.mockResolvedValue({ data: { ...installation, station_revision: 'station-b' } });
  const confirm = dialog.getByRole('button', { name: 'Install on station' });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  await waitFor(() => expect(fetchGcsResource).toHaveBeenCalledTimes(2));
  expect(await dialog.findByText(status === 409 ? /station or project changed/ : /Update unconfirmed/)).toBeVisible();
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
  expect(postGcsResource).toHaveBeenCalledTimes(1);
  fireEvent.click(dialog.getByRole('radio', { name: 'Install project CSV' }));
  expect(dialog.getByRole('button', { name: 'Install on station' })).toBeEnabled();
});
test('matching station copy cannot be reinstalled, rollback remains reviewed', async () => {
  const dialog = await openInstallation({ ...installation, station: projectPath, previous: stationPath, matches: true, can_rollback: true });
  expect(dialog.getByText('Station matches the project.')).toBeVisible();
  expect(dialog.getByRole('radio', { name: 'Install project CSV' })).toBeDisabled();
  expect(dialog.getByText('station.csv')).toBeVisible();
  fireEvent.click(dialog.getByRole('radio', { name: 'Restore previous copy' }));
  expect(dialog.getByRole('button', { name: 'Restore previous copy' })).toBeEnabled();
  fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
  expect(postGcsResource).not.toHaveBeenCalled();
});
test('file-backed station never shows installation action', () => {
  mount('/custom-show?tab=setup');
  expect(screen.queryByRole('button', { name: 'Station copy' })).not.toBeInTheDocument();
  expect(fetchGcsResource).not.toHaveBeenCalled();
});
test('an incomplete write reply is not accepted as installed', async () => {
  const dialog = await openInstallation();
  postGcsResource.mockResolvedValue({ data: { success: true } });
  fetchGcsResource.mockResolvedValue({ data: { ...installation, station: projectPath, station_revision: 'station-b',
    previous: stationPath, can_rollback: true, matches: true } });
  fireEvent.click(dialog.getByRole('button', { name: 'Install on station' }));
  expect(await dialog.findByText(/Update unconfirmed/)).toBeVisible();
  expect(dialog.getByText('Station matches the project.')).toBeVisible();
  expect(screen.queryByText('Installed on station.')).toBeNull();
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
});
test('pinned station theme missing from saved previews offers no regeneration', () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, preview_regeneration_available: false,
    preview_themes: { light: true, dark: false } } });
  mount('/custom-show?tab=setup');
  expect(screen.getByText('No saved preview')).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Refresh preview' })).toBeNull();
  expect(postGcsResource).not.toHaveBeenCalled();
});
test('failed pinned station preview reloads without regeneration', async () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, preview_regeneration_available: false } });
  mount('/custom-show?tab=setup');
  const image = screen.getByRole('img');
  const url = image.src;
  fireEvent.error(image);
  fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
  expect(await screen.findByRole('img')).toBeVisible();
  expect(screen.getByRole('img').src).not.toBe(url);
  expect(postGcsResource).not.toHaveBeenCalled();
});
test('background project and station observation changes invalidate an open review before writing', async () => {
  let design = managedDesign;
  let station = metadata;
  useGcsResourcePolling.mockImplementation(route => ({ data: route.includes('?view=design') ? design : station }));
  fetchGcsResource.mockResolvedValue({ data: installation });
  const view = <MemoryRouter initialEntries={['/custom-show?tab=setup']}><CustomShowWorkspace runtimeMode="sitl" /></MemoryRouter>;
  const { rerender } = render(view);
  fireEvent.click(screen.getByRole('button', { name: 'Station copy' }));
  const dialog = within(await screen.findByRole('dialog', { name: 'Review station copy' }));
  await waitFor(() => expect(dialog.getByRole('button', { name: 'Install on station' })).toBeEnabled());
  design = { ...managedDesign, project_id: null, show_revision: null, exists: false, workspace_generation: 8 };
  station = { ...metadata, sha256: 'changed' };
  rerender(React.cloneElement(view, {}, React.cloneElement(view.props.children)));
  expect(dialog.getByRole('button', { name: 'Install on station' })).toBeDisabled();
  expect(postGcsResource).not.toHaveBeenCalled();
  fetchGcsResource.mockResolvedValue({ data: { ...installation, project: null, project_id: null, show_revision: null,
    workspace_generation: 8, station_revision: 'station-b', can_rollback: true } });
  fireEvent.click(dialog.getByRole('button', { name: 'Refresh review' }));
  expect(await dialog.findByRole('radio', { name: 'Restore empty station' })).toBeEnabled();
  expect(dialog.getByRole('button', { name: 'Apply change' })).toBeDisabled();
  expect(postGcsResource).not.toHaveBeenCalled();
});
test('a saved dark-only pinned preview is available without a light preview', () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, preview_regeneration_available: false, preview_exists: false,
    preview_themes: { light: false, dark: true } } });
  mount('/custom-show?tab=setup');
  expect(screen.getByRole('img')).toBeVisible();
  expect(screen.queryByText('No saved preview')).toBeNull();
});
