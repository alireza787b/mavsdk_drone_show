import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import { aircraftName } from '../utilities/aircraftName';
import Menu from '@mui/material/Menu';
import MenuItem from '@mui/material/MenuItem';
import ListSubheader from '@mui/material/ListSubheader';
import { FaArrowsAlt, FaEllipsisH, FaInfoCircle, FaLink, FaRulerCombined, FaStar } from 'react-icons/fa';
import '../styles/AircraftMenu.css';

const Context = createContext(null);
const noop = { bind: () => ({}), open: () => {}, active: false };
export const useAircraftMenu = () => useContext(Context) || noop;

const allowed = () => true;

export function AircraftActions({ id }) {
  const menu = useContext(Context);
  if (!menu?.has(id)) return null;
  const label = `Actions for ${menu.labelFor(id)}`;
  return <button type="button" className="aircraft-actions" aria-haspopup="menu" aria-label={label} title={label}
    {...menu.bind(id)} aria-expanded={menu.includes(id)} onClick={event => {
      event.stopPropagation();
      menu.open(id, event, true);
    }}><FaEllipsisH aria-hidden="true" /></button>;
}

function anchor(element) {
  const bounds = element?.getBoundingClientRect?.();
  return { left: Math.round(bounds?.left || 0), top: Math.round(bounds?.bottom || 0) };
}

export function AircraftMenuProvider({ children, scope, members, onAction, canEdit = allowed, canJog = allowed, design = false }) {
  const [popup, setPopup] = useState(null);
  const press = useRef(null);
  const suppress = useRef(null);
  const roster = new Map(members.map(m => [String(m.hw_id), m]));
  const name = m => aircraftName(m, members);
  const labelFor = key => name(roster.get(String(key)) || { hw_id: key });
  const has = id => roster.has(String(id));
  const active = popup?.scope === scope && popup?.ids.every(has) ? popup : null;
  const id = active?.ids.length === 1 ? active.ids[0] : null;
  const member = roster.get(id);

  function cancel() {
    clearTimeout(press.current?.timer);
    press.current = null;
  }
  useEffect(() => {
    // A long press can synthesize a click on the newly opened menu or backdrop.
    const consumeRelease = event => {
      if (suppress.current && event.cancelable) event.preventDefault();
      suppress.current = null;
    };
    document.addEventListener('touchend', consumeRelease, { capture: true, passive: false });
    document.addEventListener('scroll', cancel, true);
    document.addEventListener('pointerdown', cancel, true);
    window.addEventListener('blur', cancel);
    return () => {
      cancel();
      document.removeEventListener('touchend', consumeRelease, true);
      document.removeEventListener('scroll', cancel, true);
      document.removeEventListener('pointerdown', cancel, true);
      window.removeEventListener('blur', cancel);
    };
  }, [scope]);
  useEffect(() => {
    if (popup && !active) setPopup(null);
  }, [popup, active]);

  function open(input, event, atControl = false) {
    const ids = [...new Set([].concat(input).map(String))].filter(has);
    if (!ids.length) return;
    event.preventDefault?.();
    event.stopPropagation?.();
    cancel();
    const element = event.currentTarget || event.target;
    const position = atControl || !Number.isFinite(event.clientX)
      ? anchor(element) : { left: Math.round(event.clientX), top: Math.round(event.clientY) };
    if (!atControl && Number.isFinite(event.clientX)) {
      // Keep the selected marker visible when there is room beside it.
      position.left += position.left + 256 < window.innerWidth ? 24 : -244;
      position.left = Math.max(16, position.left);
    }
    // MUI restores focus to the active element after dismissal.
    element?.focus?.({ preventScroll: true });
    setPopup({ scope, ids, position, jog: ids.length === 1 && canJog(ids[0]) });
  }

  function bind(input, onLongPress) {
    return {
      onContextMenu: event => {
        if (press.current) {
          suppress.current = event.currentTarget;
          onLongPress?.();
        }
        open(input, event);
      },
      onKeyDown: event => {
        if (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')) open(input, event, true);
      },
      onPointerDownCapture: event => {
        suppress.current = null;
        if (event.pointerType === 'mouse' || event.button !== 0 || event.isPrimary === false) return;
        const { clientX, clientY, currentTarget, pointerId } = event;
        press.current = { clientX, clientY, pointerId, timer: setTimeout(() => {
          if (!currentTarget.isConnected) return;
          suppress.current = currentTarget;
          onLongPress?.();
          open(input, { clientX, clientY, currentTarget });
        }, 550) };
      },
      onPointerMoveCapture: event => {
        const p = press.current;
        if (p && (p.pointerId !== event.pointerId || Math.hypot(event.clientX - p.clientX, event.clientY - p.clientY) > 8)) cancel();
      },
      onPointerCancelCapture: cancel,
      onPointerUpCapture: cancel,
      onClickCapture: event => {
        if (suppress.current === event.currentTarget && event.detail !== 0) {
          event.preventDefault();
          event.stopPropagation();
          suppress.current = null;
        }
      },
    };
  }

  const editable = member && member.follow != null && canEdit(id);
  const choose = action => {
    setPopup(null);
    if (id) onAction(action, id);
  };
  const leader = member && String(member.follow) === '0';
  const actions = [
    ...(editable && !leader ? [['leader', design ? 'Make leader' : 'Make leader…', FaStar]] : []),
    ...(editable ? [['follow', 'Follow…', FaLink], ['edit', leader ? 'Edit formation…' : 'Edit spacing…', FaRulerCombined]] : []),
    ...(member && member.follow != null && active?.jog ? [['jog', 'Jog…', FaArrowsAlt]] : []),
    ['inspect', 'Aircraft details', FaInfoCircle],
  ];
  return <Context.Provider value={{ bind, open, has, labelFor, active: Boolean(active), includes: key => Boolean(active?.ids.includes(String(key))) }}>
    {children}
    {active && <Menu disableScrollLock key={JSON.stringify(active.ids)} container={() => document.fullscreenElement || document.body} open onClose={() => setPopup(null)}
      anchorReference="anchorPosition" anchorPosition={active.position} transitionDuration={0}
      className="aircraft-menu" MenuListProps={{ 'aria-label': id ? `Actions for ${labelFor(id)}` : 'Choose aircraft' }}>
      <ListSubheader role="presentation" disableSticky className="aircraft-menu__heading">
        {member ? <><strong>{name(member)}</strong>{member.follow != null && <span>{leader ? 'Leader' : `Follows ${labelFor(member.follow)}`}</span>}</> : 'Choose aircraft'}
      </ListSubheader>
      {id ? actions.map(([action, label, Icon]) =>
        <MenuItem key={action} disableRipple disabled={action === 'jog' && !canJog(id)} divider={action === 'edit'} onClick={() => choose(action)}>
          <Icon aria-hidden="true" />{label}
        </MenuItem>) : active.ids.map(key =>
        <MenuItem key={key} disableRipple onClick={() => setPopup({ ...active, ids: [key], jog: canJog(key) })}>
          {labelFor(key)}
        </MenuItem>)}
    </Menu>}
  </Context.Provider>;
}
