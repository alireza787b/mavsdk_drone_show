import useDialogScrollLock from '../../hooks/useDialogScrollLock';
import React, { useEffect, useId, useRef } from 'react';
import { ActionButton } from './ActionButton';
import ReactDOM from 'react-dom';
import PropTypes from 'prop-types';
import { FaBookOpen, FaEllipsisH, FaExclamationTriangle, FaInfoCircle, FaTimes } from 'react-icons/fa';

import { buildDocsUrl, getRouteDoc } from '../../config/routeDocs';
import { GIT_BRANCH, GIT_REPO } from '../../version';
import '../../styles/OperatorPrimitives.css';
import '../../styles/OperatorConsole.css';

const TONES = ['neutral', 'info', 'success', 'warning', 'danger', 'muted'];
const SIZES = ['sm', 'md', 'lg'];

export function StatusBadge({ tone = 'neutral', icon = null, children, className = '', ...props }) {
  return (
    <span
      {...props}
      className={['operator-status-badge', `operator-status-badge--${tone}`, className].filter(Boolean).join(' ')}
    >
      {icon ? <span className="operator-status-badge__icon" aria-hidden="true">{icon}</span> : null}
      <span className="operator-status-badge__label">{children}</span>
    </span>
  );
}

StatusBadge.propTypes = {
  tone: PropTypes.oneOf(TONES),
  icon: PropTypes.node,
  children: PropTypes.node.isRequired,
  className: PropTypes.string,
};

export function ActionIconButton({
  icon,
  label,
  children = null,
  tone = 'neutral',
  size = 'md',
  active = false,
  className = '',
  type = 'button',
  phase, pendingLabel, checkingLabel, successLabel, retryLabel, onRetry,
  ...buttonProps
}) {
  const Button = phase == null ? 'button' : ActionButton;
  const feedback = phase == null ? {} : { phase, pendingLabel, checkingLabel, successLabel, retryLabel, onRetry, iconOnly: !children };
  return (
    <Button
      {...feedback}
      {...buttonProps}
      type={type}
      aria-label={label}
      aria-pressed={buttonProps['aria-pressed'] ?? (active || undefined)}
      className={[
        'operator-action-icon-button',
        `operator-action-icon-button--${tone}`,
        `operator-action-icon-button--${size}`,
        active ? 'is-active' : '',
        className,
      ].filter(Boolean).join(' ')}
    >
      <span className="operator-action-icon-button__icon" aria-hidden="true">{icon}</span>
      {children ? <span className="operator-action-icon-button__text">{children}</span> : null}
    </Button>
  );
}

ActionIconButton.propTypes = {
  icon: PropTypes.node.isRequired,
  label: PropTypes.string.isRequired,
  children: PropTypes.node,
  tone: PropTypes.oneOf(TONES),
  size: PropTypes.oneOf(SIZES),
  active: PropTypes.bool,
  className: PropTypes.string,
  type: PropTypes.oneOf(['button', 'submit', 'reset']),
};

export function OperatorCard({
  as: Component = 'article',
  tone = 'neutral',
  compact = false,
  selected = false,
  className = '',
  children,
  ...props
}) {
  return (
    <Component
      {...props}
      className={[
        'operator-card',
        `operator-card--${tone}`,
        compact ? 'operator-card--compact' : '',
        selected ? 'is-selected' : '',
        className,
      ].filter(Boolean).join(' ')}
    >
      {children}
    </Component>
  );
}

OperatorCard.propTypes = {
  as: PropTypes.elementType,
  tone: PropTypes.oneOf(TONES),
  compact: PropTypes.bool,
  selected: PropTypes.bool,
  className: PropTypes.string,
  children: PropTypes.node.isRequired,
};

export function MetricPill({ label, value, detail = '', icon = null, tone = 'neutral' }) {
  return (
    <OperatorCard as="div" compact tone={tone} className="operator-metric-pill" role="listitem">
      {icon ? <span className="operator-metric-pill__icon" aria-hidden="true">{icon}</span> : null}
      <span className="operator-metric-pill__body">
        <span className="operator-metric-pill__value">{value}</span>
        <span className="operator-metric-pill__label">{label}</span>
        {detail ? <span className="operator-metric-pill__detail">{detail}</span> : null}
      </span>
    </OperatorCard>
  );
}

MetricPill.propTypes = {
  label: PropTypes.string.isRequired,
  value: PropTypes.node.isRequired,
  detail: PropTypes.node,
  icon: PropTypes.node,
  tone: PropTypes.oneOf(TONES),
};

export function MetricStrip({ items = [], label = 'Status summary', className = '' }) {
  return (
    <div className={['operator-metric-strip', className].filter(Boolean).join(' ')} role="list" aria-label={label}>
      {items.map((item) => (
        <MetricPill
          key={item.key || item.label}
          label={item.label}
          value={item.value}
          detail={item.detail}
          icon={item.icon}
          tone={item.tone || 'neutral'}
        />
      ))}
    </div>
  );
}

MetricStrip.propTypes = {
  items: PropTypes.arrayOf(PropTypes.shape({
    key: PropTypes.string,
    label: PropTypes.string.isRequired,
    value: PropTypes.node.isRequired,
    detail: PropTypes.node,
    icon: PropTypes.node,
    tone: PropTypes.oneOf(TONES),
  })),
  label: PropTypes.string,
  className: PropTypes.string,
};

export const ShellGuideContext = React.createContext(null);

export function DocsLink({
  route,
  doc = null,
  repoUrl = GIT_REPO,
  repoWebUrl = '',
  branch = GIT_BRANCH,
  label = '',
  compact = false,
  className = '',
  onClick = undefined,
}) {
  const resolvedDoc = doc || getRouteDoc(route);
  const setShellGuide = React.useContext(ShellGuideContext);
  // Keep explicit contextual documents inline, even when the route has its own guide.
  const inShell = Boolean(setShellGuide && compact && !doc && resolvedDoc);
  React.useLayoutEffect(() => {
    if (!inShell || (repoUrl === GIT_REPO && !repoWebUrl && branch === GIT_BRANCH)) return undefined;
    setShellGuide({ doc: resolvedDoc, repoUrl, repoWebUrl, branch });
    return () => setShellGuide(null);
  }, [inShell, setShellGuide, resolvedDoc, repoUrl, repoWebUrl, branch]);
  if (inShell) return null;
  const href = buildDocsUrl(resolvedDoc, { repoUrl: repoUrl || GIT_REPO, repoWebUrl, branch: branch || GIT_BRANCH });

  if (!resolvedDoc || !href) {
    return null;
  }

  const resolvedLabel = label || resolvedDoc.label || 'Guide';

  return (
    <a
      className={['operator-docs-link', compact ? 'operator-docs-link--compact' : '', className].filter(Boolean).join(' ')}
      href={href}
      aria-label={resolvedLabel}
      onClick={onClick}
      target={href.startsWith('http') ? '_blank' : undefined}
      rel={href.startsWith('http') ? 'noreferrer' : undefined}
    >
      <FaBookOpen aria-hidden="true" />
      <span>{resolvedLabel}</span>
    </a>
  );
}

DocsLink.propTypes = {
  route: PropTypes.string,
  doc: PropTypes.shape({
    label: PropTypes.string,
    docPath: PropTypes.string.isRequired,
  }),
  repoUrl: PropTypes.string,
  repoWebUrl: PropTypes.string,
  branch: PropTypes.string,
  label: PropTypes.string,
  compact: PropTypes.bool,
  className: PropTypes.string,
  onClick: PropTypes.func,
};

export function PageActionBar({
  primary = [],
  secondary = [],
  overflowLabel = 'More',
  className = '',
}) {
  const normalizedPrimary = React.Children.toArray(primary).filter(Boolean);
  const normalizedSecondary = React.Children.toArray(secondary).filter(Boolean);
  const overflowSecondary = normalizedSecondary.map((child, index) => (
    React.isValidElement(child)
      ? React.cloneElement(child, { key: `overflow-${child.key || index}` })
      : child
  ));

  if (!normalizedPrimary.length && !normalizedSecondary.length) {
    return null;
  }

  return (
    <div className={['operator-page-action-bar', className].filter(Boolean).join(' ')}>
      {normalizedPrimary.length ? (
        <div className="operator-page-action-bar__primary">
          {normalizedPrimary}
        </div>
      ) : null}

      {normalizedSecondary.length ? (
        <>
          <div className="operator-page-action-bar__secondary-inline" aria-label="Secondary page actions">
            {normalizedSecondary}
          </div>
          <details className="operator-page-action-bar__overflow">
            <summary aria-label={`${overflowLabel} page actions`}>
              <FaEllipsisH aria-hidden="true" />
              <span>{overflowLabel}</span>
            </summary>
            <div className="operator-page-action-bar__overflow-panel">
              {overflowSecondary}
            </div>
          </details>
        </>
      ) : null}
    </div>
  );
}

PageActionBar.propTypes = {
  primary: PropTypes.node,
  secondary: PropTypes.node,
  overflowLabel: PropTypes.string,
  className: PropTypes.string,
};

export function PageShell({
  eyebrow = '',
  title,
  subtitle = '',
  icon = null,
  docsRoute = '',
  docsOptions = {},
  actions = null,
  status = null,
  children,
  className = '',
}) {
  return (
    <main className={['operator-page-shell', className].filter(Boolean).join(' ')}>
      <header className="operator-page-shell__header">
        <div className="operator-page-shell__identity">
          {icon ? <span className="operator-page-shell__icon" aria-hidden="true">{icon}</span> : null}
          <div className="operator-page-shell__copy">
            {eyebrow ? <span className="operator-page-shell__eyebrow">{eyebrow}</span> : null}
            <h1>{title}</h1>
            {subtitle ? <p>{subtitle}</p> : null}
          </div>
        </div>
        <div className="operator-page-shell__tools">
          {status}
          {docsRoute ? <DocsLink route={docsRoute} compact {...docsOptions} /> : null}
          {actions}
        </div>
      </header>
      {children}
    </main>
  );
}

PageShell.propTypes = {
  eyebrow: PropTypes.string,
  title: PropTypes.string.isRequired,
  subtitle: PropTypes.string,
  icon: PropTypes.node,
  docsRoute: PropTypes.string,
  docsOptions: PropTypes.object,
  actions: PropTypes.node,
  status: PropTypes.node,
  children: PropTypes.node.isRequired,
  className: PropTypes.string,
};

export function OperatorNotice({
  tone = 'info',
  title,
  children = null,
  icon = null,
  action = null,
  className = '',
  role = tone === 'danger' ? 'alert' : 'status',
}) {
  const defaultIcon = tone === 'warning' || tone === 'danger' ? <FaExclamationTriangle /> : <FaInfoCircle />;
  return (
    <div
      className={['operator-notice', `operator-notice--${tone}`, className].filter(Boolean).join(' ')}
      role={role}
    >
      <span className="operator-notice__icon" aria-hidden="true">{icon || defaultIcon}</span>
      <div className="operator-notice__body">
        <strong>{title}</strong>
        {children ? <div className="operator-notice__detail">{children}</div> : null}
      </div>
      {action ? <div className="operator-notice__action">{action}</div> : null}
    </div>
  );
}

OperatorNotice.propTypes = {
  tone: PropTypes.oneOf(['info', 'success', 'warning', 'danger', 'neutral']),
  title: PropTypes.string.isRequired,
  children: PropTypes.node,
  icon: PropTypes.node,
  action: PropTypes.node,
  className: PropTypes.string,
  role: PropTypes.string,
};

export function EmptyState({ icon = null, title, detail = '', action = null, className = '' }) {
  return (
    <OperatorCard as="section" compact tone="muted" className={['operator-empty-state', className].filter(Boolean).join(' ')}>
      {icon ? <span className="operator-empty-state__icon" aria-hidden="true">{icon}</span> : null}
      <div className="operator-empty-state__body">
        <h2>{title}</h2>
        {detail ? <p>{detail}</p> : null}
      </div>
      {action ? <div className="operator-empty-state__action">{action}</div> : null}
    </OperatorCard>
  );
}

EmptyState.propTypes = {
  icon: PropTypes.node,
  title: PropTypes.string.isRequired,
  detail: PropTypes.node,
  action: PropTypes.node,
  className: PropTypes.string,
};

export function ConfirmDialog({
  open,
  title,
  message,
  headerAction,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  tone = 'neutral',
  busy: pending = false,
  busyLabel = 'Working...',
  confirmPhase, checkingLabel, successLabel, retryLabel, onRetry,
  allowDismissWhileBusy = false,
  appearance = 'default',
  size = 'default',
  confirmDisabled = false,
  initialFocusRef = null,
  onConfirm,
  onCancel,
}) {
  const busy = pending || confirmPhase === 'pending' || confirmPhase === 'checking';
  const titleId = useId();
  const panelRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const previousFocus = document.activeElement;
    const panel = panelRef.current;
    const focusable = () => [...panel.querySelectorAll('button, input, select, textarea, summary, a[href], [tabindex="0"]')]
      .filter((element) => !element.disabled && !element.closest('[hidden]')
        && (!element.closest('details:not([open])') || element.closest('summary')));
    // Preserve desktop search shortcuts, but do not summon a touch keyboard
    // merely by opening a picker. The panel retains accessible modal focus.
    const preferred = initialFocusRef?.current;
    const editable = preferred?.isContentEditable || preferred?.matches('input:not([type="checkbox"]):not([type="radio"]), textarea');
    const avoidKeyboard = editable && window.matchMedia?.('(pointer: coarse)').matches;
    const initialTarget = avoidKeyboard ? panel : preferred || panel.querySelector('[data-dialog-cancel]') || panel;
    initialTarget.focus({ preventScroll: true });
    const trapFocus = (event) => {
      if (event.key !== 'Tab') return;
      const items = focusable();
      if (!items.length) { event.preventDefault(); panel.focus(); return; }
      const first = items[0];
      const last = items[items.length - 1];
      if (event.shiftKey && (document.activeElement === first || !items.includes(document.activeElement))) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !items.includes(document.activeElement))) {
        event.preventDefault(); first.focus();
      }
    };
    panel.addEventListener('keydown', trapFocus);
    return () => {
      panel.removeEventListener('keydown', trapFocus);
      if (previousFocus?.isConnected) previousFocus.focus();
    };
  }, [open, initialFocusRef]);

  useDialogScrollLock(open);
  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const handleEscape = (event) => {
      if (event.key === 'Escape' && (!busy || allowDismissWhileBusy)) {
        onCancel();
      }
    };

    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('keydown', handleEscape);
    };
  }, [busy, allowDismissWhileBusy, onCancel, open]);

  if (!open) {
    return null;
  }

  return ReactDOM.createPortal(
    <div
      className={`operator-confirm-dialog${appearance === 'console' ? ' operator-console' : ''}`}
      role="presentation"
      onMouseDown={(event) => {
        if ((!busy || allowDismissWhileBusy) && event.target === event.currentTarget) {
          onCancel();
        }
      }}
    >
      <section
        ref={panelRef}
        tabIndex={-1}
        className={`operator-confirm-dialog__panel operator-confirm-dialog__panel--${tone}${size === 'wide' ? ' operator-confirm-dialog__panel--wide' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <header className="operator-confirm-dialog__header">
          <h2 id={titleId}>{title}</h2>
          {headerAction && <span className="operator-confirm-dialog__header-action">{headerAction}</span>}
          <button
            type="button"
            className="operator-confirm-dialog__close"
            onClick={onCancel}
            disabled={busy && !allowDismissWhileBusy}
            aria-label={onConfirm ? 'Close confirmation dialog' : 'Close dialog'}
          >
            <FaTimes aria-hidden="true" />
          </button>
        </header>
        <div className="operator-confirm-dialog__message">{message}</div>
        <footer className="operator-confirm-dialog__actions">
          <button type="button" data-dialog-cancel className="operator-button operator-button--ghost" onClick={onCancel} disabled={busy && !allowDismissWhileBusy}>
            {cancelLabel}
          </button>
          {onConfirm && <ActionButton phase={confirmPhase ?? (busy ? 'pending' : 'idle')} pendingLabel={busyLabel}
            checkingLabel={checkingLabel} successLabel={successLabel} retryLabel={retryLabel} onRetry={onRetry}
            type="button"
            className={`operator-button operator-button--${tone === 'danger' ? 'danger' : 'primary'}`}
            onClick={onConfirm}
            disabled={busy || confirmDisabled}
          >
            {confirmLabel}
          </ActionButton>}
        </footer>
      </section>
    </div>,
    document.body,
  );
}

ConfirmDialog.propTypes = {
  size: PropTypes.oneOf(['default', 'wide']),
  open: PropTypes.bool.isRequired,
  allowDismissWhileBusy: PropTypes.bool,
  title: PropTypes.string.isRequired,
  message: PropTypes.node.isRequired,
  headerAction: PropTypes.node,
  confirmLabel: PropTypes.string,
  busyLabel: PropTypes.string,
  cancelLabel: PropTypes.string,
  tone: PropTypes.oneOf(['neutral', 'danger']),
  busy: PropTypes.bool,
  confirmPhase: PropTypes.oneOf(['idle', 'pending', 'checking', 'partial', 'uncertain', 'success', 'error']),
  checkingLabel: PropTypes.string,
  retryLabel: PropTypes.string,
  successLabel: PropTypes.string,
  onRetry: PropTypes.func,
  appearance: PropTypes.oneOf(['default', 'console']),
  confirmDisabled: PropTypes.bool,
  initialFocusRef: PropTypes.shape({ current: PropTypes.any }),
  onConfirm: PropTypes.func,
  onCancel: PropTypes.func.isRequired,
};
