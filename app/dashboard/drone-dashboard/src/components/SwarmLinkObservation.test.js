import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { LeaderLinkDetails, readLeaderLink } from './SwarmLinkObservation';
import SwarmClusterDiagram from './SwarmClusterDiagram';

const leader = { hw_id: '1', follow: '0' };
const follower = { hw_id: '2', follow: '1', available: true, link_observation: {
  state: 'delayed', session_id: 'run', hw_id: '2', leader_hw_id: '1', valid_until_ms: 11000,
  position_age_ms: 912, heading_age_ms: 910, max_gap_ms: null, transport: 'http-fallback',
} };
test.each([
  [{}, 'other run', 6000],
  [{ follow: '3' }, 'run', 6000],
  [{ hw_id: '4' }, 'run', 6000],
  [{ available: false }, 'run', 6000],
  [{ link_observation: null }, 'run', 6000],
  [{}, 'run', 11000],
])('unknown links cannot reuse another edge, session or expired measurement', (override, run, now) => {
  expect(readLeaderLink({ ...follower, ...override }, run, now)).toEqual({ state: 'unknown' });
});

test('the existing aircraft inspector carries the link and accepts an explicit row selection', () => {
  const select = jest.fn();
  const observation = readLeaderLink(follower, 'run', 10999);
  render(<><SwarmClusterDiagram members={[leader, follower]} links={{ '2': observation }} onSelect={select} />
    <LeaderLinkDetails observation={observation} follow="1" /></>);
  const row = screen.getByRole('button', { name: 'H2' });
  expect(row).toHaveAccessibleDescription('Leader H1 · Updates delayed');
  fireEvent.click(row);
  expect(select).toHaveBeenCalledWith('2');
  expect(screen.getByText('912 ms')).toBeVisible();
  expect(screen.getByRole('region', { name: 'Leader link' })).toHaveTextContent('Longest update gapUnknown');
  expect(screen.getByText('HTTP fallback')).toBeVisible();
  expect(readLeaderLink(leader, 'run', 1)).toBeNull();
});

test('current leader data and continued Hold are distinct observations', () => {
  render(<LeaderLinkDetails follow="1" holding observation={{ ...follower.link_observation, state: 'fresh' }} />);
  expect(screen.getByText('Leader data restored · aircraft still holding. Following has not resumed.')).toBeVisible();
  expect(screen.getByText('Receiving updates')).toBeVisible();
});

test.each(['preferred', 'backup'])('the open inspector identifies the reported %s leader path', connectionPath => {
  render(<LeaderLinkDetails follow="1" observation={{ ...follower.link_observation, connection_path: connectionPath }} />);
  expect(screen.getByText('Leader path')).toBeVisible();
  expect(screen.getByText(connectionPath === 'backup' ? 'Backup address' : 'Preferred address')).toBeVisible();
});

test('older observations do not imply a known leader address path', () => {
  render(<LeaderLinkDetails follow="1" observation={follower.link_observation} />);
  expect(screen.getByText('Leader path').nextSibling).toHaveTextContent('Unknown');
});


test('link detail retains brief unknown state, ages its original sample and expires once', () => {
  jest.useFakeTimers();
  try {
    const observation = { state: 'fresh', observed_at_ms: Date.now(), position_age_ms: 100, heading_age_ms: 100 };
    const view = render(<LeaderLinkDetails follow="1" observation={observation} holding />);
    view.rerender(<LeaderLinkDetails follow="1" observation={{ state: 'unknown' }} holding={null} />);
    act(() => jest.advanceTimersByTime(1500));
    expect(screen.getByText('Receiving updates')).toBeInTheDocument();
    expect(screen.getByText(/Following has not resumed/)).toBeInTheDocument();
    expect(screen.getAllByText('1.6 s')).toHaveLength(2);
    act(() => jest.advanceTimersByTime(1500));
    expect(screen.getByText('Unknown')).toBeInTheDocument();
    expect(screen.queryByText(/Following has not resumed/)).not.toBeInTheDocument();
  } finally { jest.useRealTimers(); }
});


test('a confirmed native change clears the holding explanation inside link grace', () => {
  const view = render(<LeaderLinkDetails follow="1" observation={{ state: 'fresh' }} holding />);
  view.rerender(<LeaderLinkDetails follow="1" observation={{ state: 'unknown' }} holding={false} />);
  expect(screen.getByText('Receiving updates')).toBeInTheDocument();
  expect(screen.queryByText(/Following has not resumed/)).not.toBeInTheDocument();
});


test('relay route identifies its accepted source and age without inferring an unknown path', () => {
  render(<LeaderLinkDetails follow="1" observation={{ ...follower.link_observation, transport: 'http-relay',
    connection_path: 'peer', relay_hw_id: '3', observed_at_ms: 10000, path_changed_at_ms: 7500 }} />);
  expect(screen.getByText('HTTP relay')).toBeVisible();
  expect(screen.getByText('Peer relay · H3')).toBeVisible();
  expect(screen.getByText('Path age at sample').nextSibling).toHaveTextContent('2.5 s');
});
