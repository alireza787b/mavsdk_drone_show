import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { ActionButton } from './ActionButton';

test('changes in place and only permits an explicit retry after an error', () => {
  jest.useFakeTimers();
  try {
    const send = jest.fn(), retry = jest.fn();
    const action = phase => <ActionButton phase={phase} onClick={send} onRetry={retry}>Apply</ActionButton>;
    const view = render(action('pending'));
    const button = screen.getByRole('button');
    fireEvent.click(button);
    expect(button).toHaveAttribute('aria-busy', 'true');
    view.rerender(action('checking'));
    expect(button).toBeDisabled();
    view.rerender(action('error'));
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(retry).toHaveBeenCalledTimes(1);
    expect(send).not.toHaveBeenCalled();
    view.rerender(action('success'));
    expect(button).toBeDisabled();
    act(() => jest.advanceTimersByTime(1500));
    expect(screen.getByRole('button', { name: 'Apply' })).toBe(button);
    expect(button).toBeEnabled();
  } finally { jest.useRealTimers(); }
});
