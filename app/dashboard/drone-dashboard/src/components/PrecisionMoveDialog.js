import { ActionButton } from './ui/ActionButton';
import React, { useCallback, useEffect, useId, useMemo, useState } from 'react';
import PropTypes from 'prop-types';
import {
  FaArrowDown,
  FaArrowLeft,
  FaArrowRight,
  FaArrowUp,
  FaCompass,
  FaHandPaper,
  FaRedo,
  FaUndo,
} from 'react-icons/fa';
import { TbDrone } from 'react-icons/tb';

import { ConfirmDialog } from './ui';
import JogPanel, { JogStatus } from './JogPanel';
import { DRONE_ACTION_NAMES, DRONE_ACTION_TYPES } from '../constants/droneConstants';
import { getFleetNodeEnvResponse, getPrecisionMovePolicyResponse } from '../services/gcsApiService';
import { getActionExecutionPolicy } from '../utilities/commandExecutionPolicy';
import { normalizeSettingValue } from '../utilities/environmentSettings';

const MOVE_STEP_OPTIONS = [0.25, 0.5, 1, 2, 5];
const YAW_STEP_OPTIONS = [15, 30, 45, 90];

const DEFAULT_FORM_STATE = Object.freeze({
  frame: 'body',
  axisPrimary: '0',
  axisSecondary: '0',
  axisVertical: '0',
  yawMode: 'hold_current',
  yawDegrees: '',
  speedMps: '',
  positionToleranceM: '',
  yawToleranceDeg: '',
  settleTimeSec: '',
  timeoutSec: '',
});

const FRAME_LABELS = {
  body: {
    label: 'Aircraft-relative',
    primary: 'Forward (+) / Back (-)',
    secondary: 'Right (+) / Left (-)',
    vertical: 'Up (+) / Down (-)',
    translationKeys: ['forward', 'right', 'up'],
    directions: { forward: 'Forward', right: 'Right', back: 'Back', left: 'Left' },
  },
  ned: {
    label: 'Geographic',
    primary: 'North (+) / South (-)',
    secondary: 'East (+) / West (-)',
    vertical: 'Up (+) / Down (-)',
    translationKeys: ['north', 'east', 'up'],
    directions: { forward: 'North', right: 'East', back: 'South', left: 'West' },
  },
};

const YAW_MODE_OPTIONS = [
  { value: 'hold_current', label: 'Keep heading' },
  { value: 'relative_delta', label: 'Relative turn' },
  { value: 'absolute_heading', label: 'Absolute heading' },
];

const NATIVE_POLICY_FIELDS = {
  MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS: ['defaults', 'speed_m_s'],
  MDS_PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M: ['defaults', 'position_tolerance_m'],
  MDS_PRECISION_MOVE_DEFAULT_YAW_TOLERANCE_DEG: ['defaults', 'yaw_tolerance_deg'],
  MDS_PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC: ['defaults', 'settle_time_sec'],
  MDS_PRECISION_MOVE_DEFAULT_TIMEOUT_SEC: ['defaults', 'timeout_sec'],
  MDS_PRECISION_MOVE_MAX_TRANSLATION_M: ['limits', 'max_translation_m'],
  MDS_PRECISION_MOVE_MAX_SPEED_MPS: ['limits', 'max_speed_m_s'],
  MDS_PRECISION_MOVE_MAX_VERTICAL_SPEED_MPS: ['limits', 'max_vertical_speed_m_s'],
  MDS_PRECISION_MOVE_MAX_ACCELERATION_MPS2: ['limits', 'max_acceleration_m_s2'],
  MDS_PRECISION_MOVE_MAX_JERK_MPS3: ['limits', 'max_jerk_m_s3'],
  MDS_PRECISION_MOVE_SETTLE_SPEED_MPS: ['limits', 'settle_speed_m_s'],
  MDS_PRECISION_MOVE_POSITION_GAIN: ['limits', 'position_gain'],
  MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN: ['limits', 'velocity_damping_gain'],
  MDS_PRECISION_MOVE_MIN_POSITION_TOLERANCE_M: ['limits', 'min_position_tolerance_m'],
  MDS_PRECISION_MOVE_MAX_TIMEOUT_SEC: ['limits', 'max_timeout_sec'],
  MDS_PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M: ['limits', 'min_airborne_altitude_m'],
  MDS_PRECISION_MOVE_CONTROL_RATE_HZ: ['limits', 'control_rate_hz'],
};

function applyNativePolicy(policy, receipt, targetHwId) {
  if (String(receipt?.hw_id) !== String(targetHwId) || typeof receipt?.revision !== 'string'
    || !receipt.revision.trim() || !Array.isArray(receipt.values)) return { policy, verified: false };
  const entries = new Map(receipt.values.map((entry) => [entry.name, entry]));
  const native = {};
  for (const [name, path] of Object.entries(NATIVE_POLICY_FIELDS)) {
    const entry = entries.get(name);
    const normalized = entry?.value_type === 'float' && entry?.effective_source === 'running_companion'
      ? normalizeSettingValue(entry, entry.effective_value) : null;
    if (normalized === null) return { policy, verified: false };
    const value = Number(normalized);
    native[path[0]] = { ...(native[path[0]] || {}), [path[1]]: value };
  }
  if (native.defaults.speed_m_s > native.limits.max_speed_m_s
    || native.defaults.position_tolerance_m < native.limits.min_position_tolerance_m
    || native.defaults.timeout_sec > native.limits.max_timeout_sec) return { policy, verified: false };
  return { policy: { ...policy, defaults: native.defaults, limits: native.limits, source: 'aircraft' }, verified: true };
}

const CONTROL_MODE_OPTIONS = [['planned', 'Planned'], ['live_jog', 'Live Jog']];
const DIRECTION_BUTTONS = [
  ['forward', 'axisPrimary', 'primary', 1, FaArrowUp],
  ['left', 'axisSecondary', 'secondary', -1, FaArrowLeft],
  ['right', 'axisSecondary', 'secondary', 1, FaArrowRight],
  ['back', 'axisPrimary', 'primary', -1, FaArrowDown],
];
const INITIAL_MOVE_STEP = { preset: '1', custom: '1' };
const INITIAL_YAW_STEP = { preset: '30', custom: '30' };

function JogStep({ label, unit, options, value, onChange, disabled }) {
  return <div className="jog-step">
    <label>{label}
      <select value={value.preset} onChange={(event) => onChange({ ...value, preset: event.target.value })} disabled={disabled}>
        {options.map(step => <option value={step} key={step}>{step}{unit === '°' ? '°' : ` ${unit}`}</option>)}
        <option value="custom">Custom…</option>
      </select>
    </label>
    {value.preset === 'custom' && <label>Custom ({unit})
      <input type="number" inputMode="decimal" step="any" aria-label={`Custom ${label.toLowerCase()} (${unit})`}
        value={value.custom} onChange={(event) => onChange({ ...value, custom: event.target.value })} disabled={disabled} />
    </label>}
  </div>;
}

function JogDirection({ Icon, label, mark, step, unit, className = '', disabled, onClick }) {
  const quantity = step > 0 ? `${step}${unit === '°' ? '°' : ` ${unit}`}` : '';
  const name = quantity ? `${label} ${quantity}` : label;
  return <button type="button" className={`jog-direction ${className}`} aria-label={name} title={name}
    disabled={disabled || !(step > 0)} onClick={onClick}>
    <Icon aria-hidden="true" />
    <span aria-hidden="true">{[mark, quantity].filter(Boolean).join(' ')}</span>
  </button>;
}

function buildInitialState() {
  return { ...DEFAULT_FORM_STATE };
}

function parseSignedNumber(value) {
  if (value === '' || value === null || value === undefined) {
    return 0;
  }

  const numeric = Number(value);
  return Number.isFinite(numeric) ? numeric : Number.NaN;
}

function parseOptionalPositiveNumber(value) {
  if (value === '' || value === null || value === undefined) {
    return null;
  }

  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric <= 0) {
    return Number.NaN;
  }

  return numeric;
}

function formatSignedDistance(value, positiveLabel, negativeLabel) {
  if (Math.abs(value) <= 1e-9) {
    return `${positiveLabel}/${negativeLabel}: 0 m`;
  }

  const direction = value > 0 ? positiveLabel : negativeLabel;
  return `${direction} ${Math.abs(value)} m`;
}

function formatAxisValue(value) {
  if (Math.abs(value) <= 1e-9) {
    return '0';
  }
  return String(Number(value.toFixed(3)));
}

function formatRuntimeValue(value, unit, fallback = 'Runtime policy unavailable') {
  if (!Number.isFinite(Number(value))) {
    return fallback;
  }

  return `${Number(value)} ${unit}`.trim();
}

function buildPrecisionMoveResult(formState, frameConfig) {
  const primary = parseSignedNumber(formState.axisPrimary);
  const secondary = parseSignedNumber(formState.axisSecondary);
  const vertical = parseSignedNumber(formState.axisVertical);
  const yawDegrees = formState.yawMode === 'hold_current'
    ? null
    : parseSignedNumber(formState.yawDegrees);
  const speedMps = parseOptionalPositiveNumber(formState.speedMps);
  const positionToleranceM = parseOptionalPositiveNumber(formState.positionToleranceM);
  const yawToleranceDeg = parseOptionalPositiveNumber(formState.yawToleranceDeg);
  const settleTimeSec = parseOptionalPositiveNumber(formState.settleTimeSec);
  const timeoutSec = parseOptionalPositiveNumber(formState.timeoutSec);

  const numericFields = [
    { label: frameConfig.primary, value: primary },
    { label: frameConfig.secondary, value: secondary },
    { label: frameConfig.vertical, value: vertical },
  ];
  const invalidAxis = numericFields.find(({ value }) => Number.isNaN(value));
  if (invalidAxis) {
    return { error: `${invalidAxis.label} must be numeric.`, payload: null };
  }

  if (formState.yawMode !== 'hold_current' && Number.isNaN(yawDegrees)) {
    return { error: 'Yaw degrees must be numeric.', payload: null };
  }

  if (Number.isNaN(speedMps)) {
    return { error: 'Approach speed must be greater than zero.', payload: null };
  }

  if (Number.isNaN(positionToleranceM)) {
    return { error: 'Position tolerance must be greater than zero.', payload: null };
  }

  if (Number.isNaN(yawToleranceDeg)) {
    return { error: 'Yaw tolerance must be greater than zero.', payload: null };
  }

  if (Number.isNaN(settleTimeSec)) {
    return { error: 'Settle time must be greater than zero.', payload: null };
  }

  if (Number.isNaN(timeoutSec)) {
    return { error: 'Timeout must be greater than zero.', payload: null };
  }

  const hasTranslation = [primary, secondary, vertical].some((value) => Math.abs(value) > 1e-9);
  const yawOnlyRelativeZero = formState.yawMode === 'relative_delta'
    && Math.abs(Number(yawDegrees || 0)) <= 1e-9
    && !hasTranslation;

  if (!hasTranslation && formState.yawMode === 'hold_current') {
    return { error: null, payload: null };
  }

  if (yawOnlyRelativeZero) {
    return { error: 'Relative yaw-only moves must use a non-zero yaw delta.', payload: null };
  }

  const [primaryKey, secondaryKey, verticalKey] = frameConfig.translationKeys;
  const translationPayload = {
    [primaryKey]: primary,
    [secondaryKey]: secondary,
    [verticalKey]: vertical,
  };

  const yawPayload = formState.yawMode === 'hold_current'
    ? { mode: 'hold_current' }
    : { mode: formState.yawMode, degrees: yawDegrees };

  const precisionMove = {
    frame: formState.frame,
    translation_m: translationPayload,
    yaw: yawPayload,
    hold_mode: 'px4_hold',
    ...(speedMps !== null ? { speed_m_s: speedMps } : {}),
    ...(positionToleranceM !== null ? { position_tolerance_m: positionToleranceM } : {}),
    ...(yawToleranceDeg !== null ? { yaw_tolerance_deg: yawToleranceDeg } : {}),
    ...(settleTimeSec !== null ? { settle_time_sec: settleTimeSec } : {}),
    ...(timeoutSec !== null ? { timeout_sec: timeoutSec } : {}),
  };

  return {
    error: null,
    payload: precisionMove,
    preview: {
      primary,
      secondary,
      vertical,
      yawMode: formState.yawMode,
      yawDegrees,
      speedMps,
    },
  };
}

const PrecisionMoveDialog = ({
  initialMode = 'planned',
  isOpen,
  targetLabel,
  targetDescriptor,
  targetHwId = null,
  liveMonitor = null,
  jog,
  displacementM = null,
  submitting = false,
  scopeLocked = false,
  onHoldAll,
  feedback,
  onClose,
  onEditTargetScope,
  onSubmit,
  onSubmitHold,
}) => {
  const [formState, setFormState] = useState(buildInitialState);
  const [interactionMode, setInteractionMode] = useState(initialMode);
  const [moveStep, setMoveStep] = useState(INITIAL_MOVE_STEP);
  const [yawStep, setYawStep] = useState(INITIAL_YAW_STEP);
  const [policySnapshot, setPolicySnapshot] = useState(null);
  const policy = policySnapshot?.targetHwId === targetHwId ? policySnapshot.policy : null;
  const [policyLoading, setPolicyLoading] = useState(false);
  const [policyError, setPolicyError] = useState('');
  const modeName = useId();
  const quickMoveStepM = Number(moveStep.preset === 'custom' ? moveStep.custom : moveStep.preset);
  const quickYawStepDeg = Number(yawStep.preset === 'custom' ? yawStep.custom : yawStep.preset);

  useEffect(() => {
    if (isOpen) {
      setFormState(buildInitialState());
      setInteractionMode(initialMode);
      setMoveStep(INITIAL_MOVE_STEP);
      setYawStep(INITIAL_YAW_STEP);
    }
  }, [isOpen, targetHwId, initialMode]);

  useEffect(() => {
    if (!isOpen) {
      return undefined;
    }

    let cancelled = false;
    const controller = new AbortController();
    setPolicySnapshot(null);
    setPolicyLoading(true);
    setPolicyError('');

    Promise.allSettled([
      getPrecisionMovePolicyResponse({ signal: controller.signal }),
      targetHwId ? getFleetNodeEnvResponse(targetHwId, { signal: controller.signal }) : Promise.resolve(null),
    ])
      .then(([policyResult, nodeResult]) => {
        if (cancelled) {
          return;
        }

        const payload = policyResult.status === 'fulfilled'
          ? (policyResult.value?.data?.policy || policyResult.value?.data || null)
          : null;
        if (!payload) {
          setPolicySnapshot(null);
          setPolicyError('Runtime defaults unavailable. Dispatch still uses backend policy.');
          return;
        }
        if (targetHwId && nodeResult.status === 'fulfilled') {
          const native = applyNativePolicy(payload, nodeResult.value?.data, targetHwId);
          setPolicySnapshot({ targetHwId, policy: native.policy });
          setPolicyError(native.verified ? '' : 'Aircraft policy is unavailable; showing station defaults.');
        } else {
          setPolicySnapshot({ targetHwId, policy: payload });
          setPolicyError(targetHwId ? 'Aircraft policy is unavailable; showing station defaults.' : '');
        }
      })
      .finally(() => {
        if (!cancelled) {
          setPolicyLoading(false);
        }
      });

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [isOpen, targetHwId, initialMode]);

  useEffect(() => {
    if (!isOpen) {
      return undefined;
    }

    const handleKeyDown = (event) => {
      if (event.key === 'Escape' && !submitting) {
        onClose();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, onClose, submitting]);

  const frameConfig = FRAME_LABELS[formState.frame] || FRAME_LABELS.body;

  const validation = useMemo(
    () => buildPrecisionMoveResult(formState, frameConfig),
    [formState, frameConfig],
  );

  const buildDetailRows = useCallback((sourceState, preview, sourceFrameConfig = frameConfig) => {
    if (!preview) {
      return [];
    }

    const { primary, secondary, vertical, yawMode, yawDegrees, speedMps } = preview;
    const runtimeDefaults = policy?.defaults || {};
    const movementSummary = [
      formatSignedDistance(primary, sourceFrameConfig.translationKeys[0], sourceFrameConfig.translationKeys[0] === 'forward' ? 'back' : 'south'),
      formatSignedDistance(secondary, sourceFrameConfig.translationKeys[1], sourceFrameConfig.translationKeys[1] === 'right' ? 'left' : 'west'),
      formatSignedDistance(vertical, 'up', 'down'),
    ];

    const yawSummary = yawMode === 'hold_current'
      ? 'Keep current heading'
      : yawMode === 'relative_delta'
        ? `Yaw delta ${Number(yawDegrees || 0)}°`
        : `Absolute heading ${Number(yawDegrees || 0)}°`;

    const rows = [
      { label: 'Frame', value: sourceFrameConfig.label || sourceState.frame.toUpperCase() },
      { label: 'Translation', value: movementSummary.join(' · ') },
      { label: 'Yaw', value: yawSummary },
      {
        label: 'Speed',
        value: speedMps === null
          ? formatRuntimeValue(runtimeDefaults.speed_m_s, 'm/s')
          : `${speedMps} m/s`,
      },
    ];

    const tuningWasOverridden = [
      sourceState.positionToleranceM,
      sourceState.yawToleranceDeg,
      sourceState.settleTimeSec,
      sourceState.timeoutSec,
    ].some((value) => value !== '');

    if (tuningWasOverridden) {
      rows.push({
        label: 'Tuning',
        value: [
          sourceState.positionToleranceM === ''
            ? formatRuntimeValue(runtimeDefaults.position_tolerance_m, 'm')
            : `${Number(sourceState.positionToleranceM)} m`,
          sourceState.yawToleranceDeg === ''
            ? formatRuntimeValue(runtimeDefaults.yaw_tolerance_deg, 'deg')
            : `${Number(sourceState.yawToleranceDeg)}°`,
          sourceState.settleTimeSec === ''
            ? formatRuntimeValue(runtimeDefaults.settle_time_sec, 's')
            : `${Number(sourceState.settleTimeSec)} s`,
          sourceState.timeoutSec === ''
            ? formatRuntimeValue(runtimeDefaults.timeout_sec, 's')
            : `${Number(sourceState.timeoutSec)} s`,
        ].join(' · '),
      });
    }

    return rows;
  }, [frameConfig, policy?.defaults]);

  const detailRows = useMemo(
    () => buildDetailRows(formState, validation.preview),
    [buildDetailRows, formState, validation.preview],
  );

  const runtimeDefaultsSummary = useMemo(() => {
    const defaults = policy?.defaults;
    const limits = policy?.limits;
    if (!defaults || !limits) {
      return null;
    }

    return [
      { label: 'Default speed', value: `${defaults.speed_m_s} m/s` },
      { label: 'Position tol', value: `${defaults.position_tolerance_m} m` },
      { label: 'Yaw tol', value: `${defaults.yaw_tolerance_deg}°` },
      { label: 'Settle', value: `${defaults.settle_time_sec} s` },
      { label: 'Timeout', value: `${defaults.timeout_sec} s` },
      { label: 'Max move', value: `${limits.max_translation_m} m` },
    ];
  }, [policy]);

  const handleFieldChange = (field) => (event) => {
    setFormState((current) => ({
      ...current,
      [field]: event.target.value,
    }));
  };

  const adjustAxis = (field, delta) => {
    setFormState((current) => {
      const nextValue = parseSignedNumber(current[field]);
      const safeCurrentValue = Number.isNaN(nextValue) ? 0 : nextValue;
      return {
        ...current,
        [field]: formatAxisValue(safeCurrentValue + delta),
      };
    });
  };

  const adjustYawDelta = (delta) => {
    setFormState((current) => {
      const nextValue = parseSignedNumber(current.yawDegrees);
      const safeCurrentValue = Number.isNaN(nextValue) ? 0 : nextValue;
      return {
        ...current,
        yawMode: 'relative_delta',
        yawDegrees: formatAxisValue(safeCurrentValue + delta),
      };
    });
  };

  const resetQuickMove = () => {
    setFormState((current) => ({
      ...current,
      axisPrimary: '0',
      axisSecondary: '0',
      axisVertical: '0',
      yawMode: 'hold_current',
      yawDegrees: '',
    }));
  };

  const dispatchPrecisionMove = async (payload, detailPayload, options = {}) => onSubmit({
    mission_type: DRONE_ACTION_TYPES.PRECISION_MOVE,
    trigger_time: 0,
    precision_move: policy?.source === 'aircraft' ? { ...policy.defaults, ...payload } : payload,
    uiMeta: {
      operatorLabel: DRONE_ACTION_NAMES[DRONE_ACTION_TYPES.PRECISION_MOVE],
      confirmationMessage: `Precision Move → ${targetLabel}. Dispatch now?`,
      triggerSummary: detailPayload?.triggerSummary || 'Immediate local offboard move on acceptance',
      details: detailPayload?.details || detailRows,
    },
  }, options);

  const buildQuickStepState = ({
    primary = 0,
    secondary = 0,
    vertical = 0,
    yawMode = 'hold_current',
    yawDegrees = '',
  }) => ({
    ...formState,
    axisPrimary: formatAxisValue(primary),
    axisSecondary: formatAxisValue(secondary),
    axisVertical: formatAxisValue(vertical),
    yawMode,
    yawDegrees: yawMode === 'hold_current' ? '' : formatAxisValue(yawDegrees),
  });

  const dispatchLiveJog = async (stepConfig) => {
    const quickState = buildQuickStepState(stepConfig);
    const quickValidation = buildPrecisionMoveResult(quickState, frameConfig);
    if (!quickValidation.payload) {
      return false;
    }

    const quickDetails = buildDetailRows(quickState, quickValidation.preview, frameConfig);
    return dispatchPrecisionMove(
      quickValidation.payload,
      {
        triggerSummary: 'Immediate single-step jog on acceptance',
        details: quickDetails,
      },
      { closeOnSuccess: false },
    );
  };

  const handleSubmit = async () => {
    if (!validation.payload) {
      return;
    }

    await dispatchPrecisionMove(validation.payload, {
      triggerSummary: 'Immediate local offboard move on acceptance',
      details: detailRows,
    });
  };

  const handleSubmitHold = async () => {
    await onSubmitHold({
      mission_type: DRONE_ACTION_TYPES.HOLD,
      trigger_time: 0,
      uiMeta: {
        operatorLabel: DRONE_ACTION_NAMES[DRONE_ACTION_TYPES.HOLD],
        confirmationMessage: `Hold → ${targetLabel}. Dispatch now?`,
        triggerSummary: 'Immediate override on acceptance',
        details: [
          {
            label: 'Purpose',
            value: 'Interrupt current movement and hand the targeted drones to Hold immediately.',
          },
          {
            label: 'Execution policy',
            value: getActionExecutionPolicy({ actionKey: 'HOLD', isImmediate: true }),
          },
        ],
      },
    }, { closeOnSuccess: false });
  };

  if (!isOpen) return null;

  const live = interactionMode === 'live_jog';
  const translationStep = (field, axis, delta) => live ? dispatchLiveJog({ [axis]: delta }) : adjustAxis(field, delta);
  const rotateStep = delta => live
    ? dispatchLiveJog({ yawMode: 'relative_delta', yawDegrees: delta })
    : adjustYawDelta(delta);
  const staged = [
    ['axisPrimary', frameConfig.directions.forward, frameConfig.directions.back],
    ['axisSecondary', frameConfig.directions.right, frameConfig.directions.left],
    ['axisVertical', 'Up', 'Down'],
  ].map(([field, positive, negative]) => {
    const value = Number(formState[field]);
    return value ? `${value > 0 ? positive : negative} ${Math.abs(value)} m` : '';
  }).filter(Boolean);
  if (formState.yawMode !== 'hold_current') staged.push(`${formState.yawMode === 'absolute_heading' ? 'Heading' : 'Turn'} ${formState.yawDegrees || 0}°`);

  const status = jog && <><JogStatus action={jog.move} /><JogStatus action={jog.hold} /></>;
  const floating = jog && (initialMode === 'live_jog' || live);
  const Dialog = floating ? JogPanel : ConfirmDialog;
  const moveBlocked = Boolean(submitting || jog?.move.pending || jog?.hold.pending || (jog && !jog.move.enabled));
  const padDisabled = submitting || (live && moveBlocked);
  return <Dialog targetLabel={targetLabel} status={status} open size="wide" appearance="console" title="Precision Move"
    headerAction={<>{onHoldAll && <ActionButton pendingLabel="Sending Hold…" className="operator-button" type="button" onClick={onHoldAll}>Hold all</ActionButton>}
    <ActionButton pendingLabel="Sending Hold…" className="operator-button jog-hold" type="button" disabled={jog ? jog.hold.pending || !jog.hold.enabled : !onHoldAll && submitting} onClick={handleSubmitHold} aria-label="Dispatch Hold">
      <FaHandPaper aria-hidden="true" /> Hold
    </ActionButton></>}
    cancelLabel={live ? 'Close' : 'Cancel'} onCancel={onClose} onConfirm={live ? undefined : handleSubmit}
    confirmLabel="Send move" confirmDisabled={!validation.payload || moveBlocked} busy={submitting}
    message={<div className="precision-jog">
      {feedback && <p role="alert">{feedback}</p>}
      <div className="jog-target">
        <TbDrone aria-hidden="true" />
        {!floating && <strong>{targetLabel}</strong>}
        {targetDescriptor && <small>{targetDescriptor}</small>}
        {live && Number.isFinite(displacementM) && <span className="jog-displacement"
          title="Horizontal distance from the position at the last move request. Includes drift.">
          {jog?.move.pending && displacementM < 0.05
            ? 'Waiting for movement' : `Horizontal change · ${displacementM.toFixed(1)} m`}</span>}
        {!scopeLocked && <button type="button" className="operator-button" disabled={submitting} onClick={onEditTargetScope}>Edit scope</button>}
      </div>
      {!floating && status}
      <div className="jog-setup">
        <fieldset className="jog-mode" aria-label="Control mode">
          {CONTROL_MODE_OPTIONS.map(([value, label]) => <label key={value}>
            <input type="radio" name={modeName} checked={value === interactionMode} disabled={submitting} onChange={() => setInteractionMode(value)} />
            <span>{label}</span>
          </label>)}
        </fieldset>
        <label className="jog-frame">Reference frame
          <select value={formState.frame} onChange={handleFieldChange('frame')} disabled={submitting}>
            {Object.entries(FRAME_LABELS).map(([value, item]) => <option key={value} value={value}>{item.label}</option>)}
          </select>
        </label>
      </div>
      {live && <p className="jog-live-notice">{moveBlocked
        ? 'Edit the next step. Nothing is queued.' : 'Each tap sends one move.'}</p>}
      <div className="jog-deck">
        <div className="jog-plane">
          <JogStep label="Move step" unit="m" options={MOVE_STEP_OPTIONS} value={moveStep} onChange={setMoveStep} disabled={submitting} />
          <div className="jog-pad" role="group" aria-label="Horizontal movement">
            {DIRECTION_BUTTONS.map(([direction, field, axis, sign, Icon]) =>
              <JogDirection key={direction} Icon={Icon} label={frameConfig.directions[direction]}
                mark={formState.frame === 'ned' ? frameConfig.directions[direction].charAt(0) : undefined}
                step={quickMoveStepM} unit="m" className={`jog-${direction}`} disabled={padDisabled}
                onClick={() => translationStep(field, axis, sign * quickMoveStepM)} />)}
            <div className="jog-center" aria-hidden="true">{formState.frame === 'body' ? <TbDrone /> : <FaCompass />}</div>
          </div>
        </div>
        <div className="jog-rails">
          <div className="jog-rail" role="group" aria-label="Vertical movement">
            <span>Height</span>
            <JogDirection Icon={FaArrowUp} label="Up" unit="m" step={quickMoveStepM} disabled={padDisabled}
              onClick={() => translationStep('axisVertical', 'vertical', quickMoveStepM)} />
            <JogDirection Icon={FaArrowDown} label="Down" unit="m" step={quickMoveStepM} disabled={padDisabled}
              onClick={() => translationStep('axisVertical', 'vertical', -quickMoveStepM)} />
          </div>
          <div className="jog-rail" role="group" aria-label="Heading">
            <JogStep label="Turn step" unit="°" options={YAW_STEP_OPTIONS} value={yawStep} onChange={setYawStep} disabled={submitting} />
            <JogDirection Icon={FaUndo} label="Yaw left" unit="°" step={quickYawStepDeg} disabled={padDisabled} onClick={() => rotateStep(-quickYawStepDeg)} />
            <JogDirection Icon={FaRedo} label="Yaw right" unit="°" step={quickYawStepDeg} disabled={padDisabled} onClick={() => rotateStep(quickYawStepDeg)} />
          </div>
        </div>
      </div>
      {!live && <div className="jog-readout">
        <output aria-label="Staged move">{staged.length ? staged.join(' · ') : 'No move staged'}</output>
        {staged.length > 0 && <button className="operator-button" type="button" disabled={submitting} onClick={resetQuickMove}>Reset</button>}
      </div>}
      {liveMonitor && <div className="jog-status" role="status" aria-label="Move status"><strong>{liveMonitor.progress?.label || 'Command update'}</strong>
        <span>{liveMonitor.acks?.accepted ?? 0}/{liveMonitor.acks?.expected ?? 0} accepted</span></div>}
      {!live && validation.error && <p className="precision-move-dialog__error" role="alert">{validation.error}</p>}
        <details className="precision-move-dialog__advanced">
          <summary>Manual values</summary>
          <div className="precision-move-dialog__grid">
            <label>
              <span>{frameConfig.primary}</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.1"
                value={formState.axisPrimary}
                onChange={handleFieldChange('axisPrimary')}
                disabled={submitting}
              />
            </label>
            <label>
              <span>{frameConfig.secondary}</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.1"
                value={formState.axisSecondary}
                onChange={handleFieldChange('axisSecondary')}
                disabled={submitting}
              />
            </label>
            <label>
              <span>{frameConfig.vertical}</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.1"
                value={formState.axisVertical}
                onChange={handleFieldChange('axisVertical')}
                disabled={submitting}
              />
            </label>
            <label>
              <span>Approach speed (m/s)</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.1"
                min="0.1"
                placeholder={policy?.defaults?.speed_m_s ? String(policy.defaults.speed_m_s) : 'Runtime default'}
                value={formState.speedMps}
                onChange={handleFieldChange('speedMps')}
                disabled={submitting}
              />
            </label>
          </div>

          <section className="precision-move-dialog__subsection">
            <h4>Yaw</h4>
            <div className="precision-move-dialog__toggle-group precision-move-dialog__toggle-group--compact" role="group" aria-label="Yaw mode">
              {YAW_MODE_OPTIONS.map((option) => (
                <button
                  key={option.value}
                  type="button"
                  className={formState.yawMode === option.value ? 'is-active' : ''}
                  onClick={() => setFormState((current) => ({ ...current, yawMode: option.value }))}
                  disabled={submitting}
                >
                  <strong>{option.label}</strong>
                </button>
              ))}
            </div>
            {formState.yawMode !== 'hold_current' && (
              <label className="precision-move-dialog__single-field">
                <span>{formState.yawMode === 'relative_delta' ? 'Yaw delta (deg)' : 'Heading (deg)'}</span>
                <input
                  type="number"
                  inputMode="decimal"
                  step="1"
                  value={formState.yawDegrees}
                  onChange={handleFieldChange('yawDegrees')}
                  disabled={submitting}
                />
              </label>
            )}
          </section>
        </details>

        <details className="precision-move-dialog__advanced">
          <summary>Tuning</summary>
          {policyLoading && (
            <p className="precision-move-dialog__hint">Loading runtime defaults…</p>
          )}
          {policyError && (
            <p className="precision-move-dialog__hint">{policyError}</p>
          )}
          {policy?.source === 'aircraft' && (
            <p className="precision-move-dialog__hint">Aircraft policy verified</p>
          )}
          {runtimeDefaultsSummary && (
            <div className="precision-move-dialog__defaults-grid" aria-label="Runtime defaults">
              {runtimeDefaultsSummary.map((item) => (
                <div key={item.label} className="precision-move-dialog__default-item">
                  <span>{item.label}</span>
                  <strong>{item.value}</strong>
                </div>
              ))}
            </div>
          )}
          <div className="precision-move-dialog__grid">
            <label>
              <span>Position tolerance (m)</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.01"
                min="0.01"
                placeholder={policy?.defaults?.position_tolerance_m ? String(policy.defaults.position_tolerance_m) : 'Runtime default'}
                value={formState.positionToleranceM}
                onChange={handleFieldChange('positionToleranceM')}
                disabled={submitting}
              />
            </label>
            <label>
              <span>Yaw tolerance (deg)</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.5"
                min="0.1"
                placeholder={policy?.defaults?.yaw_tolerance_deg ? String(policy.defaults.yaw_tolerance_deg) : 'Runtime default'}
                value={formState.yawToleranceDeg}
                onChange={handleFieldChange('yawToleranceDeg')}
                disabled={submitting}
              />
            </label>
            <label>
              <span>Settle time (s)</span>
              <input
                type="number"
                inputMode="decimal"
                step="0.1"
                min="0.1"
                placeholder={policy?.defaults?.settle_time_sec ? String(policy.defaults.settle_time_sec) : 'Runtime default'}
                value={formState.settleTimeSec}
                onChange={handleFieldChange('settleTimeSec')}
                disabled={submitting}
              />
            </label>
            <label>
              <span>Timeout (s)</span>
              <input
                type="number"
                inputMode="decimal"
                step="1"
                min="1"
                placeholder={policy?.defaults?.timeout_sec ? String(policy.defaults.timeout_sec) : 'Runtime default'}
                value={formState.timeoutSec}
                onChange={handleFieldChange('timeoutSec')}
                disabled={submitting}
              />
            </label>
          </div>
        </details>

    </div>} />;
};

PrecisionMoveDialog.propTypes = {
  initialMode: PropTypes.oneOf(['planned', 'live_jog']),
  isOpen: PropTypes.bool.isRequired,
  targetLabel: PropTypes.string.isRequired,
  targetDescriptor: PropTypes.string.isRequired,
  targetHwId: PropTypes.string,
  targetCount: PropTypes.number.isRequired,
  displacementM: PropTypes.number,
  jog: PropTypes.shape({ move: PropTypes.object.isRequired, hold: PropTypes.object.isRequired }),
  liveMonitor: PropTypes.shape({
    commandLabel: PropTypes.string,
    isTerminal: PropTypes.bool,
    acks: PropTypes.shape({
      accepted: PropTypes.number,
      expected: PropTypes.number,
    }),
    progress: PropTypes.shape({
      label: PropTypes.string,
      message: PropTypes.string,
      stage: PropTypes.string,
      active: PropTypes.number,
      completed: PropTypes.number,
    }),
  }),
  submitting: PropTypes.bool,
  scopeLocked: PropTypes.bool,
  onHoldAll: PropTypes.func,
  feedback: PropTypes.string,
  onClose: PropTypes.func.isRequired,
  onEditTargetScope: PropTypes.func.isRequired,
  onSubmit: PropTypes.func.isRequired,
  onSubmitHold: PropTypes.func.isRequired,
};

export default PrecisionMoveDialog;
