import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import ProjectAircraftEditor from './ProjectAircraftEditor';
import { getCurrentProject, getSavedConfiguration, saveProjectConfiguration } from '../../services/gcsApiService';

jest.mock('../../services/gcsApiService', () => ({
  getCurrentProject: jest.fn(),
  getSavedConfiguration: jest.fn(),
  saveProjectConfiguration: jest.fn(),
}));

const workspace = { project: { project_id: 'project', name: 'Rehearsal' } };
const alpha = { hw_id: 1, pos_id: 5, ip: '192.0.2.5', mavlink_port: 14551, callsign: 'Alpha', extensions: { old_label: 'H1' } };
const bravo = { hw_id: 2, pos_id: 8, ip: '192.0.2.8', mavlink_port: 14552 };
const base = {
  fleet: [alpha, bravo],
  swarm: [{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1', offset_x: 3 }],
  origin: { lat: 48, lon: 2, alt: 32, alt_source: 'drone', reference_hw_id: 1, reference_pos_id: 5 },
};
function response(config, rev = 1) {
  return {
    headers: { etag: '"rev-' + rev + '"' },
    data: { configuration: { payload: { schema_version: 2, data: config } },
      metadata: { project_id: 'project' }, operational_adoption: false },
  };
}
function Location() {
  const location = useLocation();
  return <output data-testid="location">{location.search}</output>;
}
async function openEditor() {
  render(<MemoryRouter initialEntries={['/mission-config?drone=1&view=compact']}
    future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ProjectAircraftEditor workspace={workspace} mode="sitl" aircraftId="1" />
    <Location />
  </MemoryRouter>);
  return screen.findByRole('button', { name: 'Change hardware ID' });
}
function enter(value) {
  fireEvent.change(screen.getByRole('textbox', { name: 'New hardware ID' }), { target: { value } });
}
beforeEach(() => {
  jest.resetAllMocks();
  getCurrentProject.mockResolvedValue({ data: workspace });
  getSavedConfiguration.mockResolvedValue(response(base));
});

it('keeps ordinary edits separate, rejects duplicate offline IDs, and supports keyboard cancellation', async () => {
  const change = await openEditor();
  const callsign = screen.getByLabelText('Callsign');
  fireEvent.change(callsign, { target: { value: 'Edited' } });
  expect(change).toBeDisabled();
  fireEvent.change(callsign, { target: { value: 'Alpha' } });
  change.focus();
  fireEvent.click(change);
  const dialog = within(screen.getByRole('dialog'));
  for (const invalid of ['1', '01', '0', '1.5', '9007199254740992', '2']) {
    enter(invalid);
    expect(dialog.getByRole('button', { name: 'Change ID' })).toBeDisabled();
  }
  expect(dialog.getByRole('alert')).toHaveTextContent('H2 is already in the roster.');
  enter('7');
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(change).toHaveFocus();
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
  expect(screen.getByTestId('location')).toHaveTextContent('?drone=1&view=compact');
});

it('confirms the exact identity and changes the saved row, links and URL together', async () => {
  saveProjectConfiguration.mockImplementation((id, { schema_version, ...data }) => Promise.resolve(response(data, 2)));
  const change = await openEditor();
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'H1' } });
  fireEvent.click(change);
  enter('7');
  expect(screen.getByText('The origin measurement stays attributed to H1.')).toBeVisible();
  expect(saveProjectConfiguration).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Change H1 to H7' }));
  const renamed = await screen.findByRole('button', { name: 'Details for aircraft 7' });
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
  expect(saveProjectConfiguration).toHaveBeenCalledWith('project', {
    ...base, schema_version: 2, fleet: [{ ...alpha, hw_id: 7 }, bravo],
    swarm: [{ hw_id: '7', follow: '0' }, { ...base.swarm[1], follow: '7' }],
  }, '"rev-1"');
  expect(renamed).toHaveAttribute('aria-expanded', 'false');
  expect(renamed).toHaveFocus();
  fireEvent.click(renamed);
  expect(screen.getByRole('link', { name: 'Enrollment' })).toHaveAttribute('href', '/fleet-enrollment?aircraft=7');
  expect(screen.getByRole('link', { name: 'Manage connections' })).toHaveAttribute('href', '/fleet-ops?hw_id=7');
  expect(screen.getByTestId('location')).toHaveTextContent('?drone=7&view=compact');
});

it('rechecks collisions after a competing save and never retries the old request', async () => {
  saveProjectConfiguration.mockRejectedValueOnce({ response: { status: 409 } });
  const change = await openEditor();
  fireEvent.click(change);
  enter('7');
  fireEvent.click(screen.getByRole('button', { name: 'Change H1 to H7' }));
  const review = await within(screen.getByRole('dialog')).findByRole('button', { name: 'Review changes' });
  getSavedConfiguration.mockResolvedValueOnce(response({
    ...base, fleet: [...base.fleet, { ...bravo, hw_id: 7, pos_id: 9 }],
  }, 2));
  fireEvent.click(review);
  expect(await screen.findByText('H7 is already in the roster.')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Change ID' })).toBeDisabled();
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId('location')).toHaveTextContent('?drone=1&view=compact');
});

it('requires renewed inspection when the original aircraft definition changes during review', async () => {
  saveProjectConfiguration.mockRejectedValueOnce({ response: { status: 409 } });
  fireEvent.click(await openEditor());
  enter('7');
  fireEvent.click(screen.getByRole('button', { name: 'Change H1 to H7' }));
  getSavedConfiguration.mockResolvedValueOnce(response({ ...base, fleet: [{ ...alpha, callsign: 'Different' }, bravo] }, 2));
  fireEvent.click(await within(screen.getByRole('dialog')).findByRole('button', { name: 'Review changes' }));
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('This aircraft changed.'));
  expect(screen.getByRole('button', { name: 'Change ID' })).toBeDisabled();
  expect(saveProjectConfiguration).toHaveBeenCalledTimes(1);
});
