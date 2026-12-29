import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { AircraftActions, AircraftMenuProvider, useAircraftMenu } from './AircraftMenu';

const members = [{ hw_id: '1', follow: '0' }, { hw_id: '2', follow: '1' }];
function TestRow({ ids }) {
  const menu = useAircraftMenu();
  return <><button {...menu.bind(ids)}>Plot</button><AircraftActions id="2" /></>;
}
function fixture(action, ids = '2', scope = 'one', jog = true) {
  return <AircraftMenuProvider scope={scope} members={members} onAction={action} canJog={() => jog}>
    <TestRow ids={ids} />
  </AircraftMenuProvider>;
}

test('keyboard menus focus the first action and return focus on Escape', async () => {
  const action = jest.fn();
  render(fixture(action));
  const row = screen.getByText('Plot');
  fireEvent.keyDown(row, { key: 'F10', shiftKey: true });
  const first = screen.getByRole('menuitem', { name: /Make leader/ });
  expect(first).toHaveFocus();
  fireEvent.keyDown(first, { key: 'ArrowDown' });
  expect(screen.getByRole('menuitem', { name: /Follow…/ })).toHaveFocus();
  fireEvent.keyDown(first, { key: 'Escape' });
  expect(row).toHaveFocus();
  expect(action).not.toHaveBeenCalled();
});

test('overlapping aircraft require explicit disambiguation before an action', () => {
  const action = jest.fn();
  render(fixture(action, ['1', '2']));
  fireEvent.contextMenu(screen.getByText('Plot'), { clientX: 800, clientY: 430 });
  const menu = within(screen.getByRole('menu', { name: 'Choose aircraft' }));
  fireEvent.click(menu.getByText('H2'));
  expect(action).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('menuitem', { name: 'Edit spacing…' }));
  expect(action).toHaveBeenCalledWith('edit', '2');
});

test('an availability change cannot move another command under the pointer', () => {
  const action = jest.fn();
  const { rerender } = render(fixture(action));
  fireEvent.click(screen.getByRole('button', { name: 'Actions for H2' }));
  rerender(fixture(action, '2', 'one', false));
  expect(screen.getByRole('menuitem', { name: 'Jog…' })).toHaveAttribute('aria-disabled', 'true');
  rerender(fixture(action, '2', 'two'));
  expect(screen.queryByRole('menu')).toBeNull();
  expect(action).not.toHaveBeenCalled();
});

test('a touch pan cancels long press and releasing a long press sends nothing', () => {
  jest.useFakeTimers();
  try {
    const action = jest.fn();
    render(fixture(action));
    const row = screen.getByText('Plot');
    const touch = (type, x) => {
      const event = new MouseEvent(type, { bubbles: true, clientX: x, clientY: 40 });
      Object.defineProperty(event, 'pointerType', { value: 'touch' });
      fireEvent(row, event);
    };
    touch('pointerdown', 10);
    touch('pointermove', 30);
    act(() => jest.advanceTimersByTime(600));
    expect(screen.queryByRole('menu')).toBeNull();
    touch('pointerdown', 10);
    act(() => jest.advanceTimersByTime(600));
    touch('pointerup', 10);
    expect(screen.getByRole('menu')).toBeVisible();
    expect(action).not.toHaveBeenCalled();
  } finally { jest.useRealTimers(); }
});
