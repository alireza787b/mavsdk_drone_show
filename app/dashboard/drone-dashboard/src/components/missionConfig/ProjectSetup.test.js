import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ProjectSetup from './ProjectSetup';
import {
  fetchBlobGcsResource, fetchGcsResource, getProjectImport, getSavedConfiguration, importProjectCopy,
  reviewSavedProject, saveProjectConfiguration,
} from '../../services/gcsApiService';

jest.mock('../../services/gcsApiService', () => ({
  GCS_ROUTE_KEYS: { projectLibrary: 'projectLibrary' },
  buildGcsUrl: path => 'http://station.local' + path,
  fetchBlobGcsResource: jest.fn(),
  fetchGcsResource: jest.fn(), getProjectImport: jest.fn(), importProjectCopy: jest.fn(),
  getSavedConfiguration: jest.fn(), reviewSavedProject: jest.fn(), saveProjectConfiguration: jest.fn(),
}));
jest.mock('../../utilities/browserUuid', () => ({ browserUuid: () => '5f74e382-87b0-479e-bffe-1479aee304c5' }));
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
const bundleEndpoint = '/api/rehearsal/migration/bundle';
const stationDigest = 'a'.repeat(64);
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
  window.sessionStorage.clear();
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

it('edits individual aircraft fields and adds typed metadata without replacing other project data', async () => {
  const withFields = { ...base,
    fleet: [{ ...base.fleet[0], extensions: { school_team: 'Blue', flight_card: { checked: true }, example: null } }, base.fleet[1]],
    origin: { ...base.origin, extensions: { school_site: 'North' } },
  };
  getSavedConfiguration.mockResolvedValue(response(withFields));
  saveProjectConfiguration.mockImplementation((unused, { schema_version, ...payload }) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Details for aircraft 1' }));
  expect(screen.getByLabelText('Hardware ID')).toHaveAttribute('readonly');
  fireEvent.change(screen.getByLabelText('Show slot'), { target: { value: '4' } });
  expect(screen.getByText('Slot P4 is also assigned to H2.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  fireEvent.change(screen.getByLabelText('Show slot'), { target: { value: '6' } });
  fireEvent.change(screen.getByLabelText('IP address', { exact: true }), { target: { value: '192.0.2.13' } });
  fireEvent.change(screen.getByLabelText('Serial port'), { target: { value: '/dev/ttyS0' } });
  fireEvent.change(screen.getByLabelText('Baud rate'), { target: { value: '57600' } });
  fireEvent.change(screen.getByLabelText('School Team'), { target: { value: 'Green' } });
  fireEvent.click(screen.getByRole('button', { name: 'Remove Example' }));
  fireEvent.click(screen.getByRole('button', { name: 'Add field' }));
  fireEvent.change(screen.getByLabelText('Field name'), { target: { value: 'Training complete' } });
  fireEvent.change(screen.getByLabelText('Field type'), { target: { value: 'boolean' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add', exact: true }));
  fireEvent.click(screen.getByRole('checkbox', { name: 'Training Complete' }));
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id, { ...withFields, schema_version: 2,
    fleet: [{ ...base.fleet[0], pos_id: 6, ip: '192.0.2.13', serial_port: '/dev/ttyS0', baudrate: 57600,
      extensions: { school_team: 'Green', flight_card: { checked: true }, training_complete: true } }, base.fleet[1]],
  }, '"rev-1"'));
});

it('retains per-field drafts after review and merges them with newly saved project extensions', async () => {
  const changed = { ...base, fleet: [{ ...base.fleet[0], extensions: { team: 'Concurrent', seats: 3 } }, base.fleet[1]] };
  getSavedConfiguration.mockResolvedValueOnce(response({ ...base, fleet: [{ ...base.fleet[0], extensions: { team: 'Blue' } }, base.fleet[1]] }))
    .mockResolvedValueOnce(response(changed, '"rev-2"'));
  saveProjectConfiguration.mockRejectedValueOnce(failure(409))
    .mockImplementation((unused, { schema_version, ...payload }) => Promise.resolve(response(payload, '"rev-3"')));
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Details for aircraft 1' }));
  fireEvent.change(screen.getByLabelText('Team'), { target: { value: 'Green' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review changes' }));
  await screen.findByText('Saved value: Concurrent');
  expect(screen.getByLabelText('Team')).toHaveValue('Green');
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenLastCalledWith(id, { ...changed, schema_version: 2,
    fleet: [{ ...changed.fleet[0], extensions: { team: 'Green', seats: 3 } }, base.fleet[1]],
  }, '"rev-2"'));
});

it('keeps an exact project downloadable when a configuration number exceeds browser precision', async () => {
  getSavedConfiguration.mockResolvedValue(response({ ...base, fleet: [{ ...base.fleet[0], hw_id: Number.MAX_SAFE_INTEGER + 1 }] }));
  editor();
  expect(await screen.findByText(/Some saved numbers exceed browser precision/)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Download project' })).toBeEnabled();
});

it('reopens the existing sample without importing again', async () => {
  fetchGcsResource.mockResolvedValue({ data: { projects: [] } });
  getProjectImport.mockImplementation(ref => Promise.resolve({ data: { project: { project_id: ref, name: 'Public Demo' }, operational_adoption: false } }));
  const open = jest.fn();
  render(<ProjectSetup onProject={open} onStation={jest.fn()} />);
  await screen.findByText('Open your first project');
  expect(screen.queryByRole('button', { name: 'Review station snapshot' })).not.toBeInTheDocument();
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
  fireEvent.click(screen.getByRole('button', { name: 'Mission Config' }));
  expect(station).toHaveBeenCalled();
});

it('reads station inventory on demand and distinguishes missing files from unsupported fields', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  fetchGcsResource.mockResolvedValueOnce({ data: { projects: [] } }).mockResolvedValueOnce(previewResponse());
  render(<ProjectSetup onProject={jest.fn()} onStation={jest.fn()} />);
  const preview = await screen.findByRole('button', { name: 'Review station snapshot' });
  expect(fetchGcsResource).toHaveBeenCalledTimes(1);
  preview.focus();
  fireEvent.click(preview);
  const dialog = within(screen.getByRole('dialog', { name: 'Review station snapshot' }));
  expect(dialog.getByRole('button', { name: 'Close', exact: true })).toHaveFocus();
  expect(await dialog.findByText('3 aircraft')).toBeVisible();
  expect(dialog.getByText('Station file inventory')).toBeVisible();
  expect(dialog.getByText('Missing')).toBeVisible();
  expect(dialog.getByText('Unsupported')).toBeVisible();
  expect(dialog.getByText('config_sitl.json')).not.toBeVisible();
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

it('can compare additional station fields to a saved project without creating another copy', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  const standard = previewResponse(id);
  const additional = previewResponse(id);
  standard.data.can_review_custom_fields = true;
  Object.assign(additional.data, { can_review_custom_fields: true, include_custom_fields: true, snapshot_digest: null });
  additional.data.domains[0].reviewed_fields = ['school_team'];
  fetchGcsResource.mockResolvedValueOnce(standard).mockResolvedValueOnce(additional);
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Preview station files' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(await dialog.findByRole('checkbox', { name: 'Include additional fields' }));
  expect(await dialog.findByText('Included fields (1)')).toBeVisible();
  expect(fetchGcsResource).toHaveBeenLastCalledWith(migrationEndpoint, {
    params: { project_id: id, include_custom_fields: true }, signal: expect.any(AbortSignal), timeout: 8000,
  });
  expect(dialog.queryByRole('button', { name: 'Save as new project' })).not.toBeInTheDocument();
  expect(importProjectCopy).not.toHaveBeenCalled();
});

it('keeps a failed preview read separate from station file statuses and retries the read', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  fetchGcsResource.mockResolvedValueOnce({ data: { projects: [] } })
    .mockRejectedValueOnce(failure(503)).mockResolvedValueOnce(previewResponse());
  render(<ProjectSetup onProject={jest.fn()} onStation={jest.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Review station snapshot' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Review station snapshot' }));
  expect(await dialog.findByText('Station file preview is unavailable.')).toBeVisible();
  expect(dialog.queryByText('Missing')).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole('button', { name: 'Retry' }));
  expect(await dialog.findByText('3 aircraft')).toBeVisible();
});

function snapshotResponse(includeFields = false) {
  const result = previewResponse();
  Object.assign(result.data, { can_review_custom_fields: true, include_custom_fields: includeFields,
    snapshot_digest: includeFields ? stationDigest : null });
  if (includeFields) result.data.domains[0].reviewed_fields = ['school_team'];
  return result;
}

it('saves one verified snapshot as an inactive project after the operator reviews additional field names', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  fetchGcsResource.mockResolvedValueOnce({ data: { projects: [] } }).mockResolvedValueOnce(snapshotResponse())
    .mockResolvedValueOnce(snapshotResponse(true));
  const archive = new Blob(['example'], { type: 'application/zip' });
  fetchBlobGcsResource.mockResolvedValue({ data: archive });
  importProjectCopy.mockImplementation((ref) => Promise.resolve({ data: { project: { project_id: ref }, operational_adoption: false } }));
  const open = jest.fn();
  render(<ProjectSetup mode="sitl" onProject={open} onStation={jest.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Review station snapshot' }));
  const dialog = within(screen.getByRole('dialog'));
  const include = await dialog.findByRole('checkbox', { name: 'Include additional fields' });
  expect(dialog.queryByRole('button', { name: 'Save as new project' })).not.toBeInTheDocument();
  fireEvent.click(include);
  fireEvent.click(await dialog.findByText('Included fields (1)'));
  expect(dialog.getByText('school_team')).toBeVisible();
  expect(fetchGcsResource).toHaveBeenLastCalledWith(migrationEndpoint, {
    params: { include_custom_fields: true }, signal: expect.any(AbortSignal), timeout: 8000,
  });
  fireEvent.click(dialog.getByRole('button', { name: 'Save as new project' }));
  await waitFor(() => expect(open).toHaveBeenCalledWith(importProjectCopy.mock.calls[0][0]));
  expect(fetchBlobGcsResource).toHaveBeenCalledWith(bundleEndpoint, {
    params: { snapshot_digest: stationDigest, include_custom_fields: true }, signal: expect.any(AbortSignal), timeout: 8000,
  });
  expect(importProjectCopy).toHaveBeenCalledTimes(1);
  expect(importProjectCopy.mock.calls[0][1]).toBe(archive);
  expect(window.sessionStorage.length).toBe(0);
});

it('requires renewed operator review after station files change before ZIP preparation', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  const preview = snapshotResponse();
  preview.data.snapshot_digest = stationDigest;
  fetchGcsResource.mockResolvedValueOnce({ data: { projects: [] } }).mockResolvedValue(preview);
  fetchBlobGcsResource.mockRejectedValueOnce(failure(409));
  render(<ProjectSetup mode="sitl" onProject={jest.fn()} onStation={jest.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Review station snapshot' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Save as new project' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review updated snapshot' }));
  expect(await screen.findByRole('button', { name: 'Save as new project' })).toBeVisible();
  expect(fetchGcsResource).toHaveBeenCalledTimes(3);
  expect(fetchBlobGcsResource).toHaveBeenCalledTimes(1);
  expect(importProjectCopy).not.toHaveBeenCalled();
});

it('recovers a lost import response after a tab reload without submitting a duplicate', async () => {
  process.env.REACT_APP_MIGRATION_PREVIEW = 'true';
  const preview = snapshotResponse();
  preview.data.snapshot_digest = stationDigest;
  fetchGcsResource.mockImplementation(route => Promise.resolve(route === migrationEndpoint ? preview : { data: { projects: [] } }));
  fetchBlobGcsResource.mockResolvedValue({ data: new Blob(['example'], { type: 'application/zip' }) });
  importProjectCopy.mockRejectedValueOnce(new Error('Lost response'));
  getProjectImport.mockRejectedValueOnce(failure(401))
    .mockImplementation(ref => Promise.resolve({ data: { project: { project_id: ref }, operational_adoption: false } }));
  const open = jest.fn();
  const setup = <ProjectSetup mode="sitl" onProject={open} onStation={jest.fn()} />;
  const first = render(setup);
  fireEvent.click(await screen.findByRole('button', { name: 'Review station snapshot' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Save as new project' }));
  await screen.findByRole('button', { name: 'Check saved copy' });
  first.unmount();
  render(setup);
  fireEvent.click(await screen.findByRole('button', { name: 'Review station snapshot' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Check saved copy' }));
  await screen.findByText('Sign in again, then check for the saved copy.');
  expect(window.sessionStorage.length).toBe(1);
  fireEvent.click(screen.getByRole('button', { name: 'Check saved copy' }));
  await waitFor(() => expect(open).toHaveBeenCalledWith(importProjectCopy.mock.calls[0][0]));
  expect(getProjectImport).toHaveBeenCalledWith(importProjectCopy.mock.calls[0][0]);
  expect(importProjectCopy).toHaveBeenCalledTimes(1);
  expect(window.sessionStorage.length).toBe(0);
});
