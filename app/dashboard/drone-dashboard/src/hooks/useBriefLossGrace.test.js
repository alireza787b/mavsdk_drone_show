import { act, renderHook } from '@testing-library/react';
import useBriefLossGrace from './useBriefLossGrace';

beforeEach(() => { jest.useFakeTimers(); });
afterEach(() => { jest.useRealTimers(); });

test('one or two seconds of missing data keeps presentation stable; sustained loss is shown', () => {
  const view = renderHook(({ value, missing, scope }) => useBriefLossGrace(value, missing, scope), {
    initialProps: { value: 'observed', missing: false, scope: 'H1' },
  });
  view.rerender({ value: 'unavailable', missing: true, scope: 'H1' });
  act(() => jest.advanceTimersByTime(2000));
  expect(view.result.current).toEqual({ value: 'observed', retained: true });
  view.rerender({ value: 'new observation', missing: false, scope: 'H1' });
  expect(view.result.current.value).toBe('new observation');
  view.rerender({ value: 'unavailable', missing: true, scope: 'H1' });
  act(() => jest.advanceTimersByTime(3000));
  expect(view.result.current).toEqual({ value: 'unavailable', retained: false });
});

test('a confirmed change and a different aircraft scope bypass the missing-data grace', () => {
  const view = renderHook(({ value, missing, scope }) => useBriefLossGrace(value, missing, scope), {
    initialProps: { value: 'allowed', missing: false, scope: 'H1' },
  });
  view.rerender({ value: 'native denial', missing: false, scope: 'H1' });
  expect(view.result.current.value).toBe('native denial');
  view.rerender({ value: 'unavailable', missing: true, scope: 'H2' });
  expect(view.result.current).toEqual({ value: 'unavailable', retained: false });
});
