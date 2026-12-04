import React from 'react';
import { act, render, screen, within } from '@testing-library/react';
import SwarmClusterDiagram from './SwarmClusterDiagram';

test('one aircraft dropout retains its row through grace while another native change is immediate', () => {
  jest.useFakeTimers();
  try {
    const members = [{ hw_id: '1', follow: '0', available: true }, { hw_id: '3', follow: '1', available: true }];
    const statuses = { '1': { label: 'Airborne · Leading' }, '3': { label: 'Airborne · Following' } };
    const props = { members, statuses, selectedId: '3', onSelect: jest.fn() };
    const view = render(<SwarmClusterDiagram {...props} />);
    const h3 = screen.getByRole('button', { name: 'Drone 3' }); h3.focus();
    const changed = { ...props, members: [members[0], { ...members[1], available: false }],
      statuses: { '1': { label: 'Landing · Pilot override' }, '3': { label: 'Telemetry unavailable' } } };
    view.rerender(<SwarmClusterDiagram {...changed} />);
    act(() => jest.advanceTimersByTime(1500));
    expect(within(h3).getByText('Airborne · Following')).toBeInTheDocument();
    expect(screen.getByText('Landing · Pilot override')).toBeInTheDocument();
    expect(h3).toHaveFocus(); expect(h3).toHaveAttribute('aria-pressed', 'true');
    act(() => jest.advanceTimersByTime(1500));
    expect(within(h3).getByText('Telemetry unavailable')).toBeInTheDocument();
    view.rerender(<SwarmClusterDiagram {...props} />);
    expect(within(h3).getByText('Airborne · Following')).toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});
