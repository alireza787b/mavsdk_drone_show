import React from 'react';
import { act, fireEvent, queryByAttribute, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { toast } from 'react-toastify';
import MissionConfig from './MissionConfig';
import { getFleetConfigResponse, saveFleetConfigResponse, validateFleetConfigResponse } from '../services/gcsApiService';

jest.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ authenticated: true, authRequired: true, role: 'operator' }) }));
jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'),
  getFleetConfigResponse: jest.fn(), saveFleetConfigResponse: jest.fn(), validateFleetConfigResponse: jest.fn(),
}));
jest.mock('../hooks/useFetch', () => {
  const useFetch = jest.requireActual('../hooks/useFetch').default;
  const unused = { data: null, loading: false };
  return endpoint => {
    const fleet = useFetch(endpoint === 'fleetConfig' ? endpoint : null);
    return endpoint === 'fleetConfig' ? fleet : unused;
  };
});
jest.mock('../hooks/useNormalizedTelemetry', () => ({ useNormalizedTelemetry: () => ({ data: null }) }));
jest.mock('../utilities/geoutilities', () => ({}));
jest.mock('../components/OriginModal', () => () => null);
jest.mock('../components/missionConfig/ProjectSetup', () => () => null);
jest.mock('../components/MissionLayout', () => () => null);

const original = [1, 2].map(hw_id => ({
  hw_id, pos_id: hw_id, callsign: 'Original ' + hw_id, ip: '192.0.2.' + hw_id,
  mavlink_port: 14550 + hw_id, serial_port: '', baudrate: 0,
}));
const response = (data, etag) => ({ data, headers: { etag } });

function deferred() {
  let resolve;
  const promise = new Promise(yes => { resolve = yes; });
  return { promise, resolve };
}

const station = () => render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <MissionConfig />
</MemoryRouter>);
const card = id => within(queryByAttribute('id', document.body, 'mission-config-drone-' + id));
const clickButton = name => fireEvent.click(screen.getByRole('button', { name }));

async function openEdit() {
  fireEvent.click(await screen.findByRole('button', { name: 'Actions for Original 2' }));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Edit aircraft' }));
  fireEvent.change(card(2).getByLabelText('callsign value'), { target: { value: 'Reviewed H2' } });
}
async function poll(reply) {
  getFleetConfigResponse.mockResolvedValueOnce(reply);
  await act(async () => { window.dispatchEvent(new Event('focus')); });
}
async function confirm() {
  clickButton('Save station changes');
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm and Save' }));
}

beforeEach(() => {
  jest.resetAllMocks();
  getFleetConfigResponse.mockResolvedValue(response(original, '"v1"'));
  validateFleetConfigResponse.mockResolvedValue({ data: {
    warnings: {}, changes: { pos_id_changes: [] }, summary: {},
  } });
  saveFleetConfigResponse.mockResolvedValue({ data: {} });
});
afterEach(() => jest.restoreAllMocks());

test('open card and staged fields survive polling, save the reviewed fleet, and fence late reads after success', async () => {
  station();
  await openEdit();
  const remote = [{ ...original[0], callsign: 'Station H1' }, { ...original[1], notes: 'Station note' }];
  await poll(response(remote, '"v2"'));
  expect(card(2).getByLabelText('callsign value')).toHaveValue('Reviewed H2');
  clickButton('Update draft');
  await poll(response(remote.map(row => ({ ...row })), '"v2"'));
  const saved = [remote[0], { ...remote[1], callsign: 'Reviewed H2' }];
  expect(card(2).getByText('Reviewed H2')).toBeInTheDocument();

  const late = deferred();
  getFleetConfigResponse.mockReturnValueOnce(late.promise);
  window.dispatchEvent(new Event('focus'));
  getFleetConfigResponse.mockResolvedValueOnce(response(saved, '"v3"'));
  await confirm();
  expect(validateFleetConfigResponse).toHaveBeenCalledWith(saved);
  await waitFor(() => expect(saveFleetConfigResponse).toHaveBeenCalledWith(saved, { headers: { 'If-Match': '"v2"' } }));
  await act(async () => { late.resolve(response(remote, '"v2"')); await late.promise; });
  expect(card(2).getByText('Reviewed H2')).toBeInTheDocument();

  const newer = [saved[0], { ...saved[1], callsign: 'Next station change' }];
  await poll(response(newer, '"v4"'));
  expect(card(2).getByText('Next station change')).toBeInTheDocument();
});

test('precondition failure keeps the draft and blocks overlapping writes until explicit Revert', async () => {
  jest.spyOn(window, 'confirm').mockReturnValue(true);
  const warn = jest.spyOn(toast, 'warn');
  const conflict = jest.spyOn(toast, 'error');
  station();
  await openEdit();
  clickButton('Update draft');
  const other = [original[0], { ...original[1], callsign: 'Other operator H2' }];
  saveFleetConfigResponse.mockRejectedValueOnce({ response: { status: 412 } });
  getFleetConfigResponse.mockResolvedValueOnce(response(other, '"v2"'));
  await confirm();
  await waitFor(() => expect(warn).toHaveBeenCalledWith(expect.stringContaining('draft is still open')));
  expect(card(2).getByText('Reviewed H2')).toBeInTheDocument();
  clickButton('Save station changes');
  expect(conflict).toHaveBeenCalledWith(expect.stringContaining('Use Revert'));
  expect(validateFleetConfigResponse).toHaveBeenCalledTimes(1);
  expect(saveFleetConfigResponse).toHaveBeenCalledTimes(1);

  const late = deferred();
  getFleetConfigResponse.mockReturnValueOnce(late.promise);
  window.dispatchEvent(new Event('focus'));
  getFleetConfigResponse.mockResolvedValueOnce(response(other, '"v2"'));
  fireEvent.click(screen.getByText('Mission tools'));
  clickButton('Revert');
  await waitFor(() => expect(card(2).getByText('Other operator H2')).toBeInTheDocument());
  await act(async () => { late.resolve(response(original, '"v1"')); await late.promise; });
  expect(card(2).getByText('Other operator H2')).toBeInTheDocument();
});

test('successful PUT with unavailable readback reports the save and retains the edited callsign', async () => {
  const warn = jest.spyOn(toast, 'warn');
  station();
  await openEdit();
  clickButton('Update draft');
  getFleetConfigResponse.mockRejectedValueOnce(new Error('readback interrupted'));
  await confirm();
  await waitFor(() => expect(warn).toHaveBeenCalledWith(expect.stringContaining('Station changes saved. Readback is unavailable.')));
  await poll(response(original, '"v1"'));
  expect(card(2).getByText('Reviewed H2')).toBeInTheDocument();
});

test('a changed fleet during review is validated again before it can be saved', async () => {
  station();
  await openEdit();
  clickButton('Update draft');
  clickButton('Save station changes');
  await screen.findByRole('button', { name: 'Confirm and Save' });
  const changed = [{ ...original[0], callsign: 'Changed during review' }, original[1]];
  await poll(response(changed, '"v2"'));
  clickButton('Confirm and Save');
  await screen.findByRole('button', { name: 'Confirm and Save' });
  const expected = [changed[0], { ...changed[1], callsign: 'Reviewed H2' }];
  expect(validateFleetConfigResponse).toHaveBeenLastCalledWith(expected);
  expect(saveFleetConfigResponse).not.toHaveBeenCalled();
  getFleetConfigResponse.mockResolvedValueOnce(response(expected, '"v3"'));
  clickButton('Confirm and Save');
  await waitFor(() => expect(saveFleetConfigResponse).toHaveBeenCalledWith(expected, { headers: { 'If-Match': '"v2"' } }));
});

test('a station removal cannot be undone by saving a previously staged edit', async () => {
  const conflict = jest.spyOn(toast, 'error');
  station();
  await openEdit();
  clickButton('Update draft');
  await poll(response([original[0]], '"v2"'));
  await poll(response([original[0]], '"v2"'));
  clickButton('Save station changes');
  expect(conflict).toHaveBeenCalledWith(expect.stringContaining('Use Revert'));
  expect(saveFleetConfigResponse).not.toHaveBeenCalled();
});

test('saves an ordinary station row without inventing a legacy fleet port', async () => {
  const withoutPort = { ...original[1] };
  delete withoutPort.mavlink_port;
  // The other aircraft's imported legacy value remains in the same save.
  const baseline = [original[0], withoutPort];
  getFleetConfigResponse.mockResolvedValue(response(baseline, '"v1"'));
  station();
  await openEdit();
  expect(card(2).queryByLabelText('MAVLink Port')).not.toBeInTheDocument();
  clickButton('Update draft');
  await confirm();
  const saved = [original[0], { ...withoutPort, callsign: 'Reviewed H2' }];
  await waitFor(() => expect(saveFleetConfigResponse).toHaveBeenCalledWith(saved, { headers: { 'If-Match': '"v1"' } }));
});

test('station disclosure and the hardware-specific menu keep the removal confirmation', async () => {
  const confirmRemove = jest.spyOn(window, 'confirm').mockReturnValue(false);
  station();
  const row = await screen.findByText('Original 2');
  expect(card(2).queryByLabelText('Operator card indicators')).toBeNull();
  fireEvent.click(row);
  expect(card(2).getByLabelText('Operator card indicators')).toBeVisible();
  fireEvent.contextMenu(row);
  expect(screen.getByRole('menuitem', { name: 'Smart Swarm flight controls' }))
    .toHaveAttribute('href', '/swarm-design?operate_hw_id=2');
  expect(screen.getByRole('menuitem', { name: 'Replace aircraft' })).toBeVisible();
  fireEvent.click(screen.getByRole('menuitem', { name: 'Remove aircraft' }));
  expect(confirmRemove).toHaveBeenCalledWith(expect.stringContaining('Drone 2'));
  expect(row).toBeVisible();
  expect(saveFleetConfigResponse).not.toHaveBeenCalled();
});
