import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { toast } from 'react-toastify';
import { MemoryRouter } from 'react-router-dom';
import ProjectSetup from './ProjectSetup';
import {
  computeOriginResponse, downloadProjectBundle, fetchBlobGcsResource, fetchGcsResource, getCurrentProject, getProjectImport, getSavedConfiguration, importProjectCopy,
  previewProjectBackup, selectCurrentProject,
  saveProjectConfiguration,
} from '../../services/gcsApiService';

jest.mock('react-toastify', () => ({ toast: { success: jest.fn() } }));
jest.mock('../../services/gcsApiService', () => ({
  PROJECT_TRANSFER_LIMIT_MIB: jest.requireActual('../../services/gcsApiService').PROJECT_TRANSFER_LIMIT_MIB,
  GCS_ROUTE_KEYS: { projectLibrary: 'projectLibrary', originShowSlots: 'originShowSlots' },
  buildGcsUrl: path => 'http://station.local' + path,
  fetchBlobGcsResource: jest.fn(), getCurrentProject:jest.fn(), selectCurrentProject:jest.fn(), previewProjectBackup:jest.fn(),
  computeOriginResponse: jest.fn(), downloadProjectBundle: jest.fn(), fetchGcsResource: jest.fn(), getProjectImport: jest.fn(), importProjectCopy: jest.fn(),
  getSavedConfiguration: jest.fn(), saveProjectConfiguration: jest.fn(),
}));
jest.mock('../../utilities/browserUuid', () => ({ browserUuid: () => '5f74e382-87b0-479e-bffe-1479aee304c5' }));
let mockCatalogEnabled, mockBench;
jest.mock('../../features/fleet-ops/ReconnectRehearsalContext', () => ({
  get catalogRehearsalEnabled() { return mockCatalogEnabled; },
  useReconnectRehearsal: () => mockBench,
}));

const id = 'test-project';
const base = {
  fleet: [{ hw_id: 1, pos_id: 3, callsign: 'Alpha', notes: 'Retain', mavlink_port: 14552 }, { hw_id: 2, pos_id: 4 }],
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
const migrationEndpoint = '/api/v1/system/projects/station/preview';
const bundleEndpoint = '/api/v1/system/projects/station/bundle';
const stationDigest = 'a'.repeat(64);
const backupTag = '"backup:' + 'b'.repeat(64) + '"';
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
const workspace = {mode:'sitl', operational_adoption:false, etag:'"station-1"', candidates:[], previous:null, project:{project_id:id,name:'Test project'}};
const Editor = () => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <ProjectSetup mode="sitl" aircraftId="1" onStation={jest.fn()} /></MemoryRouter>;
const editor = () => render(<Editor />);
beforeEach(() => {
  jest.resetAllMocks();
  window.sessionStorage.clear();
  delete process.env.REACT_APP_MIGRATION_PREVIEW;
  mockCatalogEnabled = false;
  mockBench = { snapshot: { catalogEnabled: true, generation: 7, libraryId: 'test-library', mode: 'sitl', nodes: [{ id: 'H1', online: true },
    { id: 'H2', online: false, canCancel: true }, { id: 'H3', online: true }] }, act: jest.fn().mockResolvedValue(true) };
  getCurrentProject.mockResolvedValue({data:workspace});
  getSavedConfiguration.mockResolvedValue(response());
});
afterEach(() => {
  if (migrationPreviewFlag === undefined) delete process.env.REACT_APP_MIGRATION_PREVIEW;
  else process.env.REACT_APP_MIGRATION_PREVIEW = migrationPreviewFlag;
});

it('keeps the complete project and original revision when saving a callsign', async () => {
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  const field = await screen.findByLabelText('Callsign');
  expect(screen.queryByText('Legacy GCS address')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Assign saved revision' })).not.toBeInTheDocument();
  fireEvent.change(field, { target: { value: 'Bravo' } });
  expect(screen.getByRole('button', { name: 'Backup' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id,
    { ...base, fleet: [{ ...base.fleet[0], callsign: 'Bravo' }, base.fleet[1]] }, '"rev-1"'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Backup' })).toBeEnabled());
  expect(field).toHaveValue('Bravo');
});

it('imports a reviewed fleet record without replacing the other aircraft or configuration', async () => {
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Transfer fleet' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Transfer fleet' }));
  const record = { ...base.fleet[0], callsign: 'Rehearsal One' };
  const upload = { size: 1024, text: async () => JSON.stringify({ version: 1, drones: [record] }) };
  fireEvent.change(dialog.getByLabelText('Fleet JSON'), { target: { files: [upload] } });
  await dialog.findByText(/Import 1 aircraft/);
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole('button', { name: 'Import fleet' }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(
    id, { ...base, fleet: [record, base.fleet[1]] }, '"rev-1"',
  ));
  expect(await screen.findByText('Fleet imported.')).toBeInTheDocument();
});

it('discloses a legacy GCS address and preserves it when the aircraft connection changes', async () => {
  const aircraft = { ...base.fleet[0], ip: '192.0.2.11', gcs_ip: 'station.example.test' };
  const config = { ...base, fleet: [aircraft, base.fleet[1]] };
  getSavedConfiguration.mockResolvedValue(response(config));
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"')));
  editor();

  const summary = await screen.findByText('Legacy GCS address');
  expect(screen.queryByRole('textbox', { name: /GCS IP/ })).not.toBeInTheDocument();
  expect(screen.getByText(aircraft.gcs_ip)).not.toBeVisible();
  fireEvent.click(summary);
  expect(screen.getByText(aircraft.gcs_ip)).toBeVisible();
  expect(screen.getByText('/etc/mds/local.env')).toBeVisible();

  const address = screen.getByRole('textbox', { name: 'Aircraft address' });
  fireEvent.change(address, { target: { value: '999.0.2.12' } });
  expect(screen.getByText('Enter an IP address or hostname.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  fireEvent.change(address, { target: { value: 'School-VPN.example.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id, {
    ...config, fleet: [{ ...aircraft, ip: 'school-vpn.example' }, base.fleet[1]],
  }, '"rev-1"'));
});

it('assigns only reviewed saved revision recipients and restores keyboard focus', async () => {
  mockCatalogEnabled = true;
  editor();
  const assign = await screen.findByRole('button', { name: 'Assign saved revision' });
  const field = screen.getByLabelText('Callsign');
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
  const field = await screen.findByLabelText('Callsign');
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
  fireEvent.change(await screen.findByLabelText('Callsign'), { target: { value: 'Bravo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review changes' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Backup' })).toBeEnabled());
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
});

it('does not recreate an aircraft removed by the other editor', async () => {
  getSavedConfiguration.mockResolvedValueOnce(response()).mockResolvedValueOnce(response({ ...base, fleet: [base.fleet[1]] }, '"rev-2"'));
  saveProjectConfiguration.mockRejectedValueOnce(failure(409));
  editor();
  fireEvent.change(await screen.findByLabelText('Callsign'), { target: { value: 'Bravo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  fireEvent.click(await screen.findByRole('button', { name: 'Review changes' }));
  const discard = await screen.findByRole('button', { name: 'Discard this edit' });
  expect(screen.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  fireEvent.click(discard);
  expect(screen.getByRole('button', { name: 'Backup' })).toBeEnabled();
});

it('edits individual aircraft fields and adds typed metadata without replacing other project data', async () => {
  const withFields = { ...base,
    fleet: [{ ...base.fleet[0], extensions: { school_team: 'Blue', flight_card: { checked: true }, example: null } }, base.fleet[1]],
    origin: { ...base.origin, extensions: { school_site: 'North' } },
  };
  getSavedConfiguration.mockResolvedValue(response(withFields));
  saveProjectConfiguration.mockImplementation((unused, { schema_version, ...payload }) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  await screen.findByRole('button', { name: 'Details for aircraft 1' });
  expect(screen.getByLabelText('Hardware ID')).toHaveAttribute('readonly');
  fireEvent.change(screen.getByLabelText('Show slot'), { target: { value: '4' } });
  expect(screen.getByText('Slot P4 is also assigned to H2.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  fireEvent.change(screen.getByLabelText('Show slot'), { target: { value: '6' } });
  fireEvent.change(screen.getByLabelText('Aircraft address', { exact: true }), { target: { value: '192.0.2.13' } });
  const serialPort = screen.getByRole('combobox', { name: 'Serial port' });
  expect(within(serialPort).getByRole('option', { name: '/dev/ttyAMA0 (Raspberry Pi 5)' })).toBeInTheDocument();
  expect(within(serialPort).getByRole('option', { name: '/dev/ttyTHS1 (Jetson)' })).toBeInTheDocument();
  fireEvent.change(serialPort, { target: { value: '/dev/ttyS0' } });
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

it('opens a custom serial port without editing the plan and saves a COM device', async () => {
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  const select = await screen.findByRole('combobox', { name: 'Serial port' });
  expect(select).toHaveValue('');
  const custom = within(select).getByRole('option', { name: 'Custom device…' });
  fireEvent.change(select, { target: { value: custom.value } });
  expect(screen.queryByRole('button', { name: 'Save', exact: true })).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole('textbox', { name: 'Custom serial port' }), { target: { value: 'COM9' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id,
    { ...base, fleet: [{ ...base.fleet[0], serial_port: 'COM9' }, base.fleet[1]] }, '"rev-1"'));
});

it('keeps a saved custom serial port visible and saves a replacement and a clear', async () => {
  const aircraft = { ...base.fleet[0], serial_port: 'COM7', baudrate: 115200 };
  getSavedConfiguration.mockResolvedValue(response({ ...base, fleet: [aircraft, base.fleet[1]] }));
  saveProjectConfiguration
    .mockImplementationOnce((unused, payload) => Promise.resolve(response(payload, '"rev-2"')))
    .mockImplementationOnce((unused, payload) => Promise.resolve(response(payload, '"rev-3"')));
  editor();
  const custom = await screen.findByRole('textbox', { name: 'Custom serial port' });
  expect(custom).toHaveValue('COM7');
  const linuxDevice = '/dev/serial/by-id/usb-Flight_Controller';
  fireEvent.change(custom, { target: { value: '' } });
  expect(custom).toBeInTheDocument();
  fireEvent.change(custom, { target: { value: linuxDevice } });
  const save = screen.getByRole('button', { name: 'Save', exact: true });
  fireEvent.click(save);
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenNthCalledWith(1, id,
    { ...base, fleet: [{ ...aircraft, serial_port: linuxDevice }, base.fleet[1]] }, '"rev-1"'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Backup' })).toBeEnabled());
  const row = screen.getByRole('button', { name: 'Details for aircraft 1' });
  expect(row).toHaveAttribute('aria-expanded', 'false');
  fireEvent.click(row);
  expect(screen.getByRole('textbox', { name: 'Custom serial port' })).toHaveValue(linuxDevice);
  const select = screen.getByRole('combobox', { name: 'Serial port' });
  const none = within(select).getByRole('option', { name: 'SITL / none' });
  fireEvent.change(select, { target: { value: none.value } });
  expect(screen.queryByRole('textbox', { name: 'Custom serial port' })).not.toBeInTheDocument();
  fireEvent.click(save);
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenNthCalledWith(2, id,
    { ...base, fleet: [{ ...aircraft, serial_port: '' }, base.fleet[1]] }, '"rev-2"'));
});

it('retains per-field drafts after review and merges them with newly saved project extensions', async () => {
  const changed = { ...base, fleet: [{ ...base.fleet[0], extensions: { team: 'Concurrent', seats: 3 } }, base.fleet[1]] };
  getSavedConfiguration.mockResolvedValueOnce(response({ ...base, fleet: [{ ...base.fleet[0], extensions: { team: 'Blue' } }, base.fleet[1]] }))
    .mockResolvedValueOnce(response(changed, '"rev-2"'));
  saveProjectConfiguration.mockRejectedValueOnce(failure(409))
    .mockImplementation((unused, { schema_version, ...payload }) => Promise.resolve(response(payload, '"rev-3"')));
  editor();
  await screen.findByRole('button', { name: 'Details for aircraft 1' });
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
  expect(screen.getByRole('button', { name: 'Add aircraft' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Backup' })).toBeEnabled();
});

function snapshotResponse(includeFields = false) {
  const result = previewResponse();
  Object.assign(result.data, { can_review_custom_fields: true, include_custom_fields: includeFields,
    candidate_etag: includeFields ? backupTag : null, snapshot_digest: includeFields ? stationDigest : null });
  result.data.domains[0].sources = ['Active station SQLite (fleet)'];
  if (includeFields) result.data.domains[0].reviewed_fields = ['school_team'];
  return result;
}

it('uses the existing station setup once and opens its aircraft directly', async () => {
  getCurrentProject.mockResolvedValue({data:{...workspace,project:null}});
  fetchGcsResource.mockResolvedValueOnce(snapshotResponse()).mockResolvedValueOnce(snapshotResponse(true));
  const archive=new Blob(['archive'],{type:'application/zip'});
  fetchBlobGcsResource.mockResolvedValue({data:archive});
  importProjectCopy.mockImplementation(ref=>Promise.resolve({data:{project:{project_id:ref},operational_adoption:false}}));
  selectCurrentProject.mockImplementation(ref=>Promise.resolve({data:{...workspace,project:{project_id:ref,name:'Station setup'}}}));
  editor();
  fireEvent.click(await screen.findByRole('button',{name:'Use station setup'}));
  const dialog=within(screen.getByRole('dialog'));
  const includeFields = await dialog.findByRole('checkbox',{name:'Include additional fields'});
  expect(dialog.getByText('Station setup inventory')).toBeVisible();
  expect(dialog.getByText('Sources')).toBeVisible();
  expect(dialog.getByText('Active station SQLite (fleet)')).toBeInTheDocument();
  fireEvent.click(includeFields);
  fireEvent.click(await dialog.findByRole('button',{name:'Use station setup'}));
  await waitFor(()=>expect(selectCurrentProject).toHaveBeenCalledWith(importProjectCopy.mock.calls[0][0],workspace.etag,backupTag));
  expect(fetchBlobGcsResource).toHaveBeenCalledWith(bundleEndpoint,expect.objectContaining({params:{snapshot_digest:stationDigest,include_custom_fields:true}}));
  expect(fetchGcsResource).toHaveBeenCalledWith(migrationEndpoint,expect.objectContaining({params:{include_custom_fields:true}}));
  expect(importProjectCopy).toHaveBeenCalledTimes(1);
  expect(screen.queryByText('Saved projects')).toBeNull();
});

it('keeps one expanded aircraft with grouped fields and a matching enrollment link', async()=>{
  editor();
  const first=await screen.findByRole('button',{name:'Details for aircraft 1'});
  expect(first).toHaveAttribute('aria-expanded','true');
  expect(screen.getByRole('group',{name:'Connection'})).toBeVisible();
  expect(screen.getByRole('group',{name:'Identity'})).toBeVisible();
  fireEvent.click(screen.getByRole('button',{name:'Details for aircraft 2'}));
  expect(first).toHaveAttribute('aria-expanded','false');
  expect(screen.getByRole('link',{name:'Enrollment'})).toHaveAttribute('href','/fleet-enrollment?aircraft=2');
  expect(screen.getByRole('link',{name:'Manage connections'})).toHaveAttribute('href','/fleet-ops?hw_id=2');
});

it('saves a new project member independently of enrollment',async()=>{
  saveProjectConfiguration.mockImplementation((unused,config)=>Promise.resolve(response(config,'"rev-2"')));
  editor();
  fireEvent.click(await screen.findByRole('button',{name:'Add aircraft'}));
  const dialog=within(screen.getByRole('dialog',{name:'Add aircraft'}));
  fireEvent.change(dialog.getByLabelText('Aircraft address'),{target:{value:'192.0.2.3'}});
  expect(dialog.queryByLabelText('MAVLink port')).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole('button',{name:'Save aircraft'}));
  await waitFor(()=>expect(saveProjectConfiguration).toHaveBeenCalledWith(id,{...base,fleet:[...base.fleet,
    {hw_id:3,pos_id:1,ip:'192.0.2.3'}]},'"rev-1"'));
  expect(await screen.findByRole('button',{name:'Details for aircraft 3'})).toHaveAttribute('aria-expanded','false');
});

it('gives station-transfer instructions for an oversized ZIP before uploading it', async () => {
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Backup' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Backup' }));
  const input = dialog.getByLabelText('Project backup ZIP');
  const file = new File(['fixture'], 'large.zip');
  Object.defineProperty(file, 'size', { value: 256 * 1024 * 1024 + 1 });
  fireEvent.change(input, { target: { files: [file] } });
  expect(dialog.getByText(/256 MiB browser limit/)).toBeVisible();
  fireEvent.click(dialog.getByText('Transfer on the station'));
  expect(dialog.getByText('docs/guides/project-setup.md')).toBeVisible();
  expect(previewProjectBackup).not.toHaveBeenCalled();

  previewProjectBackup.mockRejectedValueOnce(failure(422));
  fireEvent.change(input, { target: { files: [new File(['fixture'], 'malformed.zip')] } });
  expect(await dialog.findByText(/Could not read this backup/)).toBeVisible();
  expect(dialog.queryByText('Transfer on the station')).toBeNull();
  expect(importProjectCopy).not.toHaveBeenCalled();
});

it('handles a server size limit on export and on expanded import in the same dialog', async () => {
  let rejectExport;
  downloadProjectBundle.mockImplementation(() => new Promise((resolve, reject) => { rejectExport = reject; }));
  previewProjectBackup.mockRejectedValueOnce(failure(413));
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Backup' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Backup' }));
  const download = dialog.getByRole('button', { name: 'Export backup' });
  await waitFor(() => expect(download).toBeEnabled());
  fireEvent.click(download);
  expect(dialog.getByText('Exporting backup…')).toBeVisible();
  expect(dialog.getByRole('button', { name: 'Choose backup ZIP' })).toBeDisabled();
  rejectExport(failure(413));
  expect(await dialog.findByText(/256 MiB browser limit/)).toBeVisible();
  expect(downloadProjectBundle).toHaveBeenCalledWith(id, expect.any(AbortSignal));

  const file = new File(['fixture'], 'compressed.zip');
  fireEvent.change(dialog.getByLabelText('Project backup ZIP'), { target: { files: [file] } });
  expect(previewProjectBackup).toHaveBeenCalledWith(file, expect.any(AbortSignal));
  expect(await dialog.findByText('Transfer on the station')).toBeVisible();
  expect(selectCurrentProject).not.toHaveBeenCalled();
});

it('shows how many named routes and PX4 profiles a backup will restore', async () => {
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Backup' }));
  const file = new File(['practice'], 'routes.zip', { type: 'application/zip' });
  previewProjectBackup.mockResolvedValue({ data: {
    name: 'Campus', aircraft_count: 2, swarm_trajectory_count: 3, parameter_profile_count: 4, settings_preset: { override_count: 0 },
    source_snapshot_digest: stationDigest, candidate_etag: backupTag,
  } });
  fireEvent.change(screen.getByLabelText('Project backup ZIP'), { target: { files: [file] } });
  const review = within(await screen.findByRole('dialog', { name: 'Restore this backup?' }));
  expect(review.getByText('Ground station project')).toBeVisible();
  expect(review.getByText('Aircraft definitions')).toBeVisible();
  expect(review.getByText('Aircraft readback')).toBeVisible();
  expect(review.getByText('Unverified')).toBeVisible();
  expect(review.getByText('3 routes')).toBeVisible();
  expect(review.getByText('PX4 parameter profiles')).toBeVisible();
  expect(review.getByText('4')).toBeVisible();
  expect(review.getByText('Software defaults')).toBeVisible();
  expect(importProjectCopy).not.toHaveBeenCalled();
});

it('previews a backup without writing, and restores using the reviewed file and station version',async()=>{
  editor();
  fireEvent.click(await screen.findByRole('button',{name:'Backup'}));
  let dialog=within(screen.getByRole('dialog',{name:'Backup'}));
  const file=new File(['private backup'],'campus.zip',{type:'application/zip'});
  previewProjectBackup.mockResolvedValue({data:{name:'Campus',aircraft_count:2,
    standard_show:{filename:'Evening.zip',slot_count:3},swarm_trajectory:{name:'Evening route',waypoint_count:2},
    settings_preset:{override_count:1,gcs_override_count:2},
    source_snapshot_digest:stationDigest,candidate_etag:backupTag}});
  fireEvent.change(dialog.getByLabelText('Project backup ZIP'),{target:{files:[file]}});
  dialog=within(await screen.findByRole('dialog',{name:'Restore this backup?'}));
  expect(dialog.getByText('campus.zip')).toBeVisible();
  expect(dialog.getByText('Evening.zip · 3 slots')).toBeVisible();
  expect(dialog.getByText('Evening route · 2 waypoints')).toBeVisible();
  expect(dialog.getByText('Aircraft settings preset')).toBeVisible();
  expect(dialog.getByText('1 saved override')).toBeVisible();
  expect(dialog.getByText('Ground station settings preset')).toBeVisible();
  expect(dialog.getByText('2 saved overrides')).toBeVisible();
  expect(importProjectCopy).not.toHaveBeenCalled();
  importProjectCopy.mockImplementation(ref=>Promise.resolve({data:{project:{project_id:ref},operational_adoption:false}}));
  selectCurrentProject.mockImplementation(ref=>Promise.resolve({data:{...workspace,project:{project_id:ref,name:'Campus'}}}));
  fireEvent.click(dialog.getByRole('button',{name:'Restore'}));
  await waitFor(()=>expect(selectCurrentProject).toHaveBeenCalledWith(importProjectCopy.mock.calls[0][0],workspace.etag,backupTag));
  expect(importProjectCopy).toHaveBeenCalledWith(expect.any(String),file,stationDigest);
  expect(toast.success).toHaveBeenCalledWith('Opened Campus', { role: 'status' });
});

it('recovers a staged backup after reload using the same digest and original station tag',async()=>{
  const importId='5f74e382-87b0-479e-bffe-1479aee304c5';
  const file=new File(['bytes'],'station.zip',{type:'application/zip'});
  previewProjectBackup.mockResolvedValue({data:{name:'Source',aircraft_count:2,source_snapshot_digest:stationDigest,candidate_etag:backupTag}});
  importProjectCopy.mockRejectedValue(new Error('Lost response after commit'));
  getProjectImport.mockResolvedValue({data:{project:{project_id:importId},operational_adoption:false}});
  selectCurrentProject.mockResolvedValue({data:{...workspace,project:{project_id:importId,name:'Source'}}});
  const {unmount}=editor();
  fireEvent.click(await screen.findByRole('button',{name:'Backup'}));
  let dialog=within(await screen.findByRole('dialog',{name:'Backup'}));
  await waitFor(()=>expect(dialog.getByRole('button',{name:'Choose backup ZIP'})).toBeEnabled());
  fireEvent.change(dialog.getByLabelText('Project backup ZIP'),{target:{files:[file]}});
  dialog=within(await screen.findByRole('dialog',{name:'Restore this backup?'}));
  expect(dialog.queryByText('Swarm Trajectory')).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole('button',{name:'Restore'}));
  await screen.findByRole('dialog',{name:'Pending setup'});
  expect(toast.success).not.toHaveBeenCalled();
  unmount();
  editor();
  dialog=within(await screen.findByRole('dialog',{name:'Pending setup'}));
  fireEvent.click(dialog.getByRole('button',{name:'Check saved setup'}));
  await waitFor(()=>expect(selectCurrentProject).toHaveBeenCalledWith(importId,workspace.etag,backupTag));
  expect(getProjectImport).toHaveBeenCalledWith(importId,stationDigest);
  expect(importProjectCopy).toHaveBeenCalledTimes(1);
  expect(window.sessionStorage.length).toBe(0);
  expect(toast.success).toHaveBeenCalledWith('Opened Source', { role: 'status' });
});

it('never reselects an interrupted restore over a newer station edit',async()=>{
  const job={kind:'zip',id:'pending-id',tag:'"older"',digest:stationDigest};
  window.sessionStorage.setItem('mds:current-project:http://station.local:sitl',JSON.stringify(job));
  editor();
  const dialog=within(await screen.findByRole('dialog',{name:'Pending setup'}));
  fireEvent.click(dialog.getByRole('button',{name:'Check saved setup'}));
  expect(await screen.findByText(/Mission Config changed/)).toBeVisible();
  expect(toast.success).not.toHaveBeenCalled();
  expect(selectCurrentProject).not.toHaveBeenCalled();
  expect(getProjectImport).not.toHaveBeenCalled();
});

it('restores the previous setup only after reviewing the replacement', async()=>{
  const previous={project_id:'older',name:'Previous setup',etag:'"candidate-previous"'};
  getCurrentProject.mockResolvedValue({data:{...workspace,previous}});
  selectCurrentProject.mockResolvedValue({data:{...workspace,project:previous}});
  editor();
  fireEvent.click(await screen.findByRole('button',{name:'Backup'}));
  fireEvent.click(await screen.findByRole('button',{name:'Restore previous setup'}));
  const dialog=within(await screen.findByRole('dialog',{name:'Restore previous setup?'}));
  expect(dialog.getByText('Test project')).toBeVisible();
  expect(selectCurrentProject).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole('button',{name:'Restore'}));
  await waitFor(()=>expect(selectCurrentProject).toHaveBeenCalledWith('older',workspace.etag,previous.etag));
  expect(toast.success).toHaveBeenCalledWith('Opened Previous setup', { role: 'status' });
  expect(importProjectCopy).not.toHaveBeenCalled();
});

it('protects a referenced aircraft and removes an independent definition without enrolling it',async()=>{
  const fleet={...base,swarm:[{hw_id:2,follow:1}]};
  getSavedConfiguration.mockResolvedValue(response(fleet));
  saveProjectConfiguration.mockImplementation((unused,config)=>Promise.resolve(response(config,'"rev-2"')));
  editor();
  fireEvent.click(await screen.findByRole('button',{name:'Remove aircraft'}));
  let dialog=within(screen.getByRole('dialog',{name:'Remove H1?'}));
  expect(dialog.getByText(/Reassign the aircraft/)).toBeVisible();
  expect(dialog.queryByRole('button',{name:'Remove aircraft'})).toBeNull();
  fireEvent.click(dialog.getByRole('button',{name:'Close',exact:true}));
  fireEvent.click(screen.getByRole('button',{name:'Details for aircraft 2'}));
  fireEvent.click(screen.getByRole('button',{name:'Remove aircraft'}));
  dialog=within(screen.getByRole('dialog',{name:'Remove H2?'}));
  fireEvent.click(dialog.getByRole('button',{name:'Remove aircraft'}));
  await waitFor(()=>expect(saveProjectConfiguration).toHaveBeenCalledWith(id,{...fleet,fleet:[base.fleet[0]],swarm:[]},'"rev-1"'));
});

it('saves a station-show capture through the reviewed project revision and reopens its provenance', async () => {
  fetchGcsResource.mockResolvedValue({ data: { mode: 'sitl', position_ids: [3] } });
  computeOriginResponse.mockResolvedValue({ data: {
    status: 'success', origin: { lat: 45.1, lon: 3.2, alt: 75, source: 'drone_global_position_msl' },
    reference: { hw_id: '1', pos_id: 3, position_timestamp_ms: 1770000000000, position_age_ms: 500 },
    reference_max_age_ms: 15000, intended_offset: { north_m: 2, east_m: -5 },
  } });
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"', 2)));
  editor();
  fireEvent.click(await screen.findByRole('button', { name: 'Origin', exact: true }));
  fireEvent.click(screen.getByRole('button', { name: 'Station show' }));
  await screen.findByRole('option', { name: 'H1 · Alpha · P3' });
  fireEvent.change(screen.getByLabelText('Reference aircraft'), { target: { value: '1' } });
  await screen.findByDisplayValue('45.1');
  fireEvent.click(screen.getByRole('button', { name: 'Save origin' }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id, {
    ...base, origin: { version: 2, lat: 45.1, lon: 3.2, alt: 75, alt_source: 'drone_global_position_msl',
      reference_hw_id: 1, reference_pos_id: 3, reference_position_timestamp_ms: 1770000000000 },
  }, '"rev-1"'));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole('button', { name: 'Details for aircraft 1' }));
  expect(screen.getByLabelText('Hardware ID', {exact: true})).toHaveValue('1');
  fireEvent.click(screen.getByRole('button', { name: 'Origin', exact: true }));
  expect(screen.getByLabelText('Altitude (m MSL)')).toHaveValue('75');
  fireEvent.click(screen.getByText('Source · Aircraft MSL'));
  expect(within(screen.getByRole('dialog')).getByText('1770000000000')).toBeVisible();
});

it('opens identity and dependency reviews from the named row and locks navigation while editing', async () => {
  editor();
  const opener = await screen.findByRole('button', { name: 'Actions for Alpha' });
  fireEvent.click(opener);
  expect(screen.getByRole('menuitem', { name: 'Enrollment' })).toHaveAttribute('href', '/fleet-enrollment?aircraft=1');
  fireEvent.click(screen.getByRole('menuitem', { name: 'Change hardware ID' }));
  expect(screen.getByRole('dialog', { name: 'Change hardware ID · H1' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  fireEvent.click(opener);
  fireEvent.click(screen.getByRole('menuitem', { name: 'Remove aircraft' }));
  expect(screen.getByRole('dialog', { name: 'Remove H1?' })).toHaveTextContent(/Reassign the aircraft/);
  fireEvent.click(screen.getByRole('button', { name: 'Close', exact: true }));
  fireEvent.contextMenu(screen.getByRole('button', { name: 'Details for aircraft 2' }));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Edit aircraft' }));
  fireEvent.change(screen.getByLabelText('Callsign'), { target: { value: 'Delta' } });
  fireEvent.click(screen.getByRole('button', { name: 'Actions for Delta' }));
  for (const name of ['Change hardware ID', 'Enrollment', 'Remove aircraft', 'Smart Swarm flight controls']) {
    const item = screen.getByRole('menuitem', { name });
    expect(item).toHaveAttribute('aria-disabled', 'true');
    expect(item).not.toHaveAttribute('href');
  }
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
});
