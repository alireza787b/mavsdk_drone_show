import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import StationRecovery from './StationRecovery';
import * as api from '../services/stationRecoveryApi';

jest.mock('../services/stationRecoveryApi');
jest.mock('../utilities/browserUuid', () => ({ browserUuid: () => '00000000-0000-4000-8000-000000000001' }));
const requestId = '00000000-0000-4000-8000-000000000001';
let state;
beforeEach(() => {
  jest.resetAllMocks();
  state = { available: true, inventory: [{ name: 'project', label: 'Projects and assets', state: 'Included' }], operation: null };
  api.readRecovery.mockImplementation(async () => ({ data: { ...state } }));
  api.stationBackupUrl.mockImplementation(id => `/protected/${id}/archive`);
  window.URL.createObjectURL = jest.fn(() => 'blob:local-key');
  window.URL.revokeObjectURL = jest.fn();
  jest.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
});
afterEach(() => jest.restoreAllMocks());

async function open() {
  render(<StationRecovery />);
  await screen.findByText('Ready');
}

async function confirmBackup() {
  fireEvent.click(screen.getByRole('button', { name: 'Back up station' }));
  const dialog = await screen.findByRole('dialog', { name: 'Back up station' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Back up station' }));
}

test('one backup action reaches a measured ready state and the retained recovery key can be downloaded again', async () => {
  api.createStationBackup.mockImplementation(async () => {
    state.operation = { id: requestId, kind: 'backup', phase: 'ready', key_available: true, sha256: 'a'.repeat(64) };
    return { data: state.operation };
  });
  api.readRecoveryKey.mockRejectedValueOnce(new Error('download interrupted')).mockResolvedValue({ data: new Blob(['private-key-synthetic-only']) });
  await open();
  await confirmBackup();
  await screen.findByText('Backup ready');
  expect(await screen.findByRole('link', { name: 'Save backup' })).toHaveAttribute('href', '/protected/' + requestId + '/archive');
  fireEvent.click(screen.getByRole('button', { name: 'Save recovery key' }));
  await screen.findByText(/Key download failed/);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Save recovery key' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Save recovery key' }));
  await waitFor(() => expect(api.readRecoveryKey).toHaveBeenCalledTimes(2));
  expect(api.readRecoveryKey.mock.calls).toEqual([[requestId], [requestId]]);
  expect(screen.queryByText('private-key-synthetic-only')).not.toBeInTheDocument();
  expect(api.createStationBackup).toHaveBeenCalledTimes(1);
});

test('unknown backup submission retries only the original identity when explicitly requested', async () => {
  api.createStationBackup.mockRejectedValueOnce(new Error('reply lost')).mockImplementation(async () => {
    state.operation = { id: requestId, kind: 'backup', phase: 'ready' };
    return { data: state.operation };
  });
  await open();
  await confirmBackup();
  const retry = await screen.findByRole('button', { name: 'Retry original request' });
  expect(screen.getByRole('button', { name: 'Back up station' })).toBeDisabled();
  fireEvent.click(retry);
  await screen.findByText('Backup ready');
  expect(api.createStationBackup).toHaveBeenCalledTimes(2);
  expect(api.createStationBackup.mock.calls[0][0]).toBe(api.createStationBackup.mock.calls[1][0]);
});

test('restore uploads once, verifies its exact digest and requires an explicit reviewed restart', async () => {
  api.uploadStationBackup.mockImplementation(async () => {
    state.operation = { id: requestId, kind: 'restore', phase: 'uploaded', bytes_received: 20 };
    return { data: state.operation };
  });
  api.verifyStationBackup.mockImplementation(async () => {
    state.operation = { ...state.operation, phase: 'verified' };
    return { data: state.operation };
  });
  api.restoreStationBackup.mockImplementation(async () => {
    state.operation = { ...state.operation, phase: 'restoring' };
    return { data: state.operation };
  });
  await open();
  const archive = new File(['encrypted-test-bytes'], 'station.tar.age');
  fireEvent.change(screen.getByLabelText('Station backup file'), { target: { files: [archive] } });
  await screen.findByText('Choose recovery key', { selector: 'span' });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Choose recovery key' })).toBeEnabled());
  const savedKey = '# MDS archive SHA256: ' + 'a'.repeat(64) + '\nsynthetic-key\n';
  const identity = Object.assign(new File([savedKey], 'recovery.agekey'), { text: async () => savedKey });
  fireEvent.click(screen.getByRole('button', { name: 'Choose recovery key' }));
  fireEvent.change(screen.getByLabelText('Recovery key file'), { target: { files: [identity] } });
  await screen.findByText('Ready to restore');
  expect(api.verifyStationBackup).toHaveBeenCalledWith(requestId, savedKey, 'a'.repeat(64));
  expect(api.restoreStationBackup).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.getByRole('button', { name: 'Restore station' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Restore station' }));
  await screen.findByRole('dialog', { name: 'Restore station' });
  fireEvent.click(screen.getByRole('button', { name: 'Restore & restart' }));
  await screen.findByText('Restoring station');
  expect(api.restoreStationBackup).toHaveBeenCalledTimes(1);
  expect(api.restoreStationBackup).toHaveBeenCalledWith(requestId);
});

test('a later receipt cannot retarget an open restore review', async () => {
  state.operation = { id: 'first', kind: 'restore', phase: 'verified', sha256: 'a'.repeat(64) };
  render(<StationRecovery />);
  fireEvent.click(await screen.findByRole('button', { name: 'Restore station' }));
  state.operation = { id: 'second', kind: 'restore', phase: 'verified', sha256: 'b'.repeat(64) };
  fireEvent.focus(window);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Restore & restart' })).toBeDisabled());
  expect(api.restoreStationBackup).not.toHaveBeenCalled();
});

test('helper unavailable and API unavailable are distinct recoverable states', async () => {
  state.available = false;
  render(<StationRecovery />);
  await screen.findByText('Recovery helper unavailable');
  expect(screen.getByRole('button', { name: 'Back up station' })).toBeDisabled();
  api.readRecovery.mockRejectedValue(new Error('station restarted'));
  fireEvent.focus(window);
  await screen.findByText('Status unavailable');
  expect(screen.getByRole('button', { name: 'Check again' })).toBeEnabled();
});

test('cancelling the snapshot review leaves the station untouched', async () => {
  await open();
  fireEvent.click(screen.getByRole('button', { name: 'Back up station' }));
  expect(screen.getByText(/dashboard pauses briefly/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(api.createStationBackup).not.toHaveBeenCalled();
});

test('a stale key-file read cannot verify a changed upload', async () => {
  state.operation = { id: 'first', kind: 'restore', phase: 'uploaded', sha256: 'a'.repeat(64) };
  render(<StationRecovery />);
  fireEvent.click(await screen.findByRole('button', { name: 'Choose recovery key' }));
  let resolveKey;
  const file = { size: 12, text: () => new Promise(resolve => { resolveKey = resolve; }) };
  fireEvent.change(screen.getByLabelText('Recovery key file'), { target: { files: [file] } });
  state.operation = { ...state.operation, id: 'second', detail: 'Different uploaded archive' };
  fireEvent.focus(window);
  await screen.findByText('Different uploaded archive');
  await act(async () => resolveKey('synthetic-key'));
  expect(api.verifyStationBackup).not.toHaveBeenCalled();
  expect(screen.queryByLabelText('Original backup SHA-256')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Choose recovery key' })).toBeEnabled();
});

test('a status outage prevents confirmation using the last verified receipt', async () => {
  state.operation = { id: requestId, kind: 'restore', phase: 'verified', sha256: 'a'.repeat(64) };
  render(<StationRecovery />);
  fireEvent.click(await screen.findByRole('button', { name: 'Restore station' }));
  api.readRecovery.mockRejectedValue(new Error('offline'));
  fireEvent.focus(window);
  await screen.findByText('Status unavailable');
  const confirm = screen.getByRole('button', { name: 'Restore & restart' });
  expect(confirm).toBeDisabled();
  fireEvent.click(confirm);
  expect(api.restoreStationBackup).not.toHaveBeenCalled();
});

test('apply gateway timeout checks the original operation without replaying it', async () => {
  state.operation = { id: requestId, kind: 'restore', phase: 'verified', action: 'verify', sha256: 'a'.repeat(64) };
  api.restoreStationBackup.mockRejectedValue({ response: { status: 504 } });
  render(<StationRecovery />);
  fireEvent.click(await screen.findByRole('button', { name: 'Restore station' }));
  fireEvent.click(screen.getByRole('button', { name: 'Restore & restart' }));
  await screen.findByText('Checking the original request');
  expect(screen.queryByRole('button', { name: 'Retry original request' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Restore station' })).toBeDisabled();
  state.operation = { ...state.operation, id: 'different-id', phase: 'running', action: 'apply' };
  fireEvent.focus(window);
  await screen.findByText('Waiting for station restart');
  expect(screen.getByText('Checking the original request')).toBeInTheDocument();
  state.operation = { ...state.operation, id: requestId, phase: 'restored' };
  fireEvent.focus(window);
  await screen.findByText('Station restored');
  expect(screen.queryByText('Checking the original request')).not.toBeInTheDocument();
  expect(api.restoreStationBackup).toHaveBeenCalledTimes(1);
});

test('failed verification permits a new key or explicit cancellation of the staged upload', async () => {
  state.operation = { id: requestId, kind: 'restore', phase: 'failed', action: 'verify', sha256: 'a'.repeat(64) };
  api.discardStationRestore.mockImplementation(async () => {
    state.operation = { ...state.operation, phase: 'discarded' };
    return { data: state.operation };
  });
  render(<StationRecovery />);
  expect(await screen.findByRole('button', { name: 'Choose recovery key' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Back up station' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Cancel restore' }));
  await screen.findByText('Restore cancelled');
  expect(api.discardStationRestore).toHaveBeenCalledWith(requestId);
  expect(api.restoreStationBackup).not.toHaveBeenCalled();
});

test('capture reconnects during the station pause and unknown phases disable new work', async () => {
  state.operation = { id: requestId, kind: 'backup', phase: 'running', action: 'capture', stage: 'Stopping station writers' };
  render(<StationRecovery />);
  await screen.findByText('Stopping station writers');
  expect(screen.getByRole('progressbar')).not.toHaveAttribute('value');
  api.readRecovery.mockRejectedValueOnce(new Error('offline'));
  fireEvent.focus(window);
  await screen.findByText('Waiting for station restart');
  expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  state.operation = { ...state.operation, phase: 'unexpected', stage: null };
  fireEvent.focus(window);
  await screen.findByText('Checking recovery status');
  expect(screen.getByRole('button', { name: 'Back up station' })).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Restore backup' })).toBeDisabled();
});

test('a plain external key requires the independently retained checksum', async () => {
  state.operation = { id: requestId, kind: 'restore', phase: 'uploaded', bytes_received: 25 };
  api.verifyStationBackup.mockImplementation(async () => {
    state.operation = { ...state.operation, phase: 'verified', sha256: 'b'.repeat(64) };
    return { data: state.operation };
  });
  render(<StationRecovery />);
  fireEvent.click(await screen.findByRole('button', { name: 'Choose recovery key' }));
  const file = { size: 20, text: async () => 'synthetic-external-key' };
  fireEvent.change(screen.getByLabelText('Recovery key file'), { target: { files: [file] } });
  const checksum = await screen.findByLabelText('Original backup SHA-256');
  expect(screen.getByRole('button', { name: 'Verify backup' })).toBeDisabled();
  expect(api.verifyStationBackup).not.toHaveBeenCalled();
  fireEvent.change(checksum, { target: { value: 'B'.repeat(64) } });
  fireEvent.click(screen.getByRole('button', { name: 'Verify backup' }));
  await screen.findByText('Ready to restore');
  expect(api.verifyStationBackup).toHaveBeenCalledWith(requestId, 'synthetic-external-key', 'b'.repeat(64));
  expect(screen.queryByText('synthetic-external-key')).not.toBeInTheDocument();
});
