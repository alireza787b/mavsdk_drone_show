import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import FleetEnrollmentPage from './FleetEnrollmentPage';
import useFetch from '../hooks/useFetch';
import {
  acceptFleetCandidate,
  listEnrollmentHistory,
  getEnrollmentDecision,
  readAircraftConnections,
  readAircraftConfigurationRecovery,
  recoverFleetCandidate,
  rejectFleetCandidate,
  replaceFleetCandidate,
} from '../services/fleetEnrollmentApiService';

jest.mock('../hooks/useFetch');
jest.mock('../utilities/browserUuid', () => ({ browserUuid: () => 'dec15100-6666-4000-8888-000000000101' }));
jest.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ user: { username: 'practice' } }) }));
jest.mock('../services/fleetEnrollmentApiService', () => ({
  acceptFleetCandidate: jest.fn(),
  listEnrollmentHistory: jest.fn(),
  enrollmentDefinitionPath: id => '/api/v1/fleet/candidates/'+id+'/project-definition',
  finishEnrollmentDefinition: jest.fn(),
  getEnrollmentDecision: jest.fn(),
  readAircraftConnections: jest.fn(),
  readAircraftConfigurationRecovery: jest.fn(),
  ignoreFleetCandidate: jest.fn(),
  recoverFleetCandidate: jest.fn(),
  rejectFleetCandidate: jest.fn(),
  replaceFleetCandidate: jest.fn(),
}));

jest.setTimeout(15000);

const pageAt = (initialEntry = '/fleet-enrollment') => (
  <MemoryRouter
    initialEntries={[initialEntry]}
    future={{
      v7_startTransition: true,
      v7_relativeSplatPath: true,
    }}
  >
    <FleetEnrollmentPage />
  </MemoryRouter>
);
const renderPage = initialEntry => render(pageAt(initialEntry));

const interfaceCandidate = {
  candidate_id: 'real:node-101', node_uuid: 'node-101', hw_id: '101', runtime_mode: 'real',
  registration_state: 'pending_operator_review', detected_pos_id: '12', endpoint_observation_supported: true,
  endpoint_report: {
    node_uuid: 'node-101', hw_id: '101', runtime_mode: 'real',
    addresses: [
      { interface: 'eth0', network: 'lan', ip: '192.168.1.101' },
      { interface: 'wt0', network: 'vpn', ip: '100.97.0.101' },
    ],
  },
};

describe('FleetEnrollmentPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    sessionStorage.clear();
  });

  function mockFetch({ candidates, config, project, replay = false, runtimeMode, heartbeats }) {
    useFetch.mockImplementation((endpoint) => {
      if (String(endpoint).includes('/project-definition')) {
        return { data: project || {state:'no_project'}, loading:false, error:null };
      }
      if (String(endpoint).startsWith('fleetCandidates')) {
        return {
          data: { candidates, runtime_mode_filter: runtimeMode, decision_replay_supported: replay },
          loading: false,
          error: null,
        };
      }
      if (endpoint === 'fleetHeartbeats') return { data: { heartbeats }, loading: false, error: null };
      if (endpoint === 'fleetConfig') {
        return {
          data: config,
          loading: false,
          error: null,
        };
      }
      return { data: null, loading: false, error: null };
    });
  }

  test('menus bind duplicate hardware to the chosen candidate and dismiss a changed review', () => {
    const other = { ...interfaceCandidate, candidate_id: 'other', node_uuid: 'new-board', hostname: 'Second board' };
    mockFetch({ candidates: [interfaceCandidate, other], config: [] });
    const { rerender } = renderPage();
    fireEvent.contextMenu(screen.getByText('Second board'));
    expect(screen.getByRole('menuitem', { name: 'Enroll aircraft' })).toBeVisible();
    expect(screen.queryByRole('menuitem', { name: 'Smart Swarm flight controls' })).toBeNull();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Reject candidate' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('other');
    expect(rejectFleetCandidate).not.toHaveBeenCalled();
    mockFetch({ candidates: [interfaceCandidate], config: [] });
    rerender(pageAt());
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByText('Candidate changed')).toBeVisible();
    expect(rejectFleetCandidate).not.toHaveBeenCalled();
  });

  test('keyboard review opens the matching recovery and retains the existing confirmation', () => {
    mockFetch({ candidates: [interfaceCandidate], config: [{ hw_id: 101, callsign: 'Survey', pos_id: 12 }] });
    renderPage();
    fireEvent.keyDown(screen.getByRole('button', { name: 'Actions for Survey' }), { key: 'ContextMenu' });
    expect(screen.queryByRole('menuitem', { name: 'Replace existing slot' })).toBeNull();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Recover aircraft' }));
    expect(screen.getByRole('dialog')).toHaveTextContent('Drone 101');
    expect(recoverFleetCandidate).not.toHaveBeenCalled();
  });

  test('REAL setup supplies a copyable public bootstrap command and excludes loopback addresses', () => {
    mockFetch({ candidates: [], config: [], runtimeMode: 'real' });
    renderPage();
    fireEvent.click(screen.getByText('Set up a companion'));
    const address = screen.getByRole('textbox', { name: 'Ground station address' });
    fireEvent.change(address, { target: { value: 'http://127.0.0.2:5030' } });
    expect(screen.queryByRole('textbox', { name: 'Companion install command' })).toBeNull();
    fireEvent.change(address, { target: { value: 'http://gcs.example:5031' } });
    expect(screen.getByRole('textbox', { name: 'Companion install command' }).value)
      .toContain("--gcs-ip 'gcs.example' --gcs-api-url 'http://gcs.example:5031'");
    expect(screen.queryByRole('link', { name: 'Create simulator' })).toBeNull();
  });

  test.each([
    ['modern', true, 'Copied'],
    ['http', true, 'Copied'],
    ['http', false, 'Command selected. Copy it to the companion terminal.'],
    ['denied', false, 'Command selected. Copy it to the companion terminal.'],
  ])('copy uses %s clipboard and reports the actual result (%s)', async (mode, fallbackResult, message) => {
    const writeText = mode === 'modern' ? jest.fn().mockResolvedValue() : jest.fn().mockRejectedValue(new Error('Denied'));
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: mode === 'http' ? undefined : { writeText } });
    document.execCommand = jest.fn().mockReturnValue(fallbackResult);
    mockFetch({ candidates: [], config: [], runtimeMode: 'real' });
    renderPage();
    fireEvent.click(screen.getByText('Set up a companion'));
    fireEvent.change(screen.getByRole('textbox', { name: 'Ground station address' }), { target: { value: 'http://gcs.example:5030' } });
    const command = screen.getByRole('textbox', { name: 'Companion install command' });
    fireEvent.click(screen.getByRole('button', { name: 'Copy install command' }));
    await screen.findByText(message);
    expect(writeText.mock.calls).toEqual(mode === 'http' ? [] : [[command.value]]);
    expect(document.execCommand.mock.calls).toEqual(mode === 'modern' ? [] : [['copy']]);
    const selected = mode === 'modern' ? null : [command.selectionStart, command.selectionEnd];
    expect(selected).toEqual(mode === 'modern' ? null : [0, command.value.length]);
    delete navigator.clipboard;
    delete document.execCommand;
  });

  test('history reads only when opened and aborts when closed', async () => {
    mockFetch({ candidates: [], config: [] });
    listEnrollmentHistory.mockImplementation(() => new Promise(() => {}));
    renderPage();
    expect(listEnrollmentHistory).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole('button', { name: 'Enrollment history' })[0]);
    expect(await screen.findByRole('status')).toHaveTextContent('Loading history');
    const options = listEnrollmentHistory.mock.calls[0][0];
    expect(options.runtimeMode).toBe('current');
    expect(options.signal.aborted).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Close', exact: true }));
    expect(options.signal.aborted).toBe(true);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  test.each(['Scout 2', ''])('optional callsign is sent only when entered: %s', async callsign => {
    const candidate = { ...interfaceCandidate, endpoint_report: undefined, endpoint_observation_supported: false,
      primary_control_ip: '192.0.2.101' };
    mockFetch({ candidates: [candidate], config: [] });
    acceptFleetCandidate.mockResolvedValue({ data: { message: 'Enrolled' } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.change(dialog.getByLabelText('Callsign (optional)'), { target: { value: callsign } });
    fireEvent.click(dialog.getByRole('button', { name: 'Enroll aircraft' }));
    await waitFor(() => expect(acceptFleetCandidate).toHaveBeenCalled());
    const payload = acceptFleetCandidate.mock.calls[0][1];
    expect(Object.hasOwn(payload, 'callsign')).toBe(Boolean(callsign));
    expect(payload.callsign).toBe(callsign || undefined);
  });

  test('shows a pending PixEagle setup without blocking enrollment', () => {
    const candidate = { ...interfaceCandidate, endpoint_report: undefined, endpoint_observation_supported: false,
      primary_control_ip: '192.0.2.101', bootstrap_status: 'pending_pixeagle' };
    mockFetch({ candidates: [candidate], config: [] });
    renderPage();
    fireEvent.click(screen.getByText('Identification & network'));
    expect(screen.getByText('Awaiting PixEagle camera setup')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Enroll aircraft' })).toBeEnabled();
  });

  test.each([
    ['0', '0', '1', [], 1],
    ['0', '8', '1', [], 8],
    ['7', '8', '1', [], 7],
    ['0', '0', '1', [{ hw_id: '2', pos_id: '1' }], null],
  ])('accept slot seed ignores unassigned hints without taking occupied slots (%s/%s)', (reported, detected, hwId, config, expected) => {
    mockFetch({ candidates: [{ candidate_id: 'fresh-1', node_uuid: 'board-1', hw_id: hwId, hostname: 'drone1',
      registration_state: 'pending_operator_review', reported_pos_id: reported, detected_pos_id: detected,
      primary_control_ip: '192.0.2.1' }], config });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    expect(within(screen.getByRole('dialog')).getByLabelText('Position ID')).toHaveValue(expected);
  });

  test('rejects a manually entered zero and preserves a deliberate positive slot edit', async () => {
    mockFetch({ candidates: [{ candidate_id: 'fresh-1', hw_id: '1', registration_state: 'pending_operator_review',
      reported_pos_id: '0', detected_pos_id: '0', primary_control_ip: '192.0.2.1' }], config: [] });
    acceptFleetCandidate.mockResolvedValue({ data: { message: 'Enrolled' } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    const dialog = within(screen.getByRole('dialog'));
    const position = dialog.getByLabelText('Position ID');
    fireEvent.change(position, { target: { value: '0' } });
    const submit = dialog.getByRole('button', { name: 'Enroll aircraft' });
    expect(submit).toBeDisabled();fireEvent.click(submit);expect(acceptFleetCandidate).not.toHaveBeenCalled();
    fireEvent.change(position, { target: { value: '3' } });expect(submit).toBeEnabled();fireEvent.click(submit);
    await waitFor(() => expect(acceptFleetCandidate).toHaveBeenCalledWith('fresh-1', expect.objectContaining({ pos_id: 3 }), undefined));
  });

  test('SITL enrollment links to the simulator creator', () => {
    mockFetch({ candidates: [], config: [], runtimeMode: 'sitl' });
    renderPage();
    expect(screen.queryByText('Set up a companion')).toBeNull();
    expect(screen.getByRole('link', { name: 'Create simulator' })).toHaveAttribute('href', '/sitl-control');
  });

  async function checkInterruptedDecision(outcome) {
    const candidate = {...interfaceCandidate, endpoint_report: undefined, endpoint_observation_supported: false,
      primary_control_ip: '192.0.2.101'};
    mockFetch({ candidates: [candidate], config: [], replay: true });
    acceptFleetCandidate.mockRejectedValueOnce(new Error('Lost reply'));
    const { unmount } = renderPage();
    fireEvent.click(screen.getByRole('button', {name: 'Enroll aircraft'}));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', {name: 'Enroll aircraft'}));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(acceptFleetCandidate).toHaveBeenCalledTimes(1);
    const [candidateId, payload, review] = acceptFleetCandidate.mock.calls[0];
    expect(payload.request_id).toMatch(/^[0-9a-f-]{36}$/);
    unmount();
    renderPage();
    const check = await screen.findByRole('button', {name:'Check save'});
    expect(acceptFleetCandidate).toHaveBeenCalledTimes(1);
    if (outcome === 'saved') {
      getEnrollmentDecision.mockResolvedValueOnce({data: {request_id:payload.request_id, candidate_id:candidateId, action:'accept', warnings:['Slot 12 has no trajectory.']}});
    } else {
      getEnrollmentDecision.mockRejectedValueOnce({response:{status:404, data:{
        detail: outcome === 'missing' ? {code:'enrollment_decision_not_found'} : 'Candidate unavailable',
      }}});
    }
    fireEvent.click(check);
    expect(getEnrollmentDecision).toHaveBeenCalledWith(candidateId, payload.request_id);
    return { candidateId, payload, review };
  }

  test('a missing receipt permits an explicit retry of the original decision after reload', async () => {
    const { candidateId, payload, review } = await checkInterruptedDecision('missing');
    const retry = await screen.findByRole('button', {name:'Retry save'});
    expect(acceptFleetCandidate).toHaveBeenCalledTimes(1);
    acceptFleetCandidate.mockResolvedValueOnce({data:{warnings:[],message:'Saved'}});
    fireEvent.click(retry);
    await waitFor(() => expect(retry).not.toBeInTheDocument());
    expect(acceptFleetCandidate).toHaveBeenNthCalledWith(2, candidateId, payload, review);
  });

  test.each(['saved', 'unknown'])('interrupted decision survives reload without replay (%s)', async outcome => {
    await checkInterruptedDecision(outcome);
    await screen.findByText(outcome === 'saved' ? /Enrollment recorded/ : 'Candidate unavailable');
    expect(screen.queryAllByText('1 item to review')).toHaveLength(outcome === 'saved' ? 1 : 0);
    expect(screen.queryByRole('button', {name:'Retry save'})).not.toBeInTheDocument();
    expect(acceptFleetCandidate).toHaveBeenCalledTimes(1);
  });

  test('filter choices stay visible in the collapsed summary and distinguish a filtered miss', () => {
    mockFetch({candidates: [interfaceCandidate], config: []});
    renderPage();
    const filters = screen.getByText('Filters');
    fireEvent.click(filters);
    fireEvent.change(screen.getByLabelText('Filter'), {target:{value:'accepted'}});
    expect(screen.getByText('No matching aircraft')).toBeVisible();
    fireEvent.click(filters);
    expect(filters).toHaveTextContent('Filters · Accepted');
    expect(screen.getByLabelText('Filter')).not.toBeVisible();
  });

  test('shows recovery guidance when candidate hw_id already exists in fleet config', () => {
    mockFetch({
      candidates: [
        {
          candidate_id: 'node-12b',
          hw_id: '12',
          hostname: 'drone12b',
          reported_pos_id: '12',
          detected_pos_id: null,
          primary_control_ip: '10.0.0.212',
          ip_addresses: ['10.0.0.212'],
          heartbeat_status: 'online',
          heartbeat_age_sec: 4,
          registration_state: 'conflict',
          conflict_reasons: ['hw_id_already_in_fleet'],
        },
      ],
      config: [
        { hw_id: 12, pos_id: 12, ip: '10.0.0.12', mavlink_port: 14550, serial_port: '', baudrate: 0 },
      ],
    });

    renderPage();

    expect(screen.getByRole('button', { name: /recover aircraft/i })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /^enroll aircraft$/i })).toBeNull();
  });

  test('shows replacement banner when opened from mission config with a target slot', () => {
    mockFetch({
      candidates: [
        {
          candidate_id: 'hw-101',
          hw_id: '101',
          hostname: 'spare-101',
          reported_pos_id: null,
          detected_pos_id: '12',
          primary_control_ip: '10.0.0.101',
          ip_addresses: ['10.0.0.101'],
          heartbeat_status: 'online',
          heartbeat_age_sec: 6,
          registration_state: 'pending_operator_review',
          conflict_reasons: [],
        },
      ],
      config: [
        { hw_id: 12, pos_id: 12, ip: '10.0.0.12', mavlink_port: 14550, serial_port: '', baudrate: 0 },
      ],
    });

    renderPage('/fleet-enrollment?replace=12');

    expect(screen.getByText(/Replace Drone 12/i)).toBeInTheDocument();
  });

  test.each([
    ['Saved aircraft address', '192.0.2.12'],
    ['Reported address', '192.0.2.112'],
    ['Custom address', '192.0.2.56'],
  ])('recovery requires a reviewed address and sends the selected %s', async (source, expectedIp) => {
    const config = [{ hw_id: 12, pos_id: 12, ip: '192.0.2.12' }, { hw_id: 13, pos_id: 13, ip: '192.0.2.13' }];
    mockFetch({ candidates: [{ candidate_id: 'return-12', hw_id: '12', registration_state: 'conflict',
      primary_control_ip: '192.0.2.112' }], config });
    recoverFleetCandidate.mockResolvedValue({ data: { message: 'Recovery saved' } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: /recover aircraft/i }));
    const submit = within(screen.getByRole('dialog')).getByRole('button', { name: 'Recover aircraft' });
    expect(submit).toBeDisabled();
    fireEvent.click(screen.getByRole('radio', { name: 'Custom address' }));
    const custom = screen.getByRole('textbox', { name: 'Custom control address' });
    fireEvent.change(custom, { target: { value: '192.0.2.13' } });
    expect(screen.getByText(/belongs to H13/)).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.click(submit);
    expect(recoverFleetCandidate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('radio', { name: source }));
    if (source === 'Custom address') fireEvent.change(custom, { target: { value: expectedIp } });
    expect(submit).toBeEnabled();
    fireEvent.click(submit);
    await waitFor(() => expect(recoverFleetCandidate).toHaveBeenCalledWith(
      'return-12', expect.objectContaining({ ip: expectedIp }), undefined,
    ));
  });

  test('changing the replacement target requires choosing its address again', async () => {
    mockFetch({ candidates: [{ candidate_id: 'spare', hw_id: '101', registration_state: 'pending_operator_review',
      primary_control_ip: '192.0.2.101' }], config: [
      { hw_id: 12, pos_id: 12, ip: '192.0.2.12' }, { hw_id: 13, pos_id: 13, ip: '192.0.2.13' },
    ] });
    replaceFleetCandidate.mockResolvedValue({ data: { message: 'Replacement saved' } });
    renderPage('/fleet-enrollment?replace=12');
    fireEvent.click(screen.getByRole('button', { name: /replace existing slot/i }));
    const submit = screen.getByRole('button', { name: 'Replace slot' });
    expect(submit).toBeDisabled();
    fireEvent.click(screen.getByRole('radio', { name: 'Saved aircraft address' }));
    expect(submit).toBeEnabled();
    fireEvent.change(screen.getByRole('combobox', { name: 'Target fleet member' }), { target: { value: '13' } });
    expect(submit).toBeDisabled();
    expect(screen.getByRole('radio', { name: 'Saved aircraft address' })).not.toBeChecked();
    fireEvent.click(screen.getByRole('radio', { name: 'Saved aircraft address' }));
    fireEvent.click(submit);
    await waitFor(() => expect(replaceFleetCandidate).toHaveBeenCalledWith(
      'spare', expect.objectContaining({ target_hw_id: 13, ip: '192.0.2.13' }), undefined,
    ));
  });

  test.each([
    ['LAN · eth0 192.168.1.101', 'eth0', '192.168.1.101'],
    ['VPN · wt0 100.97.0.101', 'wt0', '100.97.0.101'],
  ])('explicitly reviews %s and sends that one address with its node identity', async (label, interfaceName, ip) => {
    mockFetch({ candidates: [interfaceCandidate], config: [] });
    acceptFleetCandidate.mockResolvedValue({ data: { message: 'Enrollment saved' } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    const panel = screen.getByRole('dialog');
    const overlay = screen.getByRole('presentation');
    expect(overlay).toHaveClass('operator-console');
    expect(overlay).toContainElement(panel);
    const dialog = within(panel);
    const submit = dialog.getByRole('button', { name: 'Enroll aircraft' });
    expect(submit).toBeDisabled();
    expect(dialog.getByRole('group', { name: 'Aircraft address' })).not.toHaveTextContent(interfaceName);
    expect(dialog.queryByRole('radio', { name: 'Saved aircraft address' })).not.toBeInTheDocument();
    expect(dialog.queryByRole('radio', { name: 'Reported address' })).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('radio', { name: label }));
    expect(submit).toBeEnabled();
    fireEvent.click(submit);
    await waitFor(() => expect(acceptFleetCandidate).toHaveBeenCalledWith('real:node-101', expect.objectContaining({
      ip, endpoint_review: { node_uuid: 'node-101', hw_id: '101', runtime_mode: 'real', interface: interfaceName },
    }), undefined));
  });

  test('names the interfaces when two local networks need distinguishing', () => {
    const report = interfaceCandidate.endpoint_report;
    const addresses = [...report.addresses, { interface: 'wlan0', network: 'lan', ip: '192.0.2.30' }];
    mockFetch({ candidates: [{ ...interfaceCandidate, endpoint_report: { ...report, addresses } }], config: [] });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('LAN · eth0')).toBeVisible();
    expect(dialog.getByText('LAN · wlan0')).toBeVisible();
    expect(dialog.getByText('VPN')).toBeVisible();
  });

  test.each([undefined, '192.168.1.101'])('one current address has a compact review with saved address %s', async saved => {
    const candidate = { ...interfaceCandidate, endpoint_report: { ...interfaceCandidate.endpoint_report,
      addresses: interfaceCandidate.endpoint_report.addresses.slice(0, 1) } };
    mockFetch({
      candidates: [candidate], config: [],
      project: saved && { candidate_id: candidate.candidate_id, state: 'defined',
        definition: { hw_id: 101, pos_id: 12, ip: saved } },
    });
    acceptFleetCandidate.mockResolvedValue({ data: { message: 'Enrollment saved' } });
    renderPage();
    const action = saved ? 'Link aircraft' : 'Enroll aircraft';
    fireEvent.click(screen.getByRole('button', { name: action }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('Control address · Change')).toBeVisible();
    expect(dialog.getByText('192.168.1.101', { selector: 'summary code' })).toBeVisible();
    expect(dialog.getByRole('radio', { name: 'LAN · eth0 192.168.1.101', hidden: true })).not.toBeVisible();
    expect(acceptFleetCandidate).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole('button', { name: action }));
    await waitFor(() => expect(acceptFleetCandidate).toHaveBeenCalledWith(candidate.candidate_id,
      expect.objectContaining({ ip: '192.168.1.101', endpoint_review: expect.objectContaining({ interface: 'eth0' }) }),
      undefined));
  });

  test('a changed address for an enrolled aircraft opens in the review queue and saves only its chosen address', async () => {
    const candidate = { ...interfaceCandidate, registration_state: 'accepted' };
    mockFetch({ candidates: [candidate], config: [{ hw_id: 101, pos_id: 12, ip: '192.0.2.18',
      serial_port: '/dev/ttyUSB0', mavlink_port: 14550, baudrate: 57600 }],
      project: { candidate_id: candidate.candidate_id, state: 'defined', review: 'project-revision' } });
    recoverFleetCandidate.mockResolvedValue({ data: { candidate } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Review address' }));
    const dialog = within(screen.getByRole('dialog'));
    const submit = dialog.getByRole('button', { name: 'Save address' });
    expect(submit).toBeDisabled();
    expect(dialog.queryByText('Connection & notes')).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('radio', { name: 'Saved aircraft address' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Keep address' }));
    expect(recoverFleetCandidate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Review address' }));
    const currentDialog = within(screen.getByRole('dialog'));
    fireEvent.click(currentDialog.getByRole('radio', { name: 'LAN · eth0 192.168.1.101' }));
    expect(recoverFleetCandidate).not.toHaveBeenCalled();
    fireEvent.click(currentDialog.getByRole('button', { name: 'Save address' }));
    await waitFor(() => expect(recoverFleetCandidate).toHaveBeenCalledWith(candidate.candidate_id, {
      ip: '192.168.1.101', endpoint_review: { hw_id: '101', node_uuid: 'node-101', runtime_mode: 'real', interface: 'eth0' },
    }, undefined));
    expect(acceptFleetCandidate).not.toHaveBeenCalled();
    expect(await screen.findByText('Address saved')).toBeVisible();
  });

  test('a custom address on an enrolled aircraft must be free on this station', async () => {
    const candidate = { ...interfaceCandidate, registration_state: 'accepted' };
    mockFetch({ candidates: [candidate], config: [
      { hw_id: 101, pos_id: 12, ip: '192.0.2.18' }, { hw_id: 102, pos_id: 13, ip: '192.0.2.19' },
    ] });
    recoverFleetCandidate.mockResolvedValue({ data: { candidate } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Review address' }));
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('radio', { name: 'Custom address' }));
    const input = dialog.getByRole('textbox', { name: 'Custom control address' });
    fireEvent.change(input, { target: { value: '192.0.2.19' } });
    expect(dialog.getByRole('button', { name: 'Save address' })).toBeDisabled();
    fireEvent.change(input, { target: { value: 'station-link.example.test' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Save address' }));
    await waitFor(() => expect(recoverFleetCandidate).toHaveBeenCalledWith(
      candidate.candidate_id, { ip: 'station-link.example.test' }, undefined));
  });

  test('managed enrolled aircraft can review backup addresses without a changed-address report', async () => {
    const candidate = { ...interfaceCandidate, registration_state: 'accepted', endpoint_report: null };
    mockFetch({ candidates: [candidate], config: [{ hw_id: 101, pos_id: 12, ip: '192.168.1.101' }], replay: true });
    readAircraftConnections.mockResolvedValueOnce({ data: {
      candidate_id: candidate.candidate_id, node_uuid: candidate.node_uuid, hw_id: candidate.hw_id,
      runtime_mode: 'real', incarnation: 'binding', revision: 'revision', primary_ip: '192.168.1.101',
      backup_ip: null, enabled: false, suggestions: [],
    } });
    renderPage('/fleet-enrollment?aircraft=101');
    expect(screen.queryByRole('button', { name: 'Review address' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Manage addresses' }));
    expect(await screen.findByText('Preferred address')).toBeVisible();
    expect(screen.queryByText('Backup off')).not.toBeInTheDocument();
    expect(readAircraftConnections).toHaveBeenCalledWith(candidate.candidate_id, expect.any(AbortSignal));
    expect(recoverFleetCandidate).not.toHaveBeenCalled();
  });

  test('configuration recovery uses the accepted identity, including when different hardware was last reported', async () => {
    const candidate = { ...interfaceCandidate, registration_state: 'accepted', endpoint_report: null };
    mockFetch({ candidates: [candidate], config: [{ hw_id: 101, pos_id: 12, ip: '192.168.1.101' }], replay: true,
      heartbeats: [{ hw_id: candidate.hw_id, runtime_mode: 'real', presence: { heartbeat_recent: true },
        native_lifecycle: { node_uuid: 'previous-board', hw_id: candidate.hw_id, runtime_mode: 'real', state: 'active',
          desired: { revision: 5, digest: '5'.repeat(64) }, running: { revision: 5, digest: '5'.repeat(64), boot_id: 'boot' } },
      }] });
    readAircraftConfigurationRecovery.mockResolvedValueOnce({ data: {
      candidate_id: candidate.candidate_id, node_uuid: candidate.node_uuid, hw_id: candidate.hw_id, runtime_mode: 'real',
      review: 'a'.repeat(64), project_id: 'fixture-project', workspace_generation: 1,
    } });
    renderPage('/fleet-enrollment?aircraft=101');
    fireEvent.click(screen.getByText('Configuration'));
    expect(screen.queryByText('Revision 5')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Recover configuration' }));
    expect(await screen.findByText('fixture-project')).toBeVisible();
    expect(readAircraftConfigurationRecovery).toHaveBeenCalledWith(candidate.candidate_id, expect.any(AbortSignal));
  });

  test('an accepted aircraft without a fresh changed address stays out of the review queue', () => {
    mockFetch({ candidates: [{ ...interfaceCandidate, registration_state: 'accepted', endpoint_report: null }],
      config: [{ hw_id: 101, pos_id: 12, ip: '192.168.1.101' }] });
    renderPage();
    expect(screen.getByText('No aircraft awaiting review')).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Review address' })).not.toBeInTheDocument();
  });

  test('a unique saved match is prefilled while Change allows selecting another interface', async () => {
    mockFetch({ candidates: [{ ...interfaceCandidate, registration_state: 'conflict' }],
      config: [{ hw_id: 101, pos_id: 12, ip: '192.168.1.101' }] });
    recoverFleetCandidate.mockResolvedValue({ data: { message: 'Recovery saved' } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: /recover aircraft/i }));
    const dialog = within(screen.getByRole('dialog'));
    const change = dialog.getByText('Control address · Change');
    expect(dialog.getByText('192.168.1.101', { selector: 'summary code' })).toBeVisible();
    fireEvent.click(change);
    expect(dialog.getByRole('radio', { name: 'LAN · eth0 192.168.1.101' })).toBeChecked();
    fireEvent.click(dialog.getByRole('radio', { name: 'VPN · wt0 100.97.0.101' }));
    fireEvent.click(dialog.getByRole('button', { name: 'Recover aircraft' }));
    await waitFor(() => expect(recoverFleetCandidate).toHaveBeenCalledWith(interfaceCandidate.candidate_id,
      expect.objectContaining({ ip: '100.97.0.101', endpoint_review: expect.objectContaining({ interface: 'wt0' }) }),
      undefined));
  });

  test('a current address conflict allows the operator to choose a different interface', () => {
    mockFetch({ candidates: [{ ...interfaceCandidate, endpoint_conflicts: { '100.97.0.101': 'H102 (node-102)' } }], config: [] });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    const dialog = within(screen.getByRole('dialog'));
    const submit = dialog.getByRole('button', { name: 'Enroll aircraft' });
    fireEvent.click(dialog.getByRole('radio', { name: 'VPN · wt0 100.97.0.101' }));
    expect(dialog.getByText(/belongs to H102/)).toBeVisible();
    expect(submit).toBeDisabled();
    fireEvent.click(dialog.getByRole('radio', { name: 'LAN · eth0 192.168.1.101' }));
    expect(submit).toBeEnabled();
  });

  test('an expired or removed interface address must be reviewed again even if it reappears', () => {
    mockFetch({ candidates: [interfaceCandidate], config: [] });
    const { rerender } = renderPage();
    fireEvent.click(screen.getByRole('button', { name: 'Enroll aircraft' }));
    const dialog = within(screen.getByRole('dialog'));
    const submit = dialog.getByRole('button', { name: 'Enroll aircraft' });
    const label = 'VPN · wt0 100.97.0.101';
    expect(dialog.queryByText(/no longer current/)).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole('radio', { name: label }));
    expect(submit).toBeEnabled();

    mockFetch({ candidates: [{ ...interfaceCandidate, primary_control_ip: '100.97.0.101', endpoint_report: null }], config: [] });
    rerender(pageAt());
    expect(dialog.queryByRole('radio', { name: 'Reported address' })).not.toBeInTheDocument();
    expect(dialog.getByRole('status')).toHaveTextContent(/no longer current/);
    expect(submit).toBeDisabled();

    mockFetch({ candidates: [interfaceCandidate], config: [] });
    rerender(pageAt());
    expect(dialog.getByRole('radio', { name: label })).not.toBeChecked();
    expect(submit).toBeDisabled();
    fireEvent.click(dialog.getByRole('radio', { name: label }));
    expect(submit).toBeEnabled();
  });

  test('opens only the requested aircraft and enrolls with its saved slot and connection settings', async () => {
    mockFetch({ config: [], candidates: [
      { candidate_id:'other', hw_id:'8', registration_state:'conflict' },
      { candidate_id:'planned', hw_id:'2', registration_state:'pending_operator_review', primary_control_ip:'192.0.2.2' }
    ], project: { state:'defined', candidate_id:'planned', review:'reviewed-2',
      definition:{hw_id:2,pos_id:7,callsign:'Survey',ip:'192.0.2.2',mavlink_port:14650,serial_port:'COM7',baudrate:115200} } });
    acceptFleetCandidate.mockResolvedValue({data:{message:'Linked'}});
    renderPage('/fleet-enrollment?aircraft=2');
    fireEvent.click(screen.getByRole('button', {name:'Link aircraft'}));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByLabelText('Callsign (optional)')).toHaveValue('Survey');
    expect(dialog.getByLabelText('Position ID')).toHaveValue(7);
    expect(dialog.getByLabelText('Position ID')).toBeDisabled();
    fireEvent.click(dialog.getByRole('button', {name:'Link aircraft'}));
    await waitFor(() => expect(acceptFleetCandidate).toHaveBeenCalledWith('planned',
      expect.objectContaining({pos_id:7,serial_port:'COM7',baudrate:115200}), 'reviewed-2'));
    expect(acceptFleetCandidate.mock.calls[0][1]).not.toHaveProperty('mavlink_port');
  });

  test('waits for the bookmarked hardware when only an unrelated candidate is present', () => {
    mockFetch({config:[],candidates:[{candidate_id:'other',hw_id:'9',registration_state:'pending_operator_review'}]});
    renderPage('/fleet-enrollment?aircraft=2');
    expect(screen.getByText(/waiting for drone 2/i)).toBeVisible();
    expect(screen.queryByRole('button',{name:'Enroll aircraft'})).toBeNull();
  });

  test('submits accept-as-new through the canonical service', async () => {
    mockFetch({
      candidates: [
        {
          candidate_id: 'hw-101',
          hw_id: '101',
          hostname: 'spare-101',
          reported_pos_id: null,
          detected_pos_id: '15',
          primary_control_ip: '10.0.0.101',
          ip_addresses: ['10.0.0.101'],
          heartbeat_status: 'online',
          heartbeat_age_sec: 6,
          registration_state: 'pending_operator_review',
          conflict_reasons: [],
        },
      ],
      config: [
        { hw_id: 12, pos_id: 12, ip: '10.0.0.12', mavlink_port: 14550, serial_port: '', baudrate: 0 },
      ],
    });

    acceptFleetCandidate.mockResolvedValue({
      data: {
        message: 'Candidate accepted',
        warnings: [],
        post_sync: {
          required: true,
          mode: 'verify_aircraft',
          summary: 'Enrollment updated GCS state.',
          action_hint: 'Check the reported setup in Fleet Ops.',
        },
      },
    });

    renderPage();

    fireEvent.click(screen.getByRole('button', { name: /^enroll aircraft$/i }));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Enroll aircraft' }));

    await waitFor(() => {
      expect(acceptFleetCandidate).toHaveBeenCalledWith(
        'hw-101',
        expect.objectContaining({
          pos_id: 15,
          ip: '10.0.0.101',
        }),
        undefined,
      );
    });

    expect(acceptFleetCandidate.mock.calls[0][1]).not.toHaveProperty('mavlink_port');
    expect(await screen.findByText(/candidate accepted/i)).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /fleet ops/i })).toBeInTheDocument();
  });
});
