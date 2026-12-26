import React, { act } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import EnrollmentHistory from './EnrollmentHistory';
import { listEnrollmentHistory } from '../../services/fleetEnrollmentApiService';

jest.mock('../../services/fleetEnrollmentApiService', () => ({ listEnrollmentHistory: jest.fn() }));

beforeEach(() => jest.clearAllMocks());

test('history shows recorded actor/time and missing metadata honestly', async () => {
  listEnrollmentHistory.mockResolvedValue({ data: { events: [
    { action: 'accepted', hw_id: '2', candidate_id: 'node-2', timestamp: '2026-12-26T09:00:00Z', actor: 'Operator' },
    { action: 'first_seen', hw_id: '3', candidate_id: 'node-3' },
  ], limited: true } });
  render(<EnrollmentHistory onClose={jest.fn()} />);
  expect(await screen.findByText('Enrolled · Drone 2')).toBeInTheDocument();
  expect(screen.getByText(/Operator/)).toBeInTheDocument();
  expect(screen.getByText('Detected · Drone 3')).toBeInTheDocument();
  expect(screen.getAllByText(/Not recorded/).length).toBeGreaterThan(0);
  expect(screen.getByText('Showing recent events.')).toBeInTheDocument();
  expect(listEnrollmentHistory).toHaveBeenCalledTimes(1);
});

test('history provides retry after failure and an empty result', async () => {
  listEnrollmentHistory.mockRejectedValueOnce(new Error('Offline')).mockResolvedValueOnce({ data: { events: [] } });
  render(<EnrollmentHistory onClose={jest.fn()} />);
  expect(await screen.findByRole('alert')).toHaveTextContent('Enrollment history unavailable.');
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  expect(await screen.findByText('No enrollment history')).toBeInTheDocument();
  expect(listEnrollmentHistory).toHaveBeenCalledTimes(2);
});

test('late response from a closed history cannot populate a reopened dialog', async () => {
  let finish;
  listEnrollmentHistory.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
    .mockResolvedValueOnce({ data: { events: [] } });
  const first = render(<EnrollmentHistory onClose={jest.fn()} />);
  const { signal } = listEnrollmentHistory.mock.calls[0][0];
  first.unmount();
  expect(signal.aborted).toBe(true);
  render(<EnrollmentHistory onClose={jest.fn()} />);
  await screen.findByText('No enrollment history');
  await act(async () => finish({ data: { events: [{ action: 'accepted', hw_id: '99' }] } }));
  expect(screen.queryByText('Enrolled · Drone 99')).toBeNull();
});
