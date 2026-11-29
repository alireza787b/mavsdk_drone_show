import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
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

const id = 'test-project';
const base = {
  fleet: [{ hw_id: 1, pos_id: 3, callsign: 'Alpha', notes: 'Retain' }, { hw_id: 2, pos_id: 4 }],
  swarm: [{ hw_id: 2, follow: 1 }],
  origin: { lat: 4, lon: 6 },
};
const response = (config = base, tag = '"rev-1"') => ({
  headers: { etag: tag },
  data: { configuration: { payload: { data: config } }, metadata: { project_id: id }, operational_adoption: false },
});
const failure = status => Object.assign(new Error('Request failed'), { response: { status } });
function editor() {
  return render(<ProjectSetup projectId={id} onProject={jest.fn()} onStation={jest.fn()} />);
}
beforeEach(() => {
  jest.resetAllMocks();
  reviewSavedProject.mockResolvedValue({ data: { project: { project_id: id, name: 'Test project' }, archived: false } });
  getSavedConfiguration.mockResolvedValue(response());
});

it('keeps the complete project and original revision when saving a callsign', async () => {
  saveProjectConfiguration.mockImplementation((unused, payload) => Promise.resolve(response(payload, '"rev-2"')));
  editor();
  const field = await screen.findByLabelText('Callsign for aircraft 1');
  fireEvent.change(field, { target: { value: 'Bravo' } });
  expect(screen.getByRole('button', { name: 'Download project' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Save', exact: true }));
  await waitFor(() => expect(saveProjectConfiguration).toHaveBeenCalledWith(id,
    { ...base, fleet: [{ ...base.fleet[0], callsign: 'Bravo' }, base.fleet[1]] }, '"rev-1"'));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Download project' })).toBeEnabled());
  expect(field).toHaveValue('Bravo');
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
