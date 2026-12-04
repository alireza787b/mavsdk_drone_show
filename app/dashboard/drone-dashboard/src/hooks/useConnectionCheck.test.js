import { act, renderHook } from '@testing-library/react';
import useConnectionCheck from './useConnectionCheck';

test('a brief gap recovers from the existing feed and cancels pending retries', () => {
  jest.useFakeTimers();
  try {
    const refresh = jest.fn();
    const view = renderHook(({ missing }) => useConnectionCheck(missing, '1,2', refresh),
      { initialProps: { missing: true } });
    act(() => view.result.current.start());
    expect(view.result.current.state).toBe('checking');
    act(() => view.result.current.start());
    expect(refresh).toHaveBeenCalledTimes(1);
    act(() => { jest.advanceTimersByTime(1900); });
    view.rerender({ missing: false });
    expect(view.result.current.state).toBe(null);
    act(() => { jest.advanceTimersByTime(6000); });
    expect(refresh).toHaveBeenCalledTimes(1);
  } finally { jest.useRealTimers(); }
});

test('sustained loss offers another check, and a new target cancels the previous check', () => {
  jest.useFakeTimers();
  try {
    const refresh = jest.fn();
    const view = renderHook(({ scope }) => useConnectionCheck(true, scope, refresh),
      { initialProps: { scope: '1,2' } });
    act(() => view.result.current.start());
    act(() => { jest.advanceTimersByTime(6000); });
    expect(view.result.current.state).toBe('expired');
    expect(refresh).toHaveBeenCalledTimes(2);
    act(() => view.result.current.start());
    view.rerender({ scope: '2' });
    expect(view.result.current.state).toBe(null);
    act(() => { jest.advanceTimersByTime(6000); });
    expect(refresh).toHaveBeenCalledTimes(3);
  } finally { jest.useRealTimers(); }
});
