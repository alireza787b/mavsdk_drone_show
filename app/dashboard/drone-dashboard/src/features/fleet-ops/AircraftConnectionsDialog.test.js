import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import AircraftConnectionsDialog from './AircraftConnectionsDialog';
import {
  findCurrentEnrolledCandidate, probeAircraftConnection, readAircraftConnections, saveAircraftConnections,
} from '../../services/fleetEnrollmentApiService';

jest.mock('../../services/fleetEnrollmentApiService');

const reported = {
  candidate_id: 'real:fixture-21', node_uuid: 'fixture-21', hw_id: '21', runtime_mode: 'real',
  incarnation: '1'.repeat(64), revision: '2'.repeat(64), primary_ip: '192.0.2.21', backup_ip: null, enabled: false,
  suggestions: [
    { address: '192.0.2.41', interface: 'eth0', network: 'lan' },
    { address: '192.0.2.61', interface: 'wt0', network: 'vpn' },
  ],
};
const props = { candidateId: reported.candidate_id, nodeUuid: reported.node_uuid, hwId: '21', runtimeMode: 'real' };
const button = name => screen.getByRole('button', { name });
const click = name => fireEvent.click(button(name));
const payload = (address, enabled) => ({ expected_revision: reported.revision, backup_ip: address, enabled });
const verified = address => ({ data: { address, verified: true, reason: 'Verified enrolled board' } });
async function open(overrides = {}) {
  const handlers = { onClose: jest.fn(), onSaved: jest.fn() };
  const view = render(<AircraftConnectionsDialog {...props} {...handlers} {...overrides} />);
  await screen.findByText('Preferred address');
  return { ...view, ...handlers };
}
beforeEach(() => {
  jest.resetAllMocks();
  readAircraftConnections.mockResolvedValue({ data: reported });
});

test('adding a backup prepares verified enablement instead of silently saving it off', async () => {
  await open();
  click('Add backup');
  fireEvent.click(screen.getByRole('radio', { name: 'Custom address' }));
  fireEvent.change(screen.getByRole('textbox', { name: 'Custom IPv4 address' }), { target: { value: '192.0.2.42' } });
  expect(screen.getByRole('checkbox', { name: 'Use automatic backup' })).toBeChecked();
  expect(button('Save addresses')).toBeDisabled();
  probeAircraftConnection.mockResolvedValueOnce(verified('192.0.2.42'));
  click('Verify address');
  await screen.findByText(/Verified enrolled board/);
  saveAircraftConnections.mockResolvedValueOnce({ data: { ...reported, backup_ip: '192.0.2.42', enabled: true } });
  click('Save addresses');
  await screen.findByText('Addresses saved');
  expect(saveAircraftConnections).toHaveBeenCalledWith(reported.candidate_id, payload('192.0.2.42', true), expect.any(AbortSignal));
});

test('an explicit off choice remains off and the save confirmation says so', async () => {
  await open();
  click('Add backup');
  fireEvent.click(screen.getByRole('radio', { name: 'Custom address' }));
  fireEvent.change(screen.getByRole('textbox', { name: 'Custom IPv4 address' }), { target: { value: '192.0.2.42' } });
  const enable = screen.getByRole('checkbox', { name: 'Use automatic backup' });
  if (enable.checked) fireEvent.click(enable);
  saveAircraftConnections.mockResolvedValueOnce({ data: { ...reported, backup_ip: '192.0.2.42', enabled: false } });
  click('Save addresses');
  expect(await screen.findByText('Saved · Backup off')).toBeVisible();
  expect(saveAircraftConnections).toHaveBeenCalledWith(reported.candidate_id, payload('192.0.2.42', false), expect.any(AbortSignal));
  click('Change backup');
  expect(screen.getByRole('checkbox', { name: 'Use automatic backup' })).not.toBeChecked();
  expect(probeAircraftConnection).not.toHaveBeenCalled();
});

test('prefers direct discovery and identifies a saved aircraft-only backup', async () => {
  const peer = { address: '192.0.2.41', verified: true, proof_mode: 'reported_peer',
    reason: 'Reported by the enrolled board for aircraft-to-aircraft use.' };
  await open();
  click('Add backup');
  probeAircraftConnection.mockResolvedValueOnce({ data: peer }).mockResolvedValueOnce(verified('192.0.2.61'));
  click('Find backup');
  expect(await screen.findByText('Recommended backup · 192.0.2.61')).toBeVisible();
  fireEvent.click(screen.getByRole('radio', { name: /LAN.*192\.0\.2\.41/ }));
  probeAircraftConnection.mockResolvedValueOnce({ data: peer });
  click('Verify address');
  expect(await screen.findByText(/Reported by the enrolled board for aircraft-to-aircraft use/)).toBeVisible();
  expect(screen.getByRole('checkbox', { name: 'Use automatic backup' })).toBeChecked();
  saveAircraftConnections.mockResolvedValue({ data: { ...reported, revision: '3'.repeat(64),
    backup_ip: peer.address, proof_mode: 'reported_peer', enabled: true } });
  click('Save addresses');
  expect(await screen.findByText('Aircraft-only backup')).toBeVisible();
  expect(button('About aircraft-only backup')).toBeVisible();
  expect(screen.queryByText('Telemetry path')).not.toBeInTheDocument();
});

test('only current scoped telemetry earns an active path label', async () => {
  const stationNow = Date.now() - 3_600_000;
  const configured = { ...reported, backup_ip: '192.0.2.61', enabled: true };
  const backup = { service: 'telemetry', path: 'backup', address: configured.backup_ip,
    revision: configured.revision, observed_at_ms: stationNow - 25 };
  readAircraftConnections.mockResolvedValue({ data: { ...configured, observation: backup, observation_current: true },
    headers: { 'x-mds-server-time': stationNow } });
  const { rerender, onClose, onSaved } = await open();
  expect(screen.getByText('Using backup')).toBeVisible();

  const preferred = { ...backup, path: 'preferred', address: configured.primary_ip };
  const clock = { serverNowMs: stationNow, receivedAtMs: Date.now() };
  const renderLive = (connection, current) => rerender(<AircraftConnectionsDialog {...props} onClose={onClose} onSaved={onSaved}
    telemetryRow={{ connection }} telemetryCurrent={current} telemetryClock={clock} />);
  renderLive(preferred, true);
  expect(screen.getByText('Using preferred')).toBeVisible();
  renderLive(preferred, false);
  expect(screen.getByText('Last observed · preferred')).toBeVisible();
  renderLive({ ...backup, observed_at_ms: stationNow - 20_000 }, true);
  expect(screen.getByText('Last observed · backup')).toBeVisible();
  renderLive({ ...preferred, revision: 'new revision' }, true);
  expect(screen.getByText('Last observed · backup')).toBeVisible();
  expect(screen.queryByText('Using preferred')).not.toBeInTheDocument();
  expect(readAircraftConnections).toHaveBeenCalledTimes(1);
});

test('detected addresses are verified before recommendation, and only explicit selection and opt-in save', async () => {
  const { onSaved } = await open();
  expect(screen.getByText('Backup off')).toBeVisible();
  expect(button('Cancel')).toHaveFocus();
  expect(probeAircraftConnection).not.toHaveBeenCalled();
  expect(saveAircraftConnections).not.toHaveBeenCalled();

  click('Add backup');
  expect(screen.getByRole('radio', { name: /LAN.*192\.0\.2\.41/ })).not.toBeChecked();
  probeAircraftConnection.mockResolvedValueOnce({ data: { address: '192.0.2.41', verified: false, reason: 'Not verified' } })
    .mockResolvedValueOnce(verified('192.0.2.61'));
  click('Find backup');
  expect(await screen.findByText('Recommended backup · 192.0.2.61')).toBeVisible();
  expect(probeAircraftConnection.mock.calls.map(([, request]) => request)).toEqual([
    { expected_revision: reported.revision, backup_ip: '192.0.2.41' },
    { expected_revision: reported.revision, backup_ip: '192.0.2.61' },
  ]);
  const vpn = screen.getByRole('radio', { name: /VPN.*192\.0\.2\.61/ });
  expect(vpn).not.toBeChecked();
  expect(button('Save addresses')).toBeDisabled();
  fireEvent.click(vpn);
  expect(screen.getByRole('checkbox', { name: 'Use automatic backup' })).toBeChecked();
  saveAircraftConnections.mockResolvedValueOnce({ data: {
    ...reported, revision: '3'.repeat(64), backup_ip: '192.0.2.61', enabled: true,
  } });
  click('Save addresses');
  expect(await screen.findByText('Addresses saved')).toBeVisible();
  expect(screen.getByText('Backup enabled')).toBeVisible();
  expect(saveAircraftConnections).toHaveBeenCalledWith(reported.candidate_id, payload('192.0.2.61', true), expect.any(AbortSignal));
  expect(onSaved).toHaveBeenCalledTimes(1);
});

test('rejects duplicate and invalid manual addresses, and discards a late probe after address edit', async () => {
  await open();
  click('Add backup');
  fireEvent.click(screen.getByRole('radio', { name: 'Custom address' }));
  const input = screen.getByRole('textbox', { name: 'Custom IPv4 address' });
  for (const address of ['127.0.0.1', '192.0.2.21', 'other.example', '169.254.1.1']) {
    fireEvent.change(input, { target: { value: address } });
    expect(button('Verify address')).toBeDisabled();
    expect(button('Save addresses')).toBeDisabled();
  }

  let finishProbe;
  probeAircraftConnection.mockImplementationOnce(() => new Promise(resolve => { finishProbe = resolve; }));
  fireEvent.change(input, { target: { value: '192.0.2.42' } });
  expect(screen.getByRole('checkbox', { name: 'Use automatic backup' })).toBeChecked();
  click('Verify address');
  fireEvent.change(input, { target: { value: '192.0.2.43' } });
  expect(probeAircraftConnection.mock.calls[0][2].aborted).toBe(true);
  await act(async () => finishProbe(verified('192.0.2.42')));
  expect(screen.queryByText(/Verified enrolled board/)).not.toBeInTheDocument();
  expect(button('Save addresses')).toBeDisabled();

  probeAircraftConnection.mockResolvedValueOnce({ data: {
    address: '192.0.2.43', verified: false, reason: 'The address did not return this enrolled board’s identity.',
  } });
  click('Verify address');
  expect(await screen.findByText(/did not return this enrolled board/)).toBeVisible();
  expect(button('Save addresses')).toBeDisabled();
  expect(saveAircraftConnections).not.toHaveBeenCalled();
});

test('leaving a known backup disabled keeps its address, and removal requires a distinct explicit save', async () => {
  const previous = { ...reported, backup_ip: '192.0.2.61', enabled: true };
  readAircraftConnections.mockResolvedValue({ data: previous });
  await open();
  click('Change backup');
  fireEvent.click(screen.getByRole('checkbox', { name: 'Use automatic backup' }));
  const disabled = { ...previous, enabled: false, revision: '3'.repeat(64) };
  saveAircraftConnections.mockResolvedValueOnce({ data: disabled });
  click('Save addresses');
  await screen.findByText('Saved · Backup off');
  expect(saveAircraftConnections).toHaveBeenNthCalledWith(1, reported.candidate_id,
    payload('192.0.2.61', false), expect.any(AbortSignal));

  click('Change backup');
  fireEvent.click(screen.getByRole('radio', { name: 'Custom address' }));
  expect(button('Save addresses')).toBeDisabled();
  fireEvent.click(screen.getByRole('radio', { name: 'Saved backup' }));
  click('Remove backup');
  expect(screen.getByText('Save addresses to remove the backup.')).toBeVisible();
  saveAircraftConnections.mockResolvedValueOnce({ data: { ...disabled, backup_ip: null, revision: '4'.repeat(64) } });
  click('Save addresses');
  await screen.findByText('Addresses saved');
  expect(saveAircraftConnections).toHaveBeenNthCalledWith(2, reported.candidate_id,
    { expected_revision: disabled.revision, backup_ip: null, enabled: false }, expect.any(AbortSignal));
  expect(probeAircraftConnection).not.toHaveBeenCalled();
});

test('a replaced binding after an uncertain save forces re-opening without retrying the write', async () => {
  readAircraftConnections.mockResolvedValueOnce({ data: { ...reported, backup_ip: '192.0.2.61' } })
    .mockResolvedValueOnce({ data: { ...reported, incarnation: 'f'.repeat(64) } });
  await open();
  click('Remove backup');
  saveAircraftConnections.mockRejectedValueOnce(new Error('Lost reply'));
  click('Save addresses');
  expect(await screen.findByText('Save unconfirmed. Check the saved addresses.')).toBeVisible();
  expect(button('Save addresses')).toBeDisabled();
  click('Check saved addresses');
  expect(await screen.findByText('The enrolled aircraft changed. Close this review and open it again.')).toBeVisible();
  expect(saveAircraftConnections).toHaveBeenCalledTimes(1);
});

test('Fleet Ops resolves one accepted identity in the active runtime before reading its addresses', async () => {
  findCurrentEnrolledCandidate.mockResolvedValue({ ...reported, registration_state: 'accepted' });
  await open({ candidateId: undefined, nodeUuid: undefined });
  expect(findCurrentEnrolledCandidate).toHaveBeenCalledWith('21', 'real', expect.any(AbortSignal));
  await waitFor(() => expect(readAircraftConnections).toHaveBeenCalledWith(reported.candidate_id, expect.any(AbortSignal)));
  expect(saveAircraftConnections).not.toHaveBeenCalled();
});
