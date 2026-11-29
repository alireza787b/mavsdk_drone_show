import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ReconnectRehearsal from './ReconnectRehearsal';
import { ReconnectRehearsalProvider } from './ReconnectRehearsalContext';
import { resolveAddressChoice } from './AddressChoice';
import FleetAlertsPanel from '../fleet-overview/FleetAlertsPanel';
import { FleetAlertsProvider } from '../fleet-overview/FleetAlertsContext';

let mockCatalogEnabled;
jest.mock('./ReconnectRehearsalContext', () => ({
  ...jest.requireActual('./ReconnectRehearsalContext'), rehearsalEnabled: true,
  get catalogRehearsalEnabled() { return mockCatalogEnabled; },
}));

const target = { revision: 4, software: 'abcdef123456789', data: '0987654321', callsign: 'Bravo' };
const node = { id: 'H2', online: true, ...target, state: 'address', dataState: 'pending', softwareState: 'verified',
  configuredIp: '192.0.2.22', reportedIp: '192.0.2.42', lastReportAt: '2026-06-20T00:00:00Z' };
const initial = { generation: 5, desired: target, project: 'Bench', nodes: [
  { ...node, id: 'H1', state: 'verified', configuredIp: '192.0.2.21', reportedIp: '192.0.2.21' }, node] };
let current;
const oldFetch = global.fetch;
beforeEach(() => {
  mockCatalogEnabled = false;
  current = initial;
  global.fetch = jest.fn(async (url, options) => {
    if (options.method === 'POST') {
      const payload = JSON.parse(options.body);
      if (payload.action === 'cancel_saved' || payload.action === 'rollback_saved') {
        current = { ...current, generation: current.generation + 1, nodes: current.nodes.map(item => item.id !== payload.node ? item
          : payload.action === 'cancel_saved' ? { ...item, desired: item.lastVerified, canCancel: false, canRollback: true }
            : { ...item, desired: item.previousVerified, canRollback: false, canCancel: true, dataState: 'pending' }) };
        return { ok: true, json: async () => current };
      }
      const next = payload.action === 'address' ? { state: 'failed', error: 'Setup readback failed', done: 2, total: 3 }
        : { state: 'syncing', done: 1, total: 3 };
      current = { ...current, generation: current.generation + 1, nodes: [current.nodes[0], { ...node, ...next }] };
    }
    return { ok: true, json: async () => current };
  });
});

test('shows per-aircraft assigned and verified catalog history and scopes cancellation and rollback', async () => {
  mockCatalogEnabled = true;
  const release1 = { ...target, projectName: 'Catalog project', projectId: 'saved', revision: 1, data: '1111111111', callsign: 'Alpha' };
  const release2 = { ...release1, revision: 2, data: '2222222222', callsign: 'Beta' };
  const release3 = { ...release1, revision: 3, data: '3333333333', callsign: 'Gamma' };
  current = { catalogEnabled: true, generation: 5, libraryId: 'test-library', mode: 'sitl', nodes: [{ ...initial.nodes[0], revision: null, data: null,
    desired: { software: target.software }, dataState: 'unverified' }, { ...node, ...release2, online: false,
    state: 'offline', dataState: 'pending', desired: release3, lastVerified: release2, previousVerified: release1, canCancel: true }] };
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ReconnectRehearsalProvider><ReconnectRehearsal /></ReconnectRehearsalProvider></MemoryRouter>);
  const inspect = await screen.findByRole('region', { name: 'Inspect bench aircraft' });
  const find = within(inspect);
  expect(screen.queryByRole('textbox', { name: 'Fixture callsign' })).not.toBeInTheDocument();
  const setupRow = find.getByRole('row', { name: /Setup/ });
  expect(within(setupRow).getAllByRole('cell')[0]).toHaveTextContent('Catalog projectr3 · 33333333');
  expect(within(setupRow).getAllByRole('cell')[1]).toHaveTextContent('Catalog projectr2 · 22222222Pending');
  expect(find.getByText('Gamma')).toBeVisible();
  expect(find.getByText('Beta')).toBeVisible();
  expect(find.queryByRole('button', { name: 'Roll back to previous verified' })).not.toBeInTheDocument();
  fireEvent.click(find.getByRole('button', { name: 'Cancel pending assignment' }));
  fireEvent.click(await find.findByRole('button', { name: 'Roll back to previous verified' }));
  await waitFor(() => expect(within(setupRow).getAllByRole('cell')[0]).toHaveTextContent('r1 · 11111111'));
  expect(within(setupRow).getAllByRole('cell')[1]).toHaveTextContent('r2 · 22222222');
  expect(posts()).toEqual([{ action: 'cancel_saved', generation: 5, library_id: 'test-library', mode: 'sitl', node: 'H2' },
    { action: 'rollback_saved', generation: 6, library_id: 'test-library', mode: 'sitl', node: 'H2' }]);
  fireEvent.click(screen.getByRole('button', { name: 'Inspect H1' }));
  expect(screen.getByRole('region', { name: 'Inspect bench aircraft' })).toHaveTextContent('Not assigned');
  expect(screen.queryByRole('button', { name: 'Cancel pending assignment' })).not.toBeInTheDocument();
});
afterEach(() => { global.fetch = oldFetch; });
const posts = () => global.fetch.mock.calls.filter(([, options]) => options.method === 'POST').map(([, options]) => JSON.parse(options.body));

test('requires an explicit unique return address and shows server verification progress on retry', async () => {
  const view = render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ReconnectRehearsalProvider><ReconnectRehearsal /></ReconnectRehearsalProvider></MemoryRouter>);
  const inspect = await screen.findByRole('region', { name: 'Inspect bench aircraft' });
  const find = within(inspect);
  expect(find.getByRole('button', { name: 'Confirm address' })).toBeDisabled();
  fireEvent.click(find.getByRole('radio', { name: 'Custom address' }));
  fireEvent.change(find.getByRole('textbox'), { target: { value: '192.0.2.21' } });
  expect(find.getByText(/belongs to H1/)).toBeVisible();
  expect(find.getByRole('button', { name: 'Confirm address' })).toBeDisabled();
  expect(posts()).toEqual([]);
  fireEvent.click(find.getByRole('radio', { name: 'Reported address' }));
  fireEvent.click(find.getByRole('button', { name: 'Confirm address' }));
  expect(await find.findByText('Setup readback failed')).toBeVisible();
  expect(posts()[0]).toEqual({ action: 'address', generation: 5, node: 'H2', choice: 'reported', ip: '192.0.2.42' });
  fireEvent.click(find.getByRole('button', { name: 'Retry H2' }));
  await waitFor(() => expect(find.getByRole('progressbar')).toHaveAttribute('value', '1'));
  expect(posts()[1]).toEqual({ action: 'retry', node: 'H2', generation: 6 });
  const signal = global.fetch.mock.calls[0][1].signal;
  view.unmount();
  expect(signal.aborted).toBe(true);
});

test('preserves host and IPv6 enrollment choices and requires literal IPv4 on the bench', () => {
  for (const custom of ['test.example', '2001:db8::12']) {
    const options = { value: { choice: 'custom', custom } };
    expect(resolveAddressChoice(options)).toEqual({ address: custom, error: '' });
    expect(resolveAddressChoice({ ...options, ipv4Only: true }).error).toMatch(/IPv4/);
  }
});

test('opens one actionable master caution and removes it when the source reports recovery', async () => {
  current = { ...initial, nodes: [initial.nodes[0], { ...node, state: 'failed', error: 'Setup mismatch' }] };
  render(<MemoryRouter initialEntries={['/fleet-ops?bench=H1']} future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <FleetAlertsProvider><FleetAlertsPanel /><ReconnectRehearsal /></FleetAlertsProvider></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: 'Fleet alerts (1)' }));
  const dialog = screen.getByRole('dialog');
  expect(within(dialog).getAllByText('Setup mismatch')).toHaveLength(1);
  fireEvent.click(within(dialog).getByRole('link', { name: 'Inspect H2' }));
  expect(screen.getByRole('button', { name: 'Inspect H2' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(screen.getByRole('button', { name: 'Retry H2' }));
  expect(await screen.findByRole('button', { name: 'Fleet alerts (0)' })).toBeVisible();
});

test('sends independent software assignments without rewriting callsign', async () => {
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ReconnectRehearsalProvider><ReconnectRehearsal /></ReconnectRehearsalProvider></MemoryRouter>);
  const assign = await screen.findByRole('button', { name: 'Assign revision' });
  expect(assign).toBeDisabled();
  fireEvent.click(screen.getByText('Bench options'));
  fireEvent.change(screen.getByRole('combobox', { name: 'Assignment tracks' }), { target: { value: 'software' } });
  fireEvent.click(assign);
  await waitFor(() => expect(posts()).toEqual([{ action: 'assign', scope: 'software', generation: 5 }]));
});

test('offline delivery stays pending in Fleet Ops without raising master caution', async () => {
  current = { ...initial, nodes: [initial.nodes[0], { ...node, online: false, state: 'offline', revision: 2,
    software: '12de34fa', data: 'dcba9876', softwareState: 'pending', dataState: 'pending' }] };
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <FleetAlertsProvider><FleetAlertsPanel /><ReconnectRehearsal /></FleetAlertsProvider></MemoryRouter>);
  const inspect = await screen.findByRole('region', { name: 'Inspect bench aircraft' });
  expect(within(inspect).getByText('Offline')).toBeVisible();
  expect(within(inspect).getAllByText('Pending')).toHaveLength(2);
  expect(screen.getByRole('button', { name: 'Fleet alerts (0)' })).toBeVisible();
});

test('an offline peer reserves its configured route and releases its last reported route', async () => {
  current = { ...initial, nodes: [{ ...initial.nodes[0], online: false, state: 'offline', reportedIp: '192.0.2.62' }, node] };
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <ReconnectRehearsalProvider><ReconnectRehearsal /></ReconnectRehearsalProvider></MemoryRouter>);
  fireEvent.click(await screen.findByRole('radio', { name: 'Custom address' }));
  const input = screen.getByRole('textbox', { name: 'Custom IPv4 address' });
  const confirm = screen.getByRole('button', { name: 'Confirm address' });
  fireEvent.change(input, { target: { value: '192.0.2.21' } });
  expect(confirm).toBeDisabled();
  fireEvent.change(input, { target: { value: '192.0.2.62' } });
  expect(confirm).toBeEnabled();
});

test('enrollment rejects invalid hosts and compares equivalent routes without changing the reviewed value', () => {
  const resolve = (custom, ip) => resolveAddressChoice({ value: { choice: 'custom', custom }, occupied: [{ id: 'H7', ip }] });
  for (const invalid of ['https://crew.test', 'pilot@crew.test', 'crew.test:443', '192.0.2.300', '010.0.0.1',
    'fe80::1%eth0', '[2001:db8::1]', 'a::b::c', ' node.test', 'host..test', 'n'.repeat(64) + '.test']) {
    expect(resolve(invalid).error).toMatch(/valid IP address or DNS hostname/);
  }
  for (const [reviewed, equivalent] of [['Bench.Example.', 'bench.example'],
    ['2001:0DB8:0000:0000:0000:0000:0000:0001', '2001:db8::1'],
    ['::ffff:192.0.2.1', '::ffff:c000:201']]) {
    expect(resolve(reviewed, equivalent).error).toMatch(/belongs to H7/);
    expect(resolve(reviewed, 'different.example')).toEqual({ address: reviewed, error: '' });
  }
});
