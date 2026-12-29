import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import DataSettingsPanel from './DataSettingsStatus';
import { resyncFleetConfigurationResponse } from '../services/gcsApiService';

jest.mock('../services/gcsApiService', () => ({ resyncFleetConfigurationResponse: jest.fn() }));
const status = { state: 'pending', label: 'Pending', tone: 'warning', detail: 'Waiting for running readback.', can_resync: true };
const props = { hwId: '7', status, onRefresh: jest.fn() };
const panel = options => <MemoryRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
  <DataSettingsPanel {...props} {...options} /></MemoryRouter>;
const open = () => fireEvent.click(screen.getByText('Data & settings'));

beforeEach(() => jest.clearAllMocks());

test('resync coalesces repeated clicks, freezes the explicit aircraft and keeps pending until readback', async () => {
  let resolve;
  resyncFleetConfigurationResponse.mockReturnValue(new Promise(done => { resolve = done; }));
  const view = render(panel()); open();
  const button = screen.getByRole('button', { name: 'Resync data' });
  fireEvent.click(button); fireEvent.click(button);
  expect(resyncFleetConfigurationResponse).toHaveBeenCalledTimes(1);
  expect(resyncFleetConfigurationResponse).toHaveBeenCalledWith({ hw_ids: ['7'] }, expect.objectContaining({ signal: expect.anything() }));
  await act(async () => resolve({ data: { results: [{ hw_id: '7', state: 'pending', detail: 'Waiting for aircraft.' }] } }));
  expect(screen.getByRole('status')).toHaveTextContent('Waiting for aircraft.');
  expect(screen.getByLabelText('Data and settings: Pending')).toBeInTheDocument();
  view.rerender(panel({ status: { ...status, state: 'current', label: 'Synced', tone: 'good' } }));
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
});

test('uncertain or invalid replies never claim successful transfer', async () => {
  resyncFleetConfigurationResponse.mockRejectedValue({ response: { data: { detail: [{ msg: 'bad' }] } } });
  render(panel()); open(); fireEvent.click(screen.getByRole('button', { name: 'Resync data' }));
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Resync unconfirmed'));
  expect(props.onRefresh).not.toHaveBeenCalled();
});

test('changing inspected identity aborts the old request and fences its result', async () => {
  let resolve;
  resyncFleetConfigurationResponse.mockReturnValue(new Promise(done => { resolve = done; }));
  const view = render(panel()); open(); fireEvent.click(screen.getByRole('button', { name: 'Resync data' }));
  const signal = resyncFleetConfigurationResponse.mock.calls[0][1].signal;
  view.rerender(panel({ hwId: '8' }));
  expect(signal.aborted).toBe(true);
  await act(async () => resolve({ data: { results: [{ hw_id: '7', state: 'pending', detail: 'Old request' }] } }));
  expect(screen.queryByText('Old request')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Resync data' })).toBeEnabled();
});

test('read-only and ineligible receivers have no resync control', () => {
  const view = render(panel({ canResync: false })); open();
  expect(screen.queryByRole('button', { name: 'Resync data' })).not.toBeInTheDocument();
  view.rerender(panel({ status: { ...status, can_resync: false } }));
  expect(screen.queryByRole('button', { name: 'Resync data' })).not.toBeInTheDocument();
});
