import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AircraftInspector, AircraftTile } from './FleetAircraft';
import { buildAircraftViewModel } from './fleetViewModel';
import { fleetAttentionSnapshot } from './useFleetAttention';
import { DRONE_MISSION_TYPES } from '../../constants/droneConstants';

const NOW = 1780000000000;
const aircraft = (extra = {}, now = NOW) => buildAircraftViewModel({
  preflight_last_update: NOW, hw_id: '7', pos_id: '3', callsign: 'Scout', update_time: NOW / 1000, telemetry_available: true,
  heartbeat_last_seen: NOW / 1000, heartbeat_network_info: { wifi: { signal_strength_percent: 72 } },
  is_armed: false, landed_state: 1, flight_mode: 0x03040000, mission: DRONE_MISSION_TYPES.SMART_SWARM,
  battery_remaining_percent: 80, battery_voltage: 16.1, battery_timestamp_ms: NOW, position_alt: 1200,
  gps_fix_type: 6, gps_raw_timestamp_ms: NOW, satellites_visible: 18, ...extra,
}, now);

function tile(item = aircraft(), selected = false) {
  const props = { item, selected, inspected: false, onInspect: jest.fn(), onToggle: jest.fn() };
  return { ...render(<AircraftTile {...props} />), props };
}

test('hover details and keyboard description share current SSID/voltage without adding nested controls',()=>{
  const model=aircraft({heartbeat_network_info:{primary_link:{type:'wifi',interface:'wlan0',ssid:'Demo network',signal_strength_percent:34}}});
  const {container,props}=tile(model);
  const button=screen.getByRole('button',{name:'Inspect Scout · H7'});
  expect(container.querySelector('.fleet-wifi-gauge')).toHaveAttribute('data-level','2');
  expect(container.querySelector('.fleet-aircraft__metric--link').title).toContain('SSID Demo network');
  expect(document.getElementById(button.getAttribute('aria-describedby'))).toHaveTextContent('16.1V');
  expect(button.querySelectorAll('button,input,[tabindex]')).toHaveLength(0);
  fireEvent.focus(button);fireEvent.keyDown(button,{key:'Escape'});
  expect(button.querySelector('.fleet-aircraft__focus-help')).toHaveClass('fleet-visually-hidden');
  expect(props.onInspect).not.toHaveBeenCalled();expect(props.onToggle).not.toHaveBeenCalled();
});

test('tile exposes compact identity and inspection without editing command recipients', () => {
  const { props, container } = tile();
  expect(screen.getByText('H7 · P3')).toBeInTheDocument();
  expect(screen.getByLabelText('Flight mode: Hold')).toBeInTheDocument();
  expect(screen.getByLabelText('Altitude: 1200.0 m MSL')).toBeInTheDocument();
  expect(screen.getByLabelText('GNSS: RTK fixed · 18 sats')).toBeInTheDocument();
  expect(screen.getByLabelText('Link: Fresh · 0s · Wi-Fi 72%')).toBeInTheDocument();
  expect(screen.getByLabelText('Mission: Smart Swarm')).toBeInTheDocument();
  expect(container.querySelector('.fleet-state-symbol')).toHaveAttribute('data-state', 'grounded');
  expect(container.querySelector('article')).toHaveAttribute('data-readiness', 'unknown');
  expect(container.querySelector('.fleet-aircraft__schematic')).toBeInTheDocument();
  expect(container.querySelector('.fleet-aircraft__instruments')).toBeInTheDocument();
  expect(screen.queryByText('Details')).not.toBeInTheDocument();
  expect(container.querySelector('.fleet-aircraft__metric--battery')).toHaveAttribute('title',expect.stringContaining('16.1V'));
  expect(container.querySelector('.fleet-battery-gauge')).toHaveAttribute('data-charge','80');
  expect(screen.getByRole('checkbox', { name: 'Include Scout (H7)' })).not.toBeChecked();
  expect(props.onInspect).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Inspect Scout · H7' }));
  expect(props.onInspect).toHaveBeenCalledWith('7');
  expect(props.onToggle).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Include Scout (H7)' }));
  expect(props.onToggle).toHaveBeenCalledWith('7');
  expect(props.onInspect).toHaveBeenCalledTimes(1);
});

test('normal idle cards omit routine mission prose but retain all details in inspection', () => {
  tile(aircraft({ mission: DRONE_MISSION_TYPES.NONE }));
  expect(screen.queryByLabelText(/Mission:/)).not.toBeInTheDocument();
  expect(screen.getByText('80%')).toBeInTheDocument();
  expect(screen.queryByText('Fresh')).not.toBeInTheDocument();
  expect(screen.getByLabelText('Link: Fresh · 0s · Wi-Fi 72%')).toHaveTextContent('');
  expect(screen.getByText('RTK fixed')).toBeInTheDocument();
});

test('compact data indicator inspects the same aircraft without changing command targets', () => {
  const item = aircraft({ data_settings_feed_current: true,
    data_settings_heartbeat: { online: true, presence: { heartbeat_recent: true },
      data_settings: { state: 'current', detail: 'Current station assignment.' } } });
  const { props } = tile(item, true);
  fireEvent.click(screen.getByLabelText('Data and settings: Synced'));
  expect(props.onInspect).toHaveBeenCalledWith('7');
  expect(props.onToggle).not.toHaveBeenCalled();
  expect(screen.getByRole('checkbox', { name: 'Include Scout (H7)' })).toBeChecked();
});

test('state has one anchor and instruments keep one comparison order', () => {
  const { container } = tile(aircraft({ readiness_status: 'ready' }));
  const anchor = container.querySelector('.fleet-aircraft__flight');
  expect(anchor.querySelector('.fleet-aircraft__portrait')).toBeInTheDocument();
  expect(anchor.querySelector('.fleet-aircraft__state')).toHaveTextContent('Grounded');
  expect(Array.from(container.querySelector('.fleet-aircraft__instruments').children)
    .map(node => node.getAttribute('aria-label').split(':')[0])).toEqual(['GNSS', 'Altitude', 'Link', 'Battery']);
  expect(container.querySelector('.fleet-aircraft__issue')).toBeNull();
  const inspect = screen.getByRole('button', { name: 'Inspect Scout · H7' });
  const description = document.getElementById(inspect.getAttribute('aria-describedby'));
  expect(description).toHaveTextContent('PX4 report unavailable');
  expect(description).toHaveClass('fleet-visually-hidden');
});

test('cached instrument values retain explicit accessible provenance without repeated visible prose', () => {
  const { container } = tile(aircraft({}, NOW + 20000));
  expect(screen.getByLabelText('Altitude: 1200.0 m MSL, Last known')).toHaveAttribute('data-stale', 'true');
  expect(screen.getByLabelText('Flight mode: Hold, Last known')).toHaveAttribute('data-stale', 'true');
  expect(container.querySelectorAll('.fleet-aircraft__metric em')).toHaveLength(0);
});

test('unknown measurements use a compact mark without inventing a measured value', () => {
  const item = aircraft();
  item.battery = { ...item.battery, text: 'Unknown', remaining: null };
  item.gps = { ...item.gps, label: 'Unknown' };
  item.altitude = { ...item.altitude, value: null };
  tile(item);
  expect(screen.getByLabelText('Battery: Unknown')).toHaveTextContent('—');
  expect(screen.getByLabelText('Altitude: Unknown')).toHaveTextContent('—');
  expect(screen.getByLabelText('GNSS: Unknown · 18 sats')).toHaveTextContent('—');
});

test('fresh cards do not display ticking second counters; inspection shows the configured address', () => {
  const model = aircraft({ ip: '192.0.2.7' });
  const view = tile(model);
  expect(screen.queryByText(/\d+s ago/)).not.toBeInTheDocument();
  expect(screen.getByLabelText('Link: Fresh · 0s · Wi-Fi 72%')).toHaveTextContent('');
  view.unmount();
  render(<MemoryRouter><AircraftInspector item={model} onClose={jest.fn()} onAction={jest.fn()} onMove={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('192.0.2.7')).toBeInTheDocument();
  const age = screen.getByText('0s ago');
  expect(age.closest('details')).toBeNull();
  expect(screen.getAllByText('Telemetry age')).toHaveLength(1);
  expect(screen.queryByText('Height sample age')).not.toBeInTheDocument();
});

test.each([
  [{ primary_link: { type: 'ethernet', interface: 'end0' }, wifi: { signal_strength_percent: 72 } }, 'Ethernet'],
  [{ primary_link: { type: 'wifi', interface: 'wlan0' }, wifi: { signal_strength_percent: 72 } }, 'Wi-Fi · 72%'],
  [null, 'Unknown'],
])('inspector labels the reported transport without an unrelated Wi-Fi row', (network, expected) => {
  const model = aircraft({ heartbeat_network_info: network });
  render(<MemoryRouter><AircraftInspector item={model} onClose={jest.fn()} onAction={jest.fn()} onMove={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('Network', { selector: 'dt' }).nextElementSibling).toHaveTextContent(expected);
  expect(screen.queryByText('Wi-Fi signal')).not.toBeInTheDocument();
});

test('Ethernet card uses the wired symbol and never presents another radio signal', () => {
  const { container } = tile(aircraft({ heartbeat_network_info: {
    primary_link: { type: 'ethernet', interface: 'end0' }, wifi: { signal_strength_percent: 72 },
  } }));
  expect(screen.getByLabelText('Link: Fresh · 0s · Ethernet')).toHaveTextContent('');
  expect(container.querySelector('.fleet-aircraft__metric--link svg')).toBeInTheDocument();
  expect(screen.queryByText('72%')).not.toBeInTheDocument();
});

test('stale network details clearly mark the cached transport without a cached signal', () => {
  const model = aircraft({}, NOW + 20000);
  render(<MemoryRouter><AircraftInspector item={model} onClose={jest.fn()} onAction={jest.fn()} onMove={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('Network', { selector: 'dt' }).nextElementSibling).toHaveTextContent('Wi-Fi · last known');
  expect(screen.queryByText('72%')).not.toBeInTheDocument();
});

test('the PX4 border stays unconfirmed while the link badge shows initialization', () => {
  const view = tile(aircraft({ readiness_status: 'ready' }));
  expect(view.container.querySelector('article')).toHaveAttribute('data-px4-arming', 'unconfirmed');
  view.rerender(<AircraftTile {...view.props} item={aircraft({
    node_boot_status: { phase: 'starting_mds', status: 'running', timestamp: NOW },
  }, NOW + 20000)} />);
  expect(screen.getByLabelText('Initializing')).toHaveAttribute('data-status', 'initializing');
  expect(screen.queryByLabelText('Telemetry clear')).not.toBeInTheDocument();
  expect(screen.getByText('Flight state unknown')).toBeInTheDocument();
});

test('a stale heartbeat stays in link details while the prioritized alert can open inspection', () => {
  const item = aircraft({
    readiness_status: 'warning',
    heartbeat_last_seen: (NOW - 20000) / 1000,
    preflight_blockers: [{ message: 'Heading estimate not stable' }],
    preflight_warnings: [{ message: 'Battery check required' }],
  });
  const { props } = tile(item);
  expect(screen.getByLabelText('Link: Stale · 20s · Last reported Wi-Fi 72%')).toBeInTheDocument();
  expect(screen.queryByLabelText('Heartbeat stale')).not.toBeInTheDocument();
  const alert = screen.getByLabelText('Caution: 2 aircraft conditions');
  expect(alert).toHaveClass('tone-warning');
  fireEvent.click(alert);
  expect(props.onInspect).toHaveBeenCalledWith('7');
  expect(props.onToggle).not.toHaveBeenCalled();
  expect(screen.queryByText('MDS observation: Heading estimate not stable')).not.toBeInTheDocument();
  render(<MemoryRouter><AircraftInspector item={item} onClose={jest.fn()} onAction={jest.fn()} onMove={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('MDS observation: Heading estimate not stable')).toBeInTheDocument();
  expect(screen.getByText('Heartbeat', { selector: 'dt' }).nextElementSibling).toHaveTextContent('Stale · 20s');
});

test('caution is distinguished by shape/label, and an airborne vehicle never gains a ground-ready badge', () => {
  tile(aircraft({ landed_state: 2, readiness_status: 'ready', preflight_warnings: [{ message: 'Check link' }] }));
  expect(screen.getByLabelText('Caution: 1 aircraft conditions')).toHaveClass('tone-warning');
  expect(screen.queryByLabelText('Telemetry clear')).not.toBeInTheDocument();
  expect(screen.getByText('Airborne')).toBeInTheDocument();
});

test('loss of evidence overrides an old initializing/ready report without inventing a landed state', () => {
  tile(aircraft({ readiness_status: 'ready', node_boot_status: { phase: 'starting_mds', status: 'running', timestamp: NOW } }, NOW + 50000));
  expect(screen.getByLabelText('Link lost')).toHaveAttribute('data-status', 'lost');
  expect(screen.queryByLabelText('Initializing')).not.toBeInTheDocument();
  expect(screen.queryByLabelText('Telemetry clear')).not.toBeInTheDocument();
  expect(screen.getByText('Flight state unknown')).toBeInTheDocument();
});

test('stale tile preserves reported signal with dated details and never invents a flight phase', () => {
  const { container } = tile(aircraft({}, NOW + 20000));
  expect(screen.getByText('Flight state unknown')).toBeInTheDocument();
  expect(screen.getByLabelText('Flight mode: Hold, Last known')).toBeInTheDocument();
  expect(screen.getByLabelText('Altitude: 1200.0 m MSL, Last known')).toBeInTheDocument();
  expect(screen.getByLabelText('Link: Stale · 20s · Last reported Wi-Fi 72%')).toBeInTheDocument();
  expect(container.querySelector('.fleet-aircraft__metric--link')).toHaveTextContent('');
  expect(container.querySelector('.fleet-aircraft__metric--link').title).toContain('Last reported Wi-Fi 72%');
  expect(container.querySelector('.fleet-wifi-gauge')).toHaveAttribute('data-level', '3');
  expect(container.querySelector('article')).toHaveAttribute('data-availability', 'stale');
  expect(container.querySelector('.fleet-state-symbol')).toHaveAttribute('data-state', 'unknown');
});

test('heartbeat staleness and a brief flight telemetry gap leave the card visuals and recipients stable', () => {
  let state;
  const step = (elapsed, fields = {}) => {
    const now = NOW + elapsed;
    const item = aircraft({ update_time: now / 1000, heartbeat_last_seen: now / 1000, ...fields }, now);
    const result = fleetAttentionSnapshot(state, { aircraft: [item], summary: {} }, {
      nowMs: now, telemetry: { response: {} }, config: { response: {} },
    });
    state = result.state;
    return result.model.aircraft[0];
  };
  const view = tile(step(0), true);
  const card = view.container.querySelector('article');
  const wifi = card.querySelector('.fleet-wifi-gauge');
  const classes = card.className;
  const renderSample = (item) => view.rerender(<AircraftTile {...view.props} item={item} />);

  renderSample(step(1000, { heartbeat_last_seen: (NOW - 10000) / 1000 }));
  expect(card).toHaveAttribute('data-link-attention', 'pending');
  expect(card).toHaveAttribute('data-current', 'true');
  expect(card.className).toEqual(classes);
  expect(card.querySelector('.fleet-wifi-gauge')).toBe(wifi);
  expect(wifi).toHaveAttribute('data-level', '3');
  expect(card.querySelector('.fleet-aircraft__status-badge')).toBeNull();
  expect(screen.getByLabelText('Link: Stale · 11s · Last reported Wi-Fi 72%')).toBeInTheDocument();

  renderSample(step(4100, { heartbeat_last_seen: (NOW - 10000) / 1000 }));
  expect(card).toHaveAttribute('data-link-attention', 'active');
  expect(card.className).toEqual(classes);
  expect(card.querySelector('.fleet-aircraft__status-badge')).toBeNull();

  renderSample(step(4200, { telemetry_available: false }));
  expect(card).toHaveAttribute('data-current', 'false');
  expect(card).toHaveAttribute('data-link-attention', 'pending');
  expect(card.className).toEqual(classes);
  expect(card.querySelector('.fleet-wifi-gauge')).toBe(wifi);
  expect(card.querySelector('.fleet-aircraft__status-badge')).toBeNull();

  renderSample(step(4800));
  expect(card).toHaveAttribute('data-current', 'true');
  expect(card.querySelector('.fleet-aircraft__status-badge')).toBeNull();
  expect(screen.getByRole('checkbox', { name: 'Include Scout (H7)' })).toBeChecked();
  expect(view.props.onToggle).not.toHaveBeenCalled();

  renderSample(step(5000, { telemetry_available: false }));
  renderSample(step(8000, { telemetry_available: false }));
  expect(card).toHaveAttribute('data-link-attention', 'active');
  expect(screen.getByLabelText('Flight telemetry unavailable')).toHaveAttribute('data-status', 'delayed');
  expect(screen.getByRole('checkbox', { name: 'Include Scout (H7)' })).toBeChecked();
  expect(view.props.onToggle).not.toHaveBeenCalled();
});

test('airborne glyph does not turn a native ground-preflight status into an overall flight warning', () => {
  const { container } = tile(aircraft({ landed_state: 2, readiness_status: 'blocked' }));
  expect(screen.getByText('Airborne')).toBeInTheDocument();
  expect(container.querySelector('.fleet-state-symbol')).toHaveAttribute('data-state', 'airborne');
  expect(container.querySelector('.fleet-aircraft__readiness')).toBeNull();
});

test.each([undefined, nativeArmingReportForFlight(false), nativeArmingReportForFlight(true)])(
  'airborne condition uses native flight status rather than a ground arming report', report => {
    tile(aircraft({ is_armed: true, landed_state: 2,
      heartbeat_timestamp_ms: NOW, system_status: 4, px4_arming_report: report }));
    expect(screen.getByRole('article')).toHaveAttribute('data-px4-flight', 'active');
    expect(screen.getByRole('button', { name: 'Inspect Scout · H7' })).toHaveAttribute('title', 'PX4 Active · Airborne');
  });

function nativeArmingReportForFlight(canArm) {
  return { source: 'px4_events', custom_mode: 0x03040000, mode: 'Hold', can_arm: canArm,
    expires_at_gcs_ms: NOW - 1, revision: 'a'.repeat(24) };
}

test.each([[5, 'Critical'], [6, 'Emergency'], [8, 'Flight Termination']])(
  'native airborne fault %s remains visible independently of pre-arm probes', (status, label) => {
    tile(aircraft({ is_armed: true, landed_state: 2,
      heartbeat_timestamp_ms: NOW, system_status: status }));
    expect(screen.getByRole('article')).toHaveAttribute('data-px4-flight', 'fault');
    expect(screen.getByRole('button', { name: 'Inspect Scout · H7' })).toHaveAttribute('title', `PX4 ${label} · Airborne`);
  });

test('armed alone and stale native status cannot manufacture an active airborne condition', () => {
  const view = tile(aircraft({ is_armed: true, landed_state: null, heartbeat_timestamp_ms: NOW, system_status: 4 }));
  expect(screen.getByRole('article')).not.toHaveAttribute('data-px4-flight', 'active');
  view.rerender(<AircraftTile {...view.props} item={aircraft({ is_armed: true, landed_state: 2,
    heartbeat_timestamp_ms: NOW - 11000, system_status: 4 })} />);
  expect(screen.getByRole('article')).toHaveAttribute('data-px4-flight', 'unconfirmed');
});

test('brief flight-data loss retains the flight edge without concealing raw freshness or a new native fault', () => {
  const resources = nowMs => ({ nowMs, telemetry: {}, config: {} });
  const step = (previous, elapsed, fields) => fleetAttentionSnapshot(previous?.state,
    { aircraft: [aircraft({ is_armed: true, landed_state: 2, system_status: 4,
      heartbeat_timestamp_ms: NOW + elapsed, ...fields }, NOW + elapsed)], summary: {} }, resources(NOW + elapsed));
  const normal = step(null, 0, {});
  const view = tile(normal.model.aircraft[0]);
  const brief = step(normal, 1000, { telemetry_available: false });
  view.rerender(<AircraftTile {...view.props} item={brief.model.aircraft[0]} />);
  expect(screen.getByRole('article')).toHaveAttribute('data-px4-flight', 'active');
  expect(screen.getByRole('article')).toHaveAttribute('data-current', 'false');
  expect(screen.getByRole('button', { name: 'Inspect Scout · H7' })).toHaveAttribute('title', 'Last reported · PX4 Active · Airborne');
  const fault = step(brief, 1500, { system_status: 5 });
  view.rerender(<AircraftTile {...view.props} item={fault.model.aircraft[0]} />);
  expect(screen.getByRole('article')).toHaveAttribute('data-px4-flight', 'fault');
  expect(fault.model.summary.attention).toBe(1);
});

test.each([NOW - 60000, NOW + 1000, 0, null])('an unavailable phase clock %s cannot create a green flight edge', timestamp => {
  tile(aircraft({ is_armed: true, landed_state: 2,
    landed_state_timestamp_ms: timestamp, heartbeat_timestamp_ms: NOW, system_status: 4 }));
  expect(screen.getByRole('article')).not.toHaveAttribute('data-px4-flight', 'active');
});

test('a native critical report remains an inspectable alert with an unknown flight phase', () => {
  const item = aircraft({ is_armed: true, landed_state: null, heartbeat_timestamp_ms: NOW, system_status: 5 });
  tile(item);
  expect(screen.getByRole('article')).toHaveAttribute('data-px4-flight', 'fault');
  expect(item.issues).toContainEqual(expect.objectContaining({ key: 'native-flight', label: 'PX4 Critical' }));
  expect(item.attention).toBe(true);
  render(<MemoryRouter><AircraftInspector item={item} onClose={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('PX4 Critical', { selector: 'li' })).toBeVisible();
});

test('a retained native fault keeps its alert and attention count during a brief gap', () => {
  const resources = nowMs => ({ nowMs, telemetry: {}, config: {} });
  const model = item => ({ aircraft: [item], summary: {} });
  const normal = fleetAttentionSnapshot(null, model(aircraft({ is_armed: true, landed_state: 2,
    system_status: 5, heartbeat_timestamp_ms: NOW })), resources(NOW));
  const gap = fleetAttentionSnapshot(normal.state, model(aircraft({ telemetry_available: false }, NOW + 1000)), resources(NOW + 1000));
  expect(gap.model.summary.attention).toBe(1);
  expect(gap.model.aircraft[0].issues).toContainEqual(expect.objectContaining({ key: 'native-flight' }));
});

test('airborne inspection explains native state instead of reporting a missing ground arming probe', () => {
  const item = aircraft({ is_armed: true, landed_state: 2, system_status: 4, heartbeat_timestamp_ms: NOW });
  render(<MemoryRouter><AircraftInspector item={item} onClose={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('PX4 Active · Airborne')).toBeVisible();
  expect(screen.queryByText('PX4 report unavailable')).not.toBeInTheDocument();
  expect(screen.queryByRole('region', { name: 'PX4 arming report' })).not.toBeInTheDocument();
});

test('inspector uses current model identity for every action and retains decoded mode with raw code only in diagnostics', () => {
  const props = { item: aircraft({ landed_state: 2 }), onClose: jest.fn(), onAction: jest.fn(), onMove: jest.fn(), onMore: jest.fn() };
  const { rerender } = render(<MemoryRouter><AircraftInspector {...props} /></MemoryRouter>);
  const inspector = within(screen.getByRole('dialog', { name: 'Scout' }));
  expect(inspector.getByText('Hold', { selector: 'dd' })).toBeInTheDocument();
  fireEvent.click(inspector.getByRole('button', { name: 'Return' }));
  expect(props.onAction).toHaveBeenCalledWith('RETURN_RTL', props.item);
  fireEvent.click(inspector.getByRole('button', { name: 'More' }));
  expect(props.onMore).toHaveBeenCalledWith(props.item);
  const updated = aircraft({ landed_state: 1, readiness_status: 'ready', flight_mode: 0 });
  rerender(<MemoryRouter><AircraftInspector {...props} item={updated} /></MemoryRouter>);
  expect(inspector.getByText('Initializing', { selector: 'dd' })).toBeInTheDocument();
  expect(inspector.getByRole('button', { name: 'Move' })).toBeDisabled();
  fireEvent.click(inspector.getByRole('button', { name: 'Takeoff' }));
  expect(props.onAction).toHaveBeenLastCalledWith('TAKE_OFF', updated);
  fireEvent.click(inspector.getByRole('button', { name: 'More' }));
  expect(props.onMore).toHaveBeenLastCalledWith(updated);
});

test.each([
  [true, NOW + 5000, 0x03040000, 'allowed', 'PX4 can arm · Hold'],
  [false, NOW + 5000, 0x03040000, 'denied', 'PX4 cannot arm · Hold'],
  [true, NOW, 0x03040000, 'unconfirmed', 'PX4 report unavailable'],
  [true, NOW + 5000, 0x02040000, 'unconfirmed', 'PX4 report unavailable'],
])('the Overview border represents the applicable PX4 permission (%s, %s, %s)',
  (canArm, expiresAt, mode, border, label) => {
    const { container } = tile(aircraft({
      readiness_status: 'ready',
      px4_arming_report: { source: 'px4_events', mode: 'Hold', custom_mode: mode,
        can_arm: canArm, revision: 'a'.repeat(24), expires_at_gcs_ms: expiresAt },
    }));
    expect(container.querySelector('article')).toHaveAttribute('data-px4-arming', border);
    expect(screen.getByRole('button', { name: 'Inspect Scout · H7' })).toHaveAttribute('title', label);
    expect(container.querySelector('.px4-arming-badge')).not.toBeInTheDocument();
  });

test('the card still describes missing PX4 evidence as unavailable', () => {
  const { container } = tile(aircraft({ readiness_status: 'ready' }));
  expect(container.querySelector('article')).toHaveAttribute('data-px4-arming', 'unconfirmed');
  expect(screen.getByRole('button', { name: 'Inspect Scout · H7' })).toHaveAttribute('title', 'PX4 report unavailable');
});

const nativeArmingReport = (canArm) => ({
  source: 'px4_events', mode: 'Hold', custom_mode: 0x03040000,
  can_arm: canArm, revision: 'a'.repeat(24), expires_at_gcs_ms: NOW + 10000,
});

describe('brief PX4 report loss', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(NOW);
  });
  afterEach(() => jest.useRealTimers());

  test.each([[true, 'allowed'], [false, 'denied']])('a native verdict (%s) keeps its color through brief loss only', (canArm, border) => {
    const view = tile(aircraft({ px4_arming_report: nativeArmingReport(canArm) }));
    const card = view.container.querySelector('article');
    const inspect = screen.getByRole('button', { name: 'Inspect Scout · H7' });
    expect(card).toHaveAttribute('data-px4-arming', border);
    view.rerender(<AircraftTile {...view.props} item={aircraft()} />);
    expect(card).toHaveAttribute('data-px4-arming', border);
    expect(inspect).toHaveAccessibleDescription(/Last reported/);
    act(() => jest.advanceTimersByTime(3000));
    expect(card).toHaveAttribute('data-px4-arming', 'unconfirmed');
    expect(inspect).toHaveAccessibleDescription(/PX4 report unavailable/);
  });

  test.each([
    ['new denial', { px4_arming_report: nativeArmingReport(false) }, 'denied'],
    ['flight mode', { flight_mode: 0x02040000 }, 'unconfirmed'],
    ['node identity', { node_uuid: 'new-node' }, 'unconfirmed'],
    ['node boot', { node_boot_status: { boot_id: 'new-boot' } }, 'unconfirmed'],
    ['endpoint', { ip: '192.0.2.9' }, 'unconfirmed'],
  ])('%s replaces a retained positive verdict immediately', (_change, fields, border) => {
    const original = { node_uuid: 'old-node', node_boot_status: { boot_id: 'old-boot' }, ip: '192.0.2.7' };
    const view = tile(aircraft({ ...original, px4_arming_report: nativeArmingReport(true) }));
    const card = view.container.querySelector('article');
    view.rerender(<AircraftTile {...view.props} item={aircraft(original)} />);
    expect(card).toHaveAttribute('data-px4-arming', 'allowed');
    view.rerender(<AircraftTile {...view.props} item={aircraft({ ...original, ...fields })} />);
    expect(card).toHaveAttribute('data-px4-arming', border);
    expect(screen.getByRole('button', { name: 'Inspect Scout · H7' })).not.toHaveAccessibleDescription(/Last reported/);
  });
});

test('missing battery and an observed state 0 remain distinct from a PX4 denial in Details', () => {
  const item = aircraft({ battery_voltage: 0, battery_remaining_percent: null, battery_timestamp_ms: 0,
    system_status: 0, heartbeat_timestamp_ms: NOW });
  render(<MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
    <AircraftTile item={item} onInspect={jest.fn()} onToggle={jest.fn()} />
    <AircraftInspector item={item} onClose={jest.fn()} />
  </MemoryRouter>);
  expect(screen.getByTitle('Battery unavailable')).toHaveTextContent('—');
  expect(screen.queryByText('0%')).not.toBeInTheDocument();
  expect(screen.getByText('0 · Flight controller status unknown').closest('details')).toBeInTheDocument();
  expect(within(screen.getByRole('region', { name: 'PX4 arming report' })).getByText('PX4 report unavailable')).toBeInTheDocument();
});

test('a known common elevation keeps its datum on the tile, keyboard description and touch inspector', () => {
  const item = aircraft({ altitude_report: {
    display_m: 5, source: 'relative_home', label: 'REL',
    sources: { absolute_msl: { valid: true, value_m: 1283.2, fresh: false, age_ms: 4500 } },
  } });
  const view = tile(item);
  expect(screen.getByLabelText('Altitude: 1283.2 m AMSL, Last known')).toHaveTextContent('1283 m AMSL');
  expect(screen.getByRole('button', { name: 'Inspect Scout · H7' }))
    .toHaveAccessibleDescription(/1283\.2 m AMSL.*Last known/);
  view.unmount();
  render(<MemoryRouter><AircraftInspector item={item} onClose={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('Altitude', { selector: 'dt' }).nextElementSibling)
    .toHaveTextContent(/1283\.2 m AMSL · last known.*above mean sea level/);
});

test('a home-only observation is unavailable in the common elevation instrument', () => {
  tile(aircraft({ altitude_report: { display_m: 5, source: 'relative_home', label: 'REL' } }));
  expect(screen.getByLabelText('Altitude: Unknown')).toBeInTheDocument();
});

test.each([[0, '0.0'], [-2.54, '-2.5'], [7.256789, '7.3']])('inspector displays PX4 local altitude %s without common elevation and ages the cached sample', (value, expected) => {
  const data = { __runtimeClock: { receivedAtMs: NOW, referenceNowMs: NOW }, altitude_report: {
    sources: { local_ned: { value_m: value, valid: true, fresh: true, age_ms: 1000, timing_status: 'known', label: 'LCL' } },
  } };
  const props = { item: aircraft(data), onClose: jest.fn(), onAction: jest.fn(), onMove: jest.fn() };
  const { rerender } = render(<MemoryRouter><AircraftInspector {...props} /></MemoryRouter>);
  const fact = label => screen.getByText(label, { selector: 'dt' }).nextElementSibling;
  expect(fact('Altitude')).toHaveTextContent('Unknown');
  expect(fact('Local altitude (LCL)')).toHaveTextContent(`${expected} m LCL`);
  expect(fact('Local altitude (LCL)')).not.toHaveTextContent('last known');
  expect(fact('Ground clearance')).toHaveTextContent('Unavailable');
  rerender(<MemoryRouter><AircraftInspector {...props} item={aircraft(data, NOW + 2500)} /></MemoryRouter>);
  expect(fact('Local altitude (LCL)')).toHaveTextContent(`${expected} m LCL · last known`);
  rerender(<MemoryRouter><AircraftInspector {...props} item={aircraft({ altitude_report: { sources: {} } })} /></MemoryRouter>);
  expect(fact('Local altitude (LCL)')).toHaveTextContent('Unavailable');
});

test.each([
  [{ fresh: false }, '2.0 m LCL · last known'],
  [{ timing_status: 'future', age_ms: null }, '2.0 m LCL · last known'],
  [{ timing_status: 'unknown', age_ms: null }, '2.0 m LCL · last known'],
  [{ valid: false }, 'Unavailable'],
  [{ value_m: null }, 'Unavailable'],
  [{ value_m: false }, 'Unavailable'],
])('inspector preserves local sample validity and timing (%j)', (sample, expected) => {
  const model = aircraft({ altitude_report: { sources: {
    local_ned: { value_m: 2, valid: true, fresh: true, age_ms: 0, timing_status: 'known', label: 'LCL', ...sample },
    baro: { value_m: 20, valid: true, fresh: false, age_ms: 5000, label: 'BARO' },
  } } });
  render(<MemoryRouter><AircraftInspector item={model} onClose={jest.fn()} onAction={jest.fn()} onMove={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('Local altitude (LCL)', { selector: 'dt' }).nextElementSibling).toHaveTextContent(expected);
  expect(screen.getByText('BARO', { selector: 'dt' }).nextElementSibling).toHaveTextContent('20.0 m · last known');
  expect(screen.queryByText(/at last report/)).not.toBeInTheDocument();
  expect(screen.queryByText('LCL', { selector: 'dt' })).not.toBeInTheDocument();
});


test('inspection retains routine state in the display grace while native mode and raw age update', () => {
  const prior = aircraft({ is_armed: true, landed_state: 2 });
  const current = aircraft({ telemetry_available: false, flight_mode: 0x06040000 }, NOW + 1000);
  current.presentation = prior;
  render(<MemoryRouter><AircraftInspector item={current} onClose={jest.fn()} onAction={jest.fn()} onMove={jest.fn()} /></MemoryRouter>);
  expect(screen.getByText('Last known · reconnecting')).toBeInTheDocument();
  expect(screen.queryByText('Live telemetry')).not.toBeInTheDocument();
  expect(screen.getByText('Airborne', { selector: 'strong' })).toBeInTheDocument();
  expect(screen.getByText('Telemetry age', { selector: 'dt' }).nextElementSibling).toHaveTextContent('1s ago');
  expect(screen.getByText('Flight mode', { selector: 'dt' }).nextElementSibling).toHaveTextContent('Land');
});

test('revision and settings have independent names and do not claim readiness when offline', () => {
  const item = aircraft({ data_settings_feed_current: true,
    data_settings_heartbeat: { online: true, presence: { heartbeat_recent: true }, data_settings: { state: 'pending' } },
    software_revision: { commit: 'abc123456', status: 'clean' }, station_revision: { commit: 'abc123456' } });
  tile(item, false);
  expect(screen.getByLabelText('Software: Up to date')).toBeVisible();
  expect(screen.getByLabelText('Data and settings: Pending')).toBeVisible();
  expect(aircraft({ ...item.raw, data_settings_feed_current: false }).software.state).toBe('unknown');
});
