import { act, renderHook } from '@testing-library/react';
import { toast } from 'react-toastify';
import useCommandNotifications from './useCommandNotifications';

jest.mock('react-toastify', () => ({
  toast: { info: jest.fn(), error: jest.fn(), warning: jest.fn() },
}));

const origin = { commandId: 'launch', originPath: '/swarm-design', commandLabel: 'Takeoff' };
const completed = { ...origin, isTerminal: true, outcome: 'completed' };
const failed = { ...completed, outcome: 'failed' };
const read = (scope, history = []) => renderHook(
  items => useCommandNotifications(scope, items), { initialProps: history },
);

beforeEach(() => {
  jest.clearAllMocks();
  sessionStorage.clear();
  window.history.replaceState(null, '', '/swarm-design');
});
afterEach(() => window.history.replaceState(null, '', '/'));

test('same-page completion enters history silently and never produces a delayed toast', () => {
  const view = read('station');
  act(() => view.result.current.track(origin));
  view.rerender([completed]);
  expect(view.result.current.newResults).toEqual([]);
  window.history.replaceState(null, '', '/');
  view.rerender([{ ...completed }]);
  expect(toast.info).not.toHaveBeenCalled();
});

test('one off-page failure across polls and reloads, isolated by operator and station', () => {
  const view = read('station');
  act(() => view.result.current.track(origin));
  window.history.replaceState(null, '', '/');
  view.rerender([failed]);
  view.rerender([{ ...failed, updatedAtMs: 2000 }]);
  expect(toast.error).toHaveBeenCalledWith('Takeoff · Failed', { toastId: 'command-launch' });
  view.unmount();
  const utils = read('station', [failed]);
  expect(utils.result.current.newResults).toEqual([failed]);
  expect(toast.error).toHaveBeenCalledTimes(1);
  act(() => utils.result.current.clearResults([failed]));
  utils.unmount();
  expect(read('station', [failed]).result.current.newResults).toEqual([]);
  expect(read('another-station', [failed]).result.current.newResults).toEqual([]);
});

test('late evidence reopens an acknowledged uncertainty under the original identity', () => {
  const view = read('station');
  act(() => view.result.current.track(origin));
  const timeout = { ...failed, outcome: 'timeout' };
  view.rerender([timeout]);
  act(() => view.result.current.clearResults([timeout]));
  expect(view.result.current.newResults).toEqual([]);
  const late = { ...timeout, lateEvidence: { result: 'failed', failed: 1 } };
  view.rerender([late]);
  expect(view.result.current.newResults).toEqual([late]);
  expect(toast.warning).not.toHaveBeenCalled();
});


test('only confirmed controller handoff moves an earlier partial result out of Review', () => {
  const view = read('station');
  act(() => view.result.current.track(origin));
  const mixed = { ...completed, outcome: 'partial' };
  view.rerender([mixed]);
  expect(view.result.current.newResults).toEqual([mixed]);
  view.rerender([{ ...mixed, completedSwarmReturnId: 'land' }]);
  expect(view.result.current.newResults).toEqual([]);
  view.rerender([mixed]);
  expect(view.result.current.newResults).toEqual([mixed]);
});


test('an active handoff stays quiet and a later unresolved result is still announced', () => {
  const view = read('station');
  act(() => view.result.current.track(origin));
  window.history.replaceState(null, '', '/');
  const mixed = { ...completed, commandLabel: 'Smart Swarm', outcome: 'partial' };
  view.rerender([{ ...mixed, activeSwarmReturnId: 'land' }]);
  expect(view.result.current.newResults).toEqual([]);
  expect(toast.warning).not.toHaveBeenCalled();
  view.rerender([mixed]);
  expect(view.result.current.newResults).toEqual([mixed]);
  expect(toast.warning).toHaveBeenCalledTimes(1);
});
