import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import RuntimeLogsWorkspace from './RuntimeLogsWorkspace';
import useLogStream from '../../hooks/useLogStream';
import useLogSessions from '../../features/log-workspace/useLogSessions';
jest.mock('../../hooks/useLogStream');
jest.mock('../../features/log-workspace/useLogSessions');
jest.mock('./LogTable', () => ({ entries, autoScroll }) => <div data-testid="rows" data-following={autoScroll}>{entries.map(entry => <p key={entry._id}>{entry.msg}</p>)}</div>);
beforeEach(() => {
  useLogStream.mockReturnValue({ entries: [{ _id: 'one', msg: 'Old warning', ts: '2026-11-12T09:00:00Z' }], connected: true, status: 'connected', pending: 0, discarded: 0, clear: jest.fn() });
  useLogSessions.mockReturnValue({ sessions: [], sessionId: '', listBusy: false, page: { lines: [], status: 'idle' }, pageNumber: 1, refresh: jest.fn(), next: jest.fn(), previous: jest.fn() });
});
test('search, all severities and time filters are accessible without an Ops/Dev mode', () => {
  render(<RuntimeLogsWorkspace tab="live" sourceLabel="GCS" context="test" registry={{}} now={Date.parse('2026-11-12T10:00:00Z')} />);
  expect(screen.queryByText('Developer')).not.toBeInTheDocument();
  expect(screen.getByRole('searchbox', { name: 'Search logs' })).toBeInTheDocument();
  fireEvent.change(screen.getByRole('combobox', { name: 'Minimum severity' }), { target: { value: 'DEBUG' } });
  expect(useLogStream).toHaveBeenLastCalledWith(expect.objectContaining({ level: 'DEBUG' }));
  fireEvent.change(screen.getByLabelText('Live time window'), { target: { value: '5m' } });
  expect(screen.queryByText('Old warning')).not.toBeInTheDocument();
});
test('session UTC range errors stay visible and block export instead of empty successful history', () => {
  render(<RuntimeLogsWorkspace tab="sessions" sourceLabel="GCS" context="test" registry={{}} now={Date.now()} />);
  fireEvent.change(screen.getByLabelText('After UTC'), { target: { value: 'not UTC' } });
  expect(screen.getByText('Invalid UTC range')).toBeInTheDocument();
  expect(useLogSessions).toHaveBeenLastCalledWith(expect.objectContaining({ queryError: expect.stringContaining('UTC') }));
});

test('logs stay in place by default and follow only when requested', () => {
  render(<RuntimeLogsWorkspace tab="live" sourceLabel="GCS" context="test" registry={{}} now={Date.now()} />);
  expect(screen.getByTestId('rows')).toHaveAttribute('data-following', 'false');
  fireEvent.click(screen.getByRole('button', { name: 'Follow latest' }));
  expect(screen.getByTestId('rows')).toHaveAttribute('data-following', 'true');
  fireEvent.click(screen.getByRole('button', { name: 'Freeze view' }));
  expect(screen.getByTestId('rows')).toHaveAttribute('data-following', 'false');
  fireEvent.click(screen.getByRole('button', { name: 'Resume updates' }));
  expect(screen.getByTestId('rows')).toHaveAttribute('data-following', 'false');
});

test('a command receipt starts a bounded session search at Info level', () => {
  render(<RuntimeLogsWorkspace tab="sessions" sourceLabel="GCS" context="test" registry={{}} now={Date.now()} commandId="receipt-123" />);
  expect(screen.queryByRole('searchbox')).not.toBeInTheDocument();
  expect(useLogSessions).toHaveBeenLastCalledWith(expect.objectContaining({
    query: expect.objectContaining({ search: 'receipt-123', level: 'INFO' }),
  }));
});
