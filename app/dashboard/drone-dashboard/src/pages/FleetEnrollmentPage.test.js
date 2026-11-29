import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import FleetEnrollmentPage from './FleetEnrollmentPage';
import useFetch from '../hooks/useFetch';
import {
  acceptFleetCandidate,
  ignoreFleetCandidate,
  recoverFleetCandidate,
  rejectFleetCandidate,
  replaceFleetCandidate,
} from '../services/fleetEnrollmentApiService';

jest.mock('../hooks/useFetch');
jest.mock('../services/fleetEnrollmentApiService', () => ({
  acceptFleetCandidate: jest.fn(),
  ignoreFleetCandidate: jest.fn(),
  recoverFleetCandidate: jest.fn(),
  rejectFleetCandidate: jest.fn(),
  replaceFleetCandidate: jest.fn(),
}));

jest.setTimeout(15000);

const renderPage = (initialEntry = '/fleet-enrollment') => render(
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

describe('FleetEnrollmentPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  function mockFetch({ candidates, config }) {
    useFetch.mockImplementation((endpoint) => {
      if (String(endpoint).startsWith('fleetCandidates')) {
        return {
          data: { candidates },
          loading: false,
          error: null,
        };
      }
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

    expect(screen.getByText(/same hardware id already exists in fleet config/i)).toBeInTheDocument();
    expect(screen.getAllByText(/different spare airframe is taking over the slot/i).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: /recover existing node/i })).toBeEnabled();
    expect(screen.getByRole('button', { name: /add as new fleet member/i })).toBeDisabled();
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

    expect(screen.getByText(/replacement workflow armed for Drone 12/i)).toBeInTheDocument();
  });

  test.each([
    ['GCS address', '192.0.2.12'],
    ['Reported address', '192.0.2.112'],
    ['Custom address', '192.0.2.56'],
  ])('recovery requires a reviewed address and sends the selected %s', async (source, expectedIp) => {
    const config = [{ hw_id: 12, pos_id: 12, ip: '192.0.2.12' }, { hw_id: 13, pos_id: 13, ip: '192.0.2.13' }];
    mockFetch({ candidates: [{ candidate_id: 'return-12', hw_id: '12', registration_state: 'conflict',
      primary_control_ip: '192.0.2.112' }], config });
    recoverFleetCandidate.mockResolvedValue({ data: { message: 'Recovery saved' } });
    renderPage();
    fireEvent.click(screen.getByRole('button', { name: /recover existing node/i }));
    const submit = screen.getByRole('button', { name: 'Recover node' });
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
      'return-12', expect.objectContaining({ ip: expectedIp }), { commit: true },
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
    fireEvent.click(screen.getByRole('radio', { name: 'GCS address' }));
    expect(submit).toBeEnabled();
    fireEvent.change(screen.getByRole('combobox', { name: 'Target fleet member' }), { target: { value: '13' } });
    expect(submit).toBeDisabled();
    expect(screen.getByRole('radio', { name: 'GCS address' })).not.toBeChecked();
    fireEvent.click(screen.getByRole('radio', { name: 'GCS address' }));
    fireEvent.click(submit);
    await waitFor(() => expect(replaceFleetCandidate).toHaveBeenCalledWith(
      'spare', expect.objectContaining({ target_hw_id: 13, ip: '192.0.2.13' }), { commit: true },
    ));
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
          mode: 'git_sync_required',
          summary: 'Enrollment updated GCS state.',
          action_hint: 'Run Git Sync for the affected node before flight use.',
        },
      },
    });

    renderPage();

    fireEvent.click(screen.getByRole('button', { name: /add as new fleet member/i }));
    fireEvent.click(screen.getByRole('button', { name: /accept as new member/i }));

    await waitFor(() => {
      expect(acceptFleetCandidate).toHaveBeenCalledWith(
        'hw-101',
        expect.objectContaining({
          pos_id: 15,
          ip: '10.0.0.101',
          mavlink_port: 14550,
        }),
        { commit: true },
      );
    });

    expect(await screen.findByText(/candidate accepted/i)).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /fleet ops/i })).toBeInTheDocument();
  });
});
