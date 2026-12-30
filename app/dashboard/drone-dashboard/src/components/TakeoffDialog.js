import useBriefLossGrace from '../hooks/useBriefLossGrace';
import InfoHint from './InfoHint';
import { aircraftName } from '../utilities/aircraftName';
import { ActionButton } from './ui/ActionButton';
import { FaRulerVertical } from 'react-icons/fa';
import { heightStatusById, summarizeHeightReadings } from './SwarmHeightAdvisory';
import { FaCheck, FaHourglassHalf, FaLayerGroup, FaRedo, FaRegClock, FaStopCircle, FaTimes, FaArrowUp } from 'react-icons/fa';
import { Px4ArmingDetails, Px4ArmingReportButton, usePx4Fleet } from './ui/Px4ArmingStatus';
import { px4ArmingVerdict } from '../utilities/px4Arming';
import { getBatteryPresentation } from '../utilities/batteryPresentation';
import { BatteryGauge } from '../features/fleet-overview/FleetStatusInstruments';
import { FlightTimingContext } from '../contexts/FlightTimingContext';
import React, { useContext, useId, useRef, useState } from 'react';
import { ConfirmDialog } from './ui';
import AircraftChoiceRow from './ui/AircraftChoiceRow';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { getBackendURL } from '../config/apiConfig';
import { createCommandIdempotencyKey } from '../services/droneApiService';
import { useTakeoffOperation } from '../hooks/useTakeoffOperation';
import { GROUND_OBSERVATION_MAX_AGE_MS } from './TakeoffProgress';
export { GROUND_OBSERVATION_MAX_AGE_MS };

const INITIAL_GROUND_WAIT_MS = 2000;

const GROUND_STATUS = {
  ready: ['Ground confirmed', FaCheck],
  blocked: ['Blocked', FaStopCircle],
  checking: ['Checking', FaHourglassHalf],
  unavailable: ['Ground state unavailable', FaRegClock],
};
export default function TakeoffDialog(props) {
  if (!props.open || !props.command) return null;
  const { command, operation } = props;
  const Review = operation ? TakeoffReview : StandaloneTakeoff;
  return <Review key={command.idempotency_key || command.uiMeta?.reviewKey || 'takeoff-review'} {...props} />;
}

function StandaloneTakeoff(props) {
  const { command, aircraft = [], onClose } = props;
  const { commandMonitors } = useCommandActivity();
  const roster = command.target_drone_ids.map(String).sort();
  const contextKey = 'mds-takeoff:' + getBackendURL() + ':' + roster.join(',');
  const operation = useTakeoffOperation({ contextKey, commandMonitors, members: aircraft, standalone: true, roster });
  if (operation.progress) return <aside className="takeoff-progress-panel" aria-label="Takeoff">
    {operation.progress}
    <button type="button" className="operator-button operator-button--ghost" onClick={onClose}>Close</button>
  </aside>;
  return <TakeoffReview {...props} operation={operation} />;
}

function TakeoffReview({ command, aircraft = [], heightAdvisory, advisoryReceivedAtMs,
  beforeSubmit, onAccepted, onSubmitted, onClose, operation, reviewOption, onTargetsChange }) {
  const [roster] = useState(() => command.target_drone_ids.map(String));
  const [intent] = useState(() => operation.failure
    ? { ...operation.payload, idempotency_key: createCommandIdempotencyKey() }
    : { ...command, target_drone_ids: roster, idempotency_key: command.idempotency_key || createCommandIdempotencyKey() });
  const [height, setHeight] = useState(intent.takeoff_altitude ?? 10);
  const [targets, setTargets] = useState(() => intent.target_drone_ids.map(String));
  const defaults = useContext(FlightTimingContext);
  const initialMode = intent.takeoff_mode || defaults?.takeoff_timing || 'coordinated';
  const [waitForAll, setWaitForAll] = useState(initialMode !== 'independent');
  const [timing, setTiming] = useState(initialMode === 'coordinated' ? 'coordinated' : 'best_effort');
  const fleet = usePx4Fleet();
  const [openedAt] = useState(Date.now);
  const [reportAircraft, setReportAircraft] = useState(null);
  const reportPanelId = useId();
  const submitLock = useRef(false);
  const launchModeId = useId();
  const multiple = targets.length > 1;
  const coordinated = multiple && waitForAll;
  const validHeight = String(height).trim() !== '' && Number.isFinite(Number(height)) && Number(height) > 0;
  const heights = heightStatusById(summarizeHeightReadings(heightAdvisory, targets, fleet.now, advisoryReceivedAtMs));
  const rows = roster.map((id) => {
    const selected = targets.includes(id);
    const native = fleet.rows[id];
    const member = aircraft.find((row) => String(row.hw_id ?? row.hw_ID) === id);
    const name = aircraftName(member || { hw_id: id }, aircraft);
    const elapsed = Math.max(0, fleet.now - (fleet.receivedAt ?? fleet.now));
    const observed = native?.telemetry_available === true;
    const currentHeartbeat = observed && Number.isFinite(native.heartbeat_age_ms)
      && native.heartbeat_age_ms + elapsed < GROUND_OBSERVATION_MAX_AGE_MS;
    const currentLandedState = observed && Number.isFinite(native.landed_state_age_ms)
      && native.landed_state_age_ms + elapsed < GROUND_OBSERVATION_MAX_AGE_MS;
    const currentGround = currentHeartbeat && native.is_armed === false && currentLandedState && native.landed_state === 1;
    const unsafeState = (currentHeartbeat && native.is_armed === true)
      || (currentLandedState && [2, 3, 4].includes(native.landed_state));
    // Only command-bound preparation can confirm capability for this launch.
    const checkSupport = coordinated && native?.coordinated_takeoff_supported === false;
    const pending = fleet.loading && fleet.now - openedAt < INITIAL_GROUND_WAIT_MS;
    const status = unsafeState ? 'blocked' : currentGround ? 'ready' : pending ? 'checking' : 'unavailable';
    const battery = getBatteryPresentation(native || {});
    const batteryCurrent = observed && battery.ageMs != null && battery.ageMs >= 0 && battery.ageMs + elapsed < 5000;
    return { id, name, selected, status, battery, batteryCurrent,
      reason: unsafeState ? 'Aircraft must be disarmed and on the ground' : checkSupport ? 'Coordinated support unconfirmed' : null,
      px4Report: px4ArmingVerdict(native, fleet.now, true) };
  });
  const { value: displayRows } = useBriefLossGrace(rows,
    rows.some(row => ['unavailable', 'checking'].includes(row.status)) && !rows.some(row => row.status === 'blocked'),
    JSON.stringify([roster, targets, waitForAll, timing]));
  const selectedRows = rows.filter(row => row.selected);
  // Missing/stale observations are not negative native evidence. Submit this
  // exact intent to the shared command preparation owner; it performs the live
  // ground/arming checks and reports progress without a second operator click.
  const ready = targets.length > 0 && !selectedRows.some(row => row.status === 'blocked');
  const selectTargets = next => {
    const selected = roster.filter(id => next.includes(id));
    if (selected.join(',') !== targets.join(',')) onTargetsChange?.();
    setTargets(selected);
  };
  const submit = () => {
    if (!ready || !validHeight || submitLock.current) return;
    submitLock.current = true;
    const payload = { ...intent, target_drone_ids: [...targets], takeoff_altitude: Number(height),
      uiMeta: { ...intent.uiMeta, targetLabel: targets.length + ' aircraft',
        targetDescriptor: targets.map(id => rows.find(row => row.id === id).name).join(', ') } };
    delete payload.takeoff_mode;
    if (multiple) payload.takeoff_mode = waitForAll ? timing : 'independent';
    operation.request(payload, { beforeSubmit, onSubmitted, accepted: onAccepted });
  };

  return <ConfirmDialog open appearance="console" title="Takeoff"
    confirmLabel={'Arm & take off · ' + targets.length + ' aircraft'}
    confirmDisabled={!ready || !validHeight} cancelLabel="Cancel" onCancel={onClose} onConfirm={submit}
    message={<div className="takeoff-review">
      <div className="takeoff-review__settings">
        <label className="takeoff-review__height"><span><FaArrowUp aria-hidden="true" /> Takeoff height</span> <span><input aria-label="Takeoff height" type="number" min="0.1" step="1"
          value={height} onChange={(event) => setHeight(event.target.value)} /> m</span></label>
        {!validHeight && <p role="alert">Enter a positive height.</p>}
        <fieldset className="takeoff-review__launch" aria-describedby={`${launchModeId}-help`}>
          <legend>Launch mode</legend>
          {multiple ? <>
            <div className="takeoff-review__modes">
              <label><input type="radio" name={launchModeId} checked={waitForAll}
                onChange={() => setWaitForAll(true)} /><FaLayerGroup aria-hidden="true" /> All armed first</label>
              <label><input type="radio" name={launchModeId} checked={!waitForAll}
                onChange={() => setWaitForAll(false)} /><FaArrowUp aria-hidden="true" /> Independent</label>
            </div>
            {waitForAll && <label className="takeoff-review__timing">Takeoff timing
              <select value={timing} onChange={event => setTiming(event.target.value)}>
                <option value="best_effort">Best effort</option>
                <option value="coordinated">Strict</option>
              </select>
            </label>}
            <p id={`${launchModeId}-help`}>{!waitForAll ? 'Aircraft launch without waiting for one another to arm.'
              : timing === 'best_effort' ? 'Wait for all to arm. Liftoff times may vary.'
              : 'Wait for all to arm. Cancel if clocks disagree.'}</p>
          </> : <p id={`${launchModeId}-help`}>{targets.length ? 'Single aircraft' : 'Select aircraft'}</p>}
        </fieldset>
      </div>
      <div className="takeoff-review__selection">
        <strong aria-live="polite">Aircraft <small>{targets.length} of {roster.length}</small></strong>
        <ActionButton phase={fleet.loading ? 'checking' : 'idle'} className="takeoff-review__recheck" onClick={fleet.refresh}>
          <FaRedo aria-hidden="true" /> Recheck
        </ActionButton>
        {roster.length > 1 && <div className="takeoff-review__bulk">
          <button type="button" disabled={targets.length === roster.length} onClick={() => selectTargets(roster)}><FaCheck aria-hidden="true" /> Select all</button>
          <button type="button" disabled={!targets.length} onClick={() => selectTargets([])}><FaTimes aria-hidden="true" /> Clear</button>
        </div>}
      </div>
      <ul className="takeoff-review__aircraft" aria-label="Takeoff aircraft">
        {displayRows.map((displayRow) => {
          const rawRow = rows.find(current => current.id === displayRow.id);
          const row = { ...displayRow, selected: rawRow.selected, px4Report: rawRow.px4Report };
          const status = row.selected ? row.status : 'excluded';
          const [groundLabel, GroundIcon] = GROUND_STATUS[row.status];
          const reading = heights[row.id];
          const reportOpen = row.selected && reportAircraft === row.id;
          return <li key={row.id} className={`takeoff-review__aircraft--${status}`}>
            <AircraftChoiceRow id={row.id} name={row.name} detail={row.name.includes(`H${row.id}`) ? '' : `H${row.id}`} checked={row.selected}
              className="takeoff-review__member"
              onChange={include => selectTargets(include ? [...targets, row.id] : targets.filter(id => id !== row.id))} />
            <div className="takeoff-review__row-status">
              {row.selected ? <div className="takeoff-observations">
                <InfoHint hoverable label={`${row.name} battery: ${row.battery.detailText}`} content={`${row.battery.detailText}${row.batteryCurrent ? '' : ' · last reported'} · ${row.battery.help}`}
                  icon={<BatteryGauge battery={row.battery} />} />
                <InfoHint hoverable label={`${row.name} · ${groundLabel}`} content={groundLabel}
                  className={`ground-${row.status}`} icon={<GroundIcon aria-hidden="true" />} />
                {reading && <InfoHint hoverable label={reading.ariaLabel} content={reading.ariaLabel}
                  className={`height-${reading.tone}`} icon={<><FaRulerVertical aria-hidden="true" />{reading.symbol}</>} />}
              </div> : <small>Not included</small>}
              {row.selected && row.reason && <small>{row.reason}</small>}
              {row.selected && row.battery.tone === 'danger' && <small>Battery: {row.battery.label}{row.batteryCurrent ? '' : ' · last reported'}</small>}
            </div>
            {row.selected && <Px4ArmingReportButton hwId={row.id} name={row.name} verdict={row.px4Report}
              observation={fleet.rows[row.id] || null} takeoff
              expanded={reportOpen} controls={reportPanelId}
              onClick={() => setReportAircraft(reportOpen ? null : row.id)} />}
            {reportOpen && <section id={reportPanelId} aria-label={`PX4 report for ${row.name}`} className="takeoff-review__report">
              <Px4ArmingDetails hwId={row.id} verdict={row.px4Report} observation={fleet.rows[row.id] || null}
                takeoff refresh={fleet.refresh} />
            </section>}
          </li>;
        })}
      </ul>

      {reviewOption}
      {operation.failure && <p role="alert">{operation.failure}</p>}
    </div>} />;
}
