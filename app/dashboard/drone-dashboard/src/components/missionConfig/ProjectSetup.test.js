import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ProjectSetup from './ProjectSetup';
import {
  fetchGcsResource, getProjectImport, getSavedConfiguration, importProjectCopy,
  reviewSavedProject, saveProjectConfiguration,
} from '../../services/gcsApiService';

jest.mock('../../services/gcsApiService', () => ({
  GCS_ROUTE_KEYS: { projectLibrary: 'projectLibrary' },
  fetchGcsResource: jest.fn(), getProjectImport: jest.fn(), importProjectCopy: jest.fn(),
  getSavedConfiguration: jest.fn(), reviewSavedProject: jest.fn(), saveProjectConfiguration: jest.fn(),
}));
let mockCatalogEnabled, mockBench;
jest.mock('../../features/fleet-ops/ReconnectRehearsalContext', () => ({
  get catalogRehearsalEnabled() { return mockCatalogEnabled; },
  useReconnectRehearsal: () => mockBench,
}));

const id = 'test-project';
const base = {
  fleet: [{ hw_id: 1, pos_id: 3, callsign: 'Alpha', notes: 'Retain' }, { hw_id: 2, pos_id: 4 }],
  swarm: [{ hw_id: 2, follow: 1 }],
  origin: { lat: 4, lon: 6 },
};
const digest = 'f'.repeat(64);
const response = (config = base, tag = '"rev-1"', revision = 1, hash = digest) => ({
  headers: { etag: tag },
  data: { configuration: { payload: { data: config } },
    metadata: { project_id: id, desired_revision: revision, desired_digest: hash }, operational_adoption: false },
});
const failure = status => Object.assign(new Error('Request failed'), { response: { status } });
const migrationPreviewFlag = process.env.REACT_APP_MIGRATION_PREVIEW;
const migrationEndpoint = '/api/rehearsal/migration/preview';
const previewResponse = (projectId = null) => {
  const domain = (name, overrides) => ({
    domain: name, sources: [], state: 'missing', count: null, detail: 'No station file found.',
    comparison: projectId ? 'unavailable' : 'no_project', differences: [], difference_count: 0, ...overrides,
  });
  return { data: {
    schema_version: 1, mode: 'sitl', project_id: projectId, saved_revision: projectId ? 4 : null,
    domains: [
      domain('fleet', {
        sources: ['config_sitl.json'], state: 'ready', count: 3, detail: 'Read version 1 JSON.',
        ...(projectId && { comparison: 'different', difference_count: 2,
          differences: [
            { hw_id: 2, fields: ['pos_id'], change: 'changed' },
            { hw_id: '9007199254740993', fields: [], change: 'station_only' },
          ] }),
      }),
      domain('swarm', {}),
      domain('origin', { sources: ['origin.json'], state: 'unsupported', detail: 'This origin format is unsupported.',
        unsupported_fields: [{ field: 'Custom field 1', occurrences: 1 }] }),
    ],
  } };
};
const Editor = () => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <ProjectSetup projectId={id} onProject={jest.fn()} onStation={jest.fn()} /></MemoryRouter>;
const editor = () => render(<Editor />);
beforeEach(() => {
  jest.resetAllMocks();
  delete process.env.REACT_APP_MIGRATION_PREVIEW;
  mockCatalogEnabled = false;
  mockBench = { snapshot: { catalogEnabled: true, generation: 7, libraryId: 'test-library', mode: 'sitl', nodes: [{ id: 'H1', online: true },
    { id: 'H2', online: false, canCancel: true }, { id: 'H3', online: true }] }, act: jest.fn().mockResolvedValue(true) };
  reviewSavedProject.mockResolvedValue({ data: { project: { project_id: id, name: 'Test project' }, archived: false } });
  getSavedConfiguration.mockResolvedValue(response());
});
afterEach(() => {
  if (migrationPreviewFlag === undefined) delete process.env.REACT_APP_MIGRATION_PREVIEW;
  else process.env.REACT_APP_MIGRATION_PREVIEW = migrationPreviewFlag;
});

it('keeps the complete project and original revision when saving a callsign', async () => {
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  const field = await screen.findByLabelText('Callsign for aircraft 1');
  expect(screen.queryByRole('button', { name: 'Assign saved revision' })).not.toBeInTheDocument();
  fireEvent.change(field, { target: { value: 'Bravo' } });
  expect(screen.getByRole('button', { name: 'Download project' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id,
    { ...base, fleet: [{ ...base.fleet[0], callsign: 'Bravo' }, base.fleet[1]] }, '"rev-1"'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Download project' })).toBeEnabled());
  expect(field).toHaveValue('Bravo');
});

it('assigns only reviewed saved revision recipients and restores keyboard focus', async () => {
  mockCatalogEnabled = true;
  editor();
  const assign = await screen.findByRole('button', { name: 'Assign saved revision' });
  const field = screen.getByLabelText('Callsign for aircraft 1');
  fireEvent.change(field, { target: { value: 'Unsaved' } });
  expect(assign).toBeDisabled();
  fireEvent.change(field, { target: { value: 'Alpha' } });
  assign.focus();
  fireEvent.click(assign);
  const dialog = within(screen.getByRole('dialog'));
  const submit = dialog.getByRole('button', { name: 'Assign selected aircraft' });
  expect(submit).toBeDisabled();
  expect(dialog.getByRole('checkbox', { name: 'H1' })).toHaveFocus();
  expect(dialog.queryByRole('checkbox', { name: 'H3' })).not.toBeInTheDocument();
  expect(dialog.getByText('Offline · Assignment pending')).toBeVisible();
  fireEvent.click(dialog.getByRole('checkbox', { name: 'H2' }));
  expect(submit).toBeDisabled();
  fireEvent.click(dialog.getByRole('checkbox', { name: 'Replace pending assignments' }));
  fireEvent.click(submit);
  expect(await screen.findByRole('link', { name: 'Open Fleet Ops' })).toHaveAttribute('href', '/fleet-ops?bench=H2');
  expect(mockBench.act).toHaveBeenCalledWith('assign_saved', { project_id: id, revision: 1, digest, generation: 7,
    library_id: 'test-library', mode: 'sitl', targets: ['H2'], replace_pending: true });
  expect(assign).toHaveFocus();
});

it.each([{ generation: 8 }, { libraryId: 'another-library' }, { mode: 'real' }])(
  'requires renewed target review after the bench changes to %o', async change => {
  mockCatalogEnabled = true;
  const view = editor();
  const assign = await screen.findByRole('button', { name: 'Assign saved revision' });
  fireEvent.click(assign);
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('checkbox', { name: 'H2' }));
  fireEvent.click(dialog.getByRole('checkbox', { name: 'Replace pending assignments' }));
  expect(dialog.getByRole('button', { name: 'Assign selected aircraft' })).toBeEnabled();
  mockBench.snapshot = { ...mockBench.snapshot, ...change };
  view.rerender(<Editor />);
  expect(dialog.getByRole('button', { name: 'Assign selected aircraft' })).toBeDisabled();
  expect(dialog.getByText(/Bench assignments changed/)).toBeVisible();
  expect(mockBench.act).not.toHaveBeenCalled();
});

it('refreshes a server-rejected catalog identity without carrying forward selected targets', async () => {
  mockCatalogEnabled = true;
  mockBench.act.mockResolvedValueOnce(false);
  mockBench.actionError = 'Saved revision changed. Review again.';
  const nextDigest = 'a'.repeat(64);
  getSavedConfiguration.mockResolvedValueOnce(response()).mockResolvedValueOnce(response(base, '"rev-2"', 2, nextDigest));
  editor();
  const assign = await screen.findByRole('button', { name: 'Assign saved revision' });
  fireEvent.click(assign);
  let dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('checkbox', { name: 'H1' }));
  fireEvent.click(dialog.getByRole('button', { name: 'Assign selected aircraft' }));
  expect(await dialog.findByRole('alert')).toHaveTextContent('Saved revision changed');
  expect(dialog.getByRole('button', { name: 'Assign selected aircraft' })).toBeDisabled();
  fireEvent.click(dialog.getByRole('button', { name: 'Refresh saved revision' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  fireEvent.click(assign);
  dialog = within(screen.getByRole('dialog'));
  expect(dialog.getByText('aaaaaaaa')).toBeVisible();
  expect(dialog.getByRole('checkbox', { name: 'H1' })).not.toBeChecked();
  fireEvent.click(dialog.getByRole('checkbox', { name: 'H1' }));
  fireEvent.click(dialog.getByRole('button', { name: 'Assign selected aircraft' }));
  await waitFor(() => expect(mockBench.act).toHaveBeenLastCalledWith('assign_saved', { project_id: id, revision: 2,
    digest: nextDigest, generation: 7, library_id: 'test-library', mode: 'sitl', targets: ['H1'] }));
});

it('shows the concurrent value, retains the draft and preserves unrelated edits from the second writer', async () => {
  const changed = { ...base, origin: { lat: 12, lon: 8 }, fleet: [{ ...base.fleet[0], callsign: 'Charlie' }, base.fleet[1]] };
  getSavedConfiguration.mockResolvedValueOnce(response()).mockResolvedValueOnce(response(changed, '"rev-2"'));
  saveProjectConfiguration.mockRejectedValueOnce(failure(409)).mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-3"')));
  editor();
  const field = await screen.findByLabelText('Callsign for aircraft 1');
  fireEvent.change(field, { target: { value: 'Bravo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review changes' }));
  await screen.findByText('Saved value: Charlie');
  expect(field).toHaveValue('Bravo');
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenLastCalledWith(id,
    { ...changed, fleet: [{ ...changed.fleet[0], callsign: 'Bravo' }, changed.fleet[1]] }, '"rev-2"'));
});

it('checks an ambiguous save and clears the draft if the callsign was already committed', async () => {
  const changed = { ...base, fleet: [{ ...base.fleet[0], callsign: 'Bravo' }, base.fleet[1]] };
  getSavedConfiguration.mockResolvedValueOnce(response()).mockResolvedValueOnce(response(changed, '"rev-2"'));
  saveProjectConfiguration.mockRejectedValueOnce(new Error('Lost response'));
  editor();
  fireEvent.change(await screen.findByLabelText('Callsign for aircraft 1'), { target: { value: 'Bravo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review changes' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Download project' })).toBeEnabled());
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
});

it('does not recreate an aircraft removed by the other editor', async () => {
  getSavedConfiguration.mockResolvedValueOnce(response()).mockResolvedValueOnce(response({ ...base, fleet: [base.fleet[1]] }, '"rev-2"'));
  saveProjectConfiguration.mockRejectedValueOnce(failure(409));
  editor();
  fireEvent.change(await screen.findByLabelText('Callsign for aircraft 1'), { target: { value: 'Bravo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review changes' }));
  const discard = await screen.findByRole('button', { name: 'Discard this edit' });
  expect(screen.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  fireEvent.click(discard);
  expect(screen.getByRole('button', { name: 'Download project' })).toBeEnabled();
});

it('reopens the existing sample without importing again', async () => {
  fetchGcsResource.mockResolvedValue({ data: { projects: [] } });
  getProjectImport.mockImplementation(ref => Promise.resolve({ data: { project: { project_id: ref, name: 'Public Demo' }, operational_adoption: false } }));
  const open = jest.fn();
  render(<ProjectSetup onProject={open} onStation={jest.fn()} />);
  await screen.findByText('Open your first project');
  expect(screen.queryByRole('button', { name: 'Preview station files' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Open sample' }));
  await waitFor(() => expect(open).toHaveBeenCalledWith(getProjectImport.mock.calls[0][0]));
  expect(importProjectCopy).not.toHaveBeenCalled();
});

it('distinguishes failed library reads from an empty library and keeps station accessible', async () => {
  fetchGcsResource.mockRejectedValueOnce(failure(503)).mockResolvedValueOnce({ data: { projects: [] } });
  const station = jest.fn();
  render(<ProjectSetup onProject={jest.fn()} onStation={station} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
  expect(await screen.findByText('Open your first project')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Station setup' }));
  expect(station).toHaveBeenCalled();
});

it('reads station inventory on demand and distinguishes missing files from unsupported fields', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  fetchGcsResource.mockResolvedValueOnce({ data: { projects: [] } }).mockResolvedValueOnce(previewResponse());
  render(<ProjectSetup onProject={jest.fn()} onStation={jest.fn()} />);
  const preview = await screen.findByRole('button', { name: 'Preview station files' });
  expect(fetchGcsResource).toHaveBeenCalledTimes(1);
  preview.focus();
  fireEvent.click(preview);
  const dialog = within(screen.getByRole('dialog', { name: 'Preview station files' }));
  expect(dialog.getByRole('button', { name: 'Close', exact: true })).toHaveFocus();
  expect(await dialog.findByText('3 aircraft')).toBeVisible();
  expect(dialog.getByText('Station file inventory')).toBeVisible();
  expect(dialog.getByText('Missing')).toBeVisible();
  expect(dialog.getByText('Unsupported')).toBeVisible();
  fireEvent.click(dialog.getByText('Unsupported fields (1)'));
  expect(dialog.getByText('Custom field 1 · 1 occurrence')).toBeVisible();
  expect(dialog.getAllByRole('button')).toHaveLength(2);
  expect(fetchGcsResource).toHaveBeenLastCalledWith(migrationEndpoint, { signal: expect.any(AbortSignal), timeout: 8000 });
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(preview).toHaveFocus();
});

it('compares station files with the open saved project after draft edits are cleared', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  fetchGcsResource.mockResolvedValue(previewResponse(id));
  editor();
  const preview = await screen.findByRole('button', { name: 'Preview station files' });
  const callsign = screen.getByLabelText('Callsign for aircraft 1');
  fireEvent.change(callsign, { target: { value: 'Draft' } });
  expect(preview).toBeDisabled();
  fireEvent.change(callsign, { target: { value: 'Alpha' } });
  fireEvent.click(preview);
  const dialog = within(screen.getByRole('dialog', { name: 'Preview station files' }));
  const differences = await dialog.findByText('Review differences (2)');
  expect(dialog.getByText('Test project')).toBeVisible();
  expect(dialog.getByText('H2')).not.toBeVisible();
  fireEvent.click(differences);
  expect(dialog.getByText('H2')).toBeVisible();
  expect(dialog.getByText('H9007199254740993')).toBeVisible();
  expect(dialog.getByText('· Slot')).toBeVisible();
  expect(fetchGcsResource).toHaveBeenCalledWith(migrationEndpoint, {
    params: { project_id: id }, signal: expect.any(AbortSignal), timeout: 8000,
  });
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
});

it('keeps a failed preview read separate from station file statuses and retries the read', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  fetchGcsResource.mockResolvedValueOnce({ data: { projects: [] } })
    .mockRejectedValueOnce(failure(503)).mockResolvedValueOnce(previewResponse());
  render(<ProjectSetup onProject={jest.fn()} onStation={jest.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Preview station files' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Preview station files' }));
  expect(await dialog.findByText('Station file preview is unavailable.')).toBeVisible();
  expect(dialog.queryByText('Missing')).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole('button', { name: 'Retry' }));
  expect(await dialog.findByText('3 aircraft')).toBeVisible();
});
