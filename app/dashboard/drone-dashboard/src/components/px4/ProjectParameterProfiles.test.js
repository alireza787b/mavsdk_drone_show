import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ProjectParameterProfiles from './ProjectParameterProfiles';
import { getProjectParameterProfile, listProjectParameterProfiles, saveProjectParameterProfile } from '../../services/gcsApiService';
import { importQgcParameterFile } from '../../services/px4ParamsApiService';

jest.mock('../../services/gcsApiService', () => ({
  getProjectParameterProfile: jest.fn(), listProjectParameterProfiles: jest.fn(), saveProjectParameterProfile: jest.fn(),
}));
jest.mock('../../services/px4ParamsApiService', () => ({ importQgcParameterFile: jest.fn() }));

const workspace = { project_id: 'p-a', project_name: 'Workshop', workspace_generation: 4 };
const entry = { component_id: 7, name: 'SAMPLE_A', value_type: 'int', value: 0, expected_current_value: 2 };
const profile = { profile_id: 'kit.v1', name: 'Kit', tags: ['kit'], recommended_scope: 'single',
  description: 'Existing setup', compatibility: 'Training kit', entries: [entry] };
const summary = { profile_id: profile.profile_id, name: profile.name, revision: 3, entry_count: 1 };
const detail = { ...workspace, revision: 3, profile };

beforeEach(() => {
  jest.resetAllMocks();
  listProjectParameterProfiles.mockResolvedValue({ data: { ...workspace, profiles: [] } });
  getProjectParameterProfile.mockResolvedValue({ data: detail });
  saveProjectParameterProfile.mockImplementation(async (id, body) => ({
    data: { ...workspace, revision: body.expected_revision + 1, profile: body.profile },
  }));
});

async function newProfile() {
  render(<ProjectParameterProfiles onExport={jest.fn()} />);
  fireEvent.click(await screen.findByRole('button', { name: 'New profile' }));
  return within(screen.getByRole('dialog'));
}
function change(label, value) {
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.change(dialog.getByLabelText(label), { target: { value } });
}

function upload(file) {
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.change(dialog.getByLabelText('Import parameter file', { selector: 'input' }), { target: { files: [file] } });
}

test('creates a project profile directly from a typed value with an explicit project fence', async () => {
  const dialog = await newProfile();
  change('Profile name', 'Survey kit');
  change('Parameter name', 'sample_a');
  change('Type', 'int');
  change('Value', '0');
  fireEvent.click(dialog.getByRole('button', { name: 'Save profile' }));
  expect(await screen.findByText('Saved to project · revision 1.')).toBeVisible();
  expect(saveProjectParameterProfile).toHaveBeenCalledWith('survey-kit', {
    project_id: 'p-a', expected_generation: 4, expected_revision: 0, profile: {
      profile_id: 'survey-kit', name: 'Survey kit', description: '', tags: [], recommended_scope: 'fleet',
      entries: [{ component_id: 1, name: 'SAMPLE_A', value: 0, value_type: 'int' }],
    },
  });
});

test('imports same-ID metadata and entries, reviews saved values before replacing, and exports returned profile', async () => {
  listProjectParameterProfiles.mockResolvedValue({ data: { ...workspace, profiles: [summary] } });
  const onExport = jest.fn();
  render(<ProjectParameterProfiles onExport={onExport} />);
  fireEvent.click(await screen.findByRole('button', { name: 'New profile' }));
  const dialog = within(screen.getByRole('dialog'));
  const proposal = { ...profile, name: 'Next kit', compatibility: 'Next training kit', entries: [{ ...entry, value: 17 }] };
  upload({ name: 'profile.json', text: async () => JSON.stringify(proposal) });
  await dialog.findByDisplayValue('Next kit');
  fireEvent.click(dialog.getByRole('button', { name: 'Save profile' }));
  await dialog.findByText('Saved · revision 3');
  expect(saveProjectParameterProfile).not.toHaveBeenCalled();
  expect(dialog.getByText('Next training kit')).toBeInTheDocument();
  fireEvent.click(dialog.getByRole('button', { name: 'Replace profile' }));
  await screen.findByText('Saved to project · revision 4.');
  expect(saveProjectParameterProfile).toHaveBeenCalledWith('kit.v1', expect.objectContaining({ expected_revision: 3, profile: proposal }));
  fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }));
  expect(onExport).toHaveBeenCalledWith(proposal);
});

test('edits and removes draft values while retaining component and expected value on update', async () => {
  listProjectParameterProfiles.mockResolvedValue({ data: { ...workspace, profiles: [summary] } });
  const populated = { ...profile, entries: [entry, { ...entry, name: 'SAMPLE_B' }] };
  getProjectParameterProfile.mockResolvedValue({ data: { ...detail, profile: populated } });
  render(<ProjectParameterProfiles />);
  fireEvent.click(await screen.findByRole('button', { name: 'Kit' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Edit profile' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByText('Parameter values · 2'));
  const table = within(await dialog.findByRole('table'));
  fireEvent.click(table.getByRole('button', { name: 'Remove SAMPLE_B component 7' }));
  fireEvent.click(table.getByRole('button', { name: 'Edit SAMPLE_A component 7' }));
  change('Value', '9');
  fireEvent.click(dialog.getByRole('button', { name: 'Save profile' }));
  await screen.findByText('Saved to project · revision 4.');
  expect(saveProjectParameterProfile).toHaveBeenCalledWith('kit.v1', expect.objectContaining({
    expected_revision: 3, profile: { ...profile, entries: [{ ...entry, value: 9 }] },
  }));
});

test('requires a new review after a concurrent revision and handles a successful no-op', async () => {
  listProjectParameterProfiles.mockResolvedValue({ data: { ...workspace, profiles: [summary] } });
  saveProjectParameterProfile.mockRejectedValueOnce({ response: { status: 409 } })
    .mockResolvedValueOnce({ data: { ...detail, revision: 8 } });
  getProjectParameterProfile.mockResolvedValueOnce({ data: detail }).mockResolvedValueOnce({ data: { ...detail, revision: 8 } });
  render(<ProjectParameterProfiles />);
  fireEvent.click(await screen.findByRole('button', { name: 'Kit' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Edit profile' }));
  const dialog = within(screen.getByRole('dialog'));
  fireEvent.click(dialog.getByRole('button', { name: 'Save profile' }));
  await dialog.findByText('Saved · revision 8');
  expect(saveProjectParameterProfile).toHaveBeenCalledTimes(1);
  fireEvent.click(dialog.getByRole('button', { name: 'Replace profile' }));
  await screen.findByText('Saved to project · revision 8.');
  expect(saveProjectParameterProfile.mock.calls[1][1].expected_revision).toBe(8);
});

test('refuses to rebind an old draft after the active project changes', async () => {
  listProjectParameterProfiles.mockResolvedValueOnce({ data: { ...workspace, profiles: [] } })
    .mockResolvedValueOnce({ data: { project_id: 'p-b', workspace_generation: 5, profiles: [] } });
  saveProjectParameterProfile.mockRejectedValueOnce({ response: { status: 409 } });
  const dialog = await newProfile();
  upload({ name: 'profile.json', text: async () => JSON.stringify(profile) });
  await dialog.findByDisplayValue('Kit');
  fireEvent.click(dialog.getByRole('button', { name: 'Save profile' }));
  await dialog.findByText(/saved project changed/);
  expect(dialog.getByRole('button', { name: 'Save profile' })).toBeDisabled();
  expect(saveProjectParameterProfile).toHaveBeenCalledTimes(1);
  expect(getProjectParameterProfile).not.toHaveBeenCalled();
});

test('ignores a delayed profile read after selecting a different profile', async () => {
  listProjectParameterProfiles.mockResolvedValue({ data: { ...workspace, profiles: [summary, { ...summary, profile_id: 'b', name: 'Kit B' }] } });
  let finish;
  getProjectParameterProfile.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce({ data: { ...detail, profile: { ...profile, profile_id: 'b', name: 'Kit B' } } });
  const onExport = jest.fn();
  render(<ProjectParameterProfiles onExport={onExport} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Kit' }));
  fireEvent.click(screen.getByRole('button', { name: 'Kit B' }));
  await screen.findByRole('button', { name: 'Export JSON' });
  await act(async () => finish({ data: detail }));
  fireEvent.click(screen.getByRole('button', { name: 'Export JSON' }));
  expect(onExport.mock.calls[0][0].profile_id).toBe('b');
});

test('rejects oversized files before reading and makes QGC skipped rows visible before saving', async () => {
  const dialog = await newProfile();
  const text = jest.fn();
  upload({ name: 'large.json', size: 3 * 1024 * 1024, text });
  await dialog.findByText('Choose a file up to 2 MiB.');
  expect(text).not.toHaveBeenCalled();
  importQgcParameterFile.mockResolvedValue({ data: { entries: [entry], skipped_count: 1 } });
  upload({ name: 'Training.params', text: async () => 'training fixture' });
  await dialog.findByText(/1 rows skipped/);
  expect(saveProjectParameterProfile).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole('button', { name: 'Save profile' }));
  await waitFor(() => expect(saveProjectParameterProfile).toHaveBeenCalledWith('training', expect.objectContaining({
    profile: expect.objectContaining({ entries: [entry] }),
  })));
});
