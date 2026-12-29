import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { useAuth } from '../../contexts/AuthContext';
import { setGcsCsrfToken } from '../../services/gcsApiService';
import AircraftDetail from './AircraftDetail';

jest.mock('axios', () => ({ get: jest.fn(), post: jest.fn() }));
jest.mock('../../contexts/AuthContext', () => ({ useAuth: jest.fn() }));
jest.mock('../../hooks/useFetch', () => () => null);

const origin = 'https://station.example:5030';
const route = origin + '/api/v1/fleet/camera/21';
const auth = { dashboardAuthEnabled: true, authenticated: true, role: 'admin',
  user: { account_id: 'demo' }, status: { csrf_token: 'fixture' } };
const unknown = { state: 'unknown' };
const row = { hwId: '21', posId: '1', auth: unknown, mavlink: unknown, connectivity: unknown,
  presence: unknown, sync: unknown, boot: unknown, nodeSyncRuntime: unknown };
const heartbeat = { presence: { heartbeat_recent: true }, camera_pairing_available: true };
const off = { review: 'a'.repeat(64), state: 'off', preference_revision: null, preference: null, available: true };
const connected = { review: 'b'.repeat(64), revision: 1, state: 'connected', preference_revision: 3, available: true,
  preference: { hw_id: 21, enabled: true, https_port: 8443 } };
const approval = { ...connected, state: 'approve', camera_origin: 'https://camera.example:8443', comparison: 'A592B4' };

function inspect(report = heartbeat, inspection) {
  return render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <AircraftDetail row={row} inspection={inspection} connectionMode="sitl" heartbeat={report} onClose={jest.fn()} />
  </MemoryRouter>);
}
const button = name => screen.getByRole('button', { name });
const click = name => fireEvent.click(button(name));
const tick = ms => act(async () => { jest.advanceTimersByTime(ms); });

beforeEach(() => {
  jest.resetAllMocks();
  jest.useFakeTimers();
  jest.spyOn(window, 'location', 'get').mockReturnValue(new URL(origin + '/fleet-ops'));
  useAuth.mockReturnValue(auth);
  setGcsCsrfToken('fixture');
});
afterEach(() => {
  setGcsCsrfToken(null);
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test.each([
  [{ ...heartbeat, camera_pairing_available: 'true' }, auth],
  [{ camera_pairing_known: false }, auth],
  [heartbeat, { ...auth, role: 'operator' }],
  [heartbeat, { ...auth, dashboardAuthEnabled: false }],
  [heartbeat, { ...auth, status: {} }],
  [heartbeat, { ...auth, user: { account_id: 'demo', force_password_change: true } }],
])('requires a camera hint and an interactive administrator', (report, session) => {
  useAuth.mockReturnValue(session);
  inspect(report);
  expect(screen.queryByRole('button', { name: 'Camera' })).not.toBeInTheDocument();
  expect(axios.get).not.toHaveBeenCalled();
});

test.each(['http://station.example:5030', 'https://station.example:8090'])('hides camera setup at %s', address => {
  jest.spyOn(window, 'location', 'get').mockReturnValue(new URL(address));
  inspect();
  expect(screen.queryByRole('button', { name: 'Camera' })).not.toBeInTheDocument();
  expect(axios.get).not.toHaveBeenCalled();
});

test('only watches an open, unfinished setup, then clears the approval link and code', async () => {
  axios.get.mockResolvedValueOnce({ data: off }).mockResolvedValueOnce({ data: approval })
    .mockResolvedValueOnce({ data: connected });
  axios.post.mockResolvedValueOnce({ data: { ...connected, state: 'describe' } });
  inspect();
  await tick(5000);
  expect(axios.get).not.toHaveBeenCalled();
  click('Camera');
  await screen.findByText(/for viewing only/);
  await tick(5000);
  expect(axios.get).toHaveBeenCalledTimes(1);
  expect(axios.get).toHaveBeenCalledWith(route, expect.objectContaining({ withCredentials: true }));
  click('Connect');
  expect(await screen.findByText('A592B4')).toBeVisible();
  expect(axios.post).toHaveBeenCalledWith(route, { action: 'connect', review: off.review, expected_revision: null, https_port: null },
    expect.objectContaining({ headers: { 'X-MDS-CSRF-Token': 'fixture' }, withCredentials: true }));
  expect(screen.getByText('Waiting for approval')).toBeVisible();
  expect(screen.getByText(/Allow camera/)).toBeVisible();
  expect(screen.getByText('MDS station · ' + origin)).toBeVisible();
  expect(screen.getByText('PixEagle camera · ' + approval.camera_origin)).toBeVisible();
  expect(button('Copy code')).toBeVisible();
  const link = screen.getByRole('link', { name: 'Open PixEagle' });
  expect(link).toHaveAttribute('href', approval.camera_origin + '/pixeagle/camera-pairing');
  expect(link).toHaveAttribute('target', '_blank');
  expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  link.focus();
  await tick(2000);
  expect(await screen.findByText(/Camera connected/)).toBeVisible();
  expect(screen.queryByText('A592B4')).not.toBeInTheDocument();
  expect(link).not.toBeInTheDocument();
  expect(within(screen.getByRole('dialog')).getByRole('status')).toHaveFocus();
  await tick(6000);
  expect(axios.get).toHaveBeenCalledTimes(3);
});

test.each(['http://camera.example', 'https://other@camera.example', 'https://camera.example/?private'])(
  'rejects unsafe approval origin %s', async camera_origin => {
    axios.get.mockResolvedValueOnce({ data: { ...approval, camera_origin } });
    inspect();
    click('Camera');
    await screen.findByText(/status unavailable/);
    expect(screen.queryByText(/A592B4|private/)).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Open PixEagle' })).not.toBeInTheDocument();
  });

test('a missed read hides the old code and recovers without repeating approval', async () => {
  axios.get.mockResolvedValueOnce({ data: approval }).mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce({ data: connected });
  inspect();
  click('Camera');
  await screen.findByText('A592B4');
  await tick(2000);
  expect(screen.queryByText('A592B4')).toBeNull();
  expect(screen.queryByRole('link', { name: 'Open PixEagle' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Disconnect' })).toBeNull();
  expect(screen.getByText(/Checking camera status again/)).toBeVisible();
  await tick(2000);
  expect(screen.getByText(/Camera connected/)).toBeVisible();
  expect(axios.post).not.toHaveBeenCalled();
});

test('read retries stop after sustained loss and never retry denied access', async () => {
  axios.get.mockRejectedValue(new Error('offline'));
  inspect();
  click('Camera');
  await screen.findByText(/Checking camera status again/);
  await tick(2000);
  await tick(2000);
  await tick(6000);
  expect(axios.get).toHaveBeenCalledTimes(3);
  axios.get.mockRejectedValueOnce({ response: { status: 403 } });
  click('Check again');
  await screen.findByText(/Camera status unavailable/);
  await tick(6000);
  expect(axios.get).toHaveBeenCalledTimes(4);
  expect(axios.post).not.toHaveBeenCalled();
});

test('closing a pending review cancels future reads and leaves inspection open', async () => {
  axios.get.mockResolvedValue({ data: approval });
  inspect();
  click('Camera');
  await screen.findByText('A592B4');
  fireEvent.keyDown(button('Close'), { key: 'Escape' });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(button('Camera')).toBeVisible();
  await tick(6000);
  expect(axios.get).toHaveBeenCalledTimes(1);
});

test('corrects the reviewed port and sends the current preference revision', async () => {
  axios.get.mockResolvedValueOnce({ data: { ...connected, state: 'review_port' } });
  axios.post.mockResolvedValueOnce({ data: approval });
  inspect();
  click('Camera');
  const port = await screen.findByLabelText('HTTPS port');
  expect(port).toHaveValue('8443');
  fireEvent.change(port, { target: { value: '65536' } });
  expect(button('Connect')).toBeDisabled();
  fireEvent.change(port, { target: { value: '9443' } });
  click('Connect');
  expect(axios.post).toHaveBeenCalledWith(route, { action: 'connect', review: connected.review, expected_revision: 3, https_port: 9443 }, expect.anything());
  await screen.findByText('A592B4');
});

test('renewal preserves the port and review revision, then stops checking when connected', async () => {
  axios.get.mockResolvedValueOnce({ data: { ...connected, state: 'renew' } })
    .mockResolvedValueOnce({ data: { ...connected, revision: 2 } });
  axios.post.mockResolvedValueOnce({ data: { ...connected, state: 'verify' } });
  inspect();
  click('Camera');
  await screen.findByText(/renew camera access/);
  click('Reconnect');
  await screen.findByText(/Camera access renewed/);
  expect(axios.post).toHaveBeenCalledWith(route, { action: 'reconnect', review: connected.review, expected_revision: 3, https_port: 8443 }, expect.anything());
  await tick(6000);
  expect(axios.get).toHaveBeenCalledTimes(2);
});

test.each([
  ['same access', { preference_revision: 4 }, false],
  ['missing revision', { revision: undefined }, false],
  ['different camera approval', { review: 'c'.repeat(64), revision: 2 }, false],
  ['offline camera', { available: false, revision: 2 }, false],
  ['verified renewal', { revision: 2 }, true],
])('reconnecting a working camera reports the result for %s', async (_, result, renewed) => {
  axios.get.mockResolvedValueOnce({ data: connected });
  axios.post.mockResolvedValueOnce({ data: { ...connected, ...result } });
  inspect();
  click('Camera');
  await screen.findByText(/Pairing saved/);
  await act(async () => click('Reconnect'));
  expect(Boolean(screen.queryByText(/Camera access renewed/))).toBe(renewed);
  expect(axios.post).toHaveBeenCalledTimes(1);
});

test('a lost approval gives Reconnect one action to request a fresh code', async () => {
  const reapprove = { ...connected, review: 'c'.repeat(64), state: 'reapprove' };
  axios.get.mockResolvedValueOnce({ data: reapprove }).mockResolvedValueOnce({ data: approval });
  axios.post.mockResolvedValueOnce({ data: { ...reapprove, state: 'describe' } });
  inspect();
  click('Camera');
  await screen.findByText(/needs a new approval/);
  expect(axios.post).not.toHaveBeenCalled();
  click('Reconnect');
  expect(await screen.findByText('A592B4')).toBeVisible();
  expect(axios.post).toHaveBeenCalledWith(route,
    { action: 'reconnect', review: reapprove.review, expected_revision: 3, https_port: 8443 }, expect.anything());
});

test('confirms removal, then reads through a conflict without replaying the change', async () => {
  axios.get.mockResolvedValueOnce({ data: connected }).mockResolvedValueOnce({ data: off });
  axios.post.mockRejectedValueOnce({ response: { status: 409 } });
  inspect();
  click('Camera');
  expect(await screen.findByRole('button', { name: 'Disconnect' })).toBeVisible();
  click('Disconnect');
  expect(axios.post).not.toHaveBeenCalled();
  click('Disconnect');
  await screen.findByText(/Access may already be revoked/);
  await screen.findByText(/for viewing only/);
  expect(axios.post).toHaveBeenCalledWith(route, { action: 'disconnect', review: connected.review, expected_revision: 3, https_port: null }, expect.anything());
  expect(axios.post).toHaveBeenCalledTimes(1);
  expect(axios.get).toHaveBeenCalledTimes(2);
});

test.each([{ camera_pairing_known: true }, { camera_pairing_available: true }])(
  'allows offline removal without showing a stale approval or polling', async hint => {
    axios.get.mockResolvedValueOnce({ data: { ...approval, available: false } });
    axios.post.mockResolvedValueOnce({ data: { ...off, state: 'disconnect', available: false } });
    inspect({ ...hint, presence: { heartbeat_recent: false } });
    expect(axios.get).not.toHaveBeenCalled();
    click('Camera');
    await screen.findByText(/Camera offline/);
    expect(screen.queryByText('A592B4')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Open PixEagle' })).not.toBeInTheDocument();
    await tick(6000);
    expect(button('Disconnect')).toBeVisible();
    click('Disconnect');
    click('Disconnect');
    await screen.findByText(/confirm disconnection/);
    await tick(6000);
    expect(axios.get).toHaveBeenCalledTimes(1);
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(axios.post).toHaveBeenCalledWith(route, { action: 'disconnect', review: connected.review, expected_revision: 3, https_port: null }, expect.anything());
  });

test('requires explicit removal of an earlier device before allowing Connect', async () => {
  axios.get.mockResolvedValueOnce({ data: { ...off, state: 'review_device' } });
  axios.post.mockResolvedValueOnce({ data: off });
  inspect();
  click('Camera');
  await screen.findByText(/device or project changed/);
  expect(screen.queryByRole('button', { name: 'Connect' })).not.toBeInTheDocument();
  click('Disconnect');
  expect(axios.post).not.toHaveBeenCalled();
  click('Disconnect');
  await screen.findByText(/Camera off/);
  expect(button('Connect')).toBeEnabled();
  expect(axios.post).toHaveBeenCalledTimes(1);
});

test.each([undefined, null, 'a'.repeat(63), 'F'.repeat(64), 'z'.repeat(64)])(
  'blocks changes until the server supplies a valid pairing review', async review => {
    axios.get.mockResolvedValueOnce({ data: { ...connected, review } });
    inspect();
    click('Camera');
    await screen.findByText(/status unavailable/);
    expect(screen.queryByRole('button', { name: /connect/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Disconnect' })).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

test('a replaced pairing requires another deliberate decision against the new review', async () => {
  const replacement = { ...connected, review: '5'.repeat(64) };
  axios.get.mockResolvedValueOnce({ data: connected }).mockResolvedValueOnce({ data: replacement });
  axios.post.mockRejectedValueOnce({ response: { status: 409 } }).mockResolvedValueOnce({ data: replacement });
  inspect();
  click('Camera');
  await screen.findByText(/Pairing saved/);
  click('Reconnect');
  await screen.findByText(/Change unconfirmed/);
  await screen.findByText(/Pairing saved/);
  expect(axios.post).toHaveBeenCalledTimes(1);
  await act(async () => click('Reconnect'));
  expect(button('Reconnect')).toBeEnabled();
  expect(axios.post.mock.calls.map(([, body]) => body.review)).toEqual([connected.review, replacement.review]);
});

test('explains who can connect a detected camera without reading administrator data', () => {
  useAuth.mockReturnValue({ ...auth, role: 'viewer' });
  inspect();
  expect(screen.getByText(/administrator.*camera access/i)).toBeVisible();
  expect(axios.get).not.toHaveBeenCalled();
});

test('clipboard denial leaves a usable comparison and a manual alternative', async () => {
  axios.get.mockResolvedValueOnce({ data: approval });
  inspect();
  click('Camera');
  await screen.findByText('A592B4');
  await act(async () => click('Copy code'));
  expect(screen.getByText(/select the code/i)).toBeVisible();
  expect(screen.getByText('A592B4')).toBeVisible();
});

test('the setup link keeps focus in the dialog and Escape returns to Camera', async () => {
  axios.get.mockResolvedValueOnce({ data: off });
  inspect(heartbeat, { action: 'camera' });
  await screen.findByText(/for viewing only/);
  expect(button('Close')).toHaveFocus();
  expect(axios.post).not.toHaveBeenCalled();
  fireEvent.keyDown(button('Close'), { key: 'Escape' });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(button('Camera')).toHaveFocus();
});

test.each(['expired', 'declined'])('a request that is %s retires the code and offers Connect', async state => {
  axios.get.mockResolvedValueOnce({ data: approval }).mockResolvedValueOnce({ data: { ...connected, state } });
  inspect();
  click('Camera');
  await screen.findByText('A592B4');
  await tick(2000);
  expect(await screen.findByText(new RegExp(state))).toBeVisible();
  expect(screen.queryByText('A592B4')).not.toBeInTheDocument();
  expect(button('Connect')).toBeEnabled();
  await tick(5000);
  expect(axios.get).toHaveBeenCalledTimes(2);
  expect(axios.post).not.toHaveBeenCalled();
});

test('disconnect is visible, requires confirmation, and Back keeps the connection', async () => {
  axios.get.mockResolvedValueOnce({ data: connected });
  inspect();
  click('Camera');
  await screen.findByText(/Pairing saved/);
  expect(screen.queryByText(/Camera connected/)).toBeNull();
  expect(screen.getByText(/If access changed, select Reconnect/)).toBeVisible();
  expect(button('Disconnect')).toBeVisible();
  expect(within(screen.getByRole('dialog')).queryByRole('group', { hidden: true })).not.toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Overview' })).toHaveAttribute('href', '/');
  expect(screen.getByText(/select the camera icon to watch/)).toBeVisible();
  click('Disconnect');
  expect(screen.getByText(/Remove camera access for this station and disable the project preview/)).toBeVisible();
  expect(screen.getByText(/This leaves PixEagle and the camera running/)).toBeVisible();
  click('Back');
  expect(button('Reconnect')).toBeVisible();
  expect(axios.post).not.toHaveBeenCalled();
});

test('a different station retains access and the receiving station can try a new Connect', async () => {
  axios.get.mockResolvedValueOnce({ data: { ...connected, state: 'station_in_use', camera_origin: approval.camera_origin } });
  axios.post.mockResolvedValueOnce({ data: approval });
  inspect();
  click('Camera');
  await screen.findByText(/Another station is connected/);
  expect(screen.getByRole('link', { name: 'Review access in PixEagle' }))
    .toHaveAttribute('href', approval.camera_origin + '/pixeagle/camera-pairing');
  expect(axios.post).not.toHaveBeenCalled();
  click('Connect');
  await screen.findByText('A592B4');
  expect(axios.post).toHaveBeenCalledTimes(1);
  expect(axios.post).toHaveBeenCalledWith(route, expect.objectContaining({ action: 'connect' }), expect.anything());
});

test.each([undefined, 'http://camera.example', 'https://camera.example/other'])(
  'a station conflict without a trusted address (%s) keeps Connect available', async camera_origin => {
    axios.get.mockResolvedValueOnce({ data: { ...connected, state: 'station_in_use', camera_origin } });
    inspect();
    click('Camera');
    await screen.findByText(/Another station is connected/);
    expect(screen.queryByRole('link', { name: 'Review access in PixEagle' })).toBeNull();
    expect(button('Connect')).toBeEnabled();
  },
);

test('retiring a lost camera needs its own review and keeps the unconfirmed removal visible', async () => {
  axios.get.mockResolvedValueOnce({ data: { ...off, state: 'disconnect' } });
  axios.post.mockResolvedValueOnce({ data: { ...off, unconfirmed_removal: true } });
  inspect();
  click('Camera');
  fireEvent.click(await screen.findByText('Original camera replaced?'));
  click('Retire pairing');
  expect(screen.getByText(/Remote removal remains unconfirmed/)).toBeVisible();
  expect(axios.post).not.toHaveBeenCalled();
  click('Retire pairing');
  await screen.findByText(/Removal on a previous camera remains unconfirmed/);
  expect(button('Connect')).toBeEnabled();
  expect(axios.post).toHaveBeenCalledWith(route, { action: 'retire', review: off.review,
    expected_revision: null, https_port: null }, expect.anything());
});
