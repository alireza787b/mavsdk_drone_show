import { ActionButton } from './ActionButton';
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { FaCheckCircle, FaChevronRight, FaClipboardList, FaRegClock, FaRedo, FaStopCircle } from 'react-icons/fa';
import { useObservationResource } from '../../contexts/ObservationContext';
import { normalizeTelemetryResponse } from '../../constants/fieldMappings';
import { unwrapFleetTelemetryPayload, fetchGcsResource } from '../../services/gcsApiService';
import useObservationClock from '../../hooks/useObservationClock';
import useBriefLossGrace from '../../hooks/useBriefLossGrace';
import { px4ArmingVerdict } from '../../utilities/px4Arming';
import { getDroneReferenceNowMs } from '../../utilities/droneRuntimeStatus';
import '../../styles/Px4ArmingStatus.css';

export function usePx4Fleet(enabled = true) {
  const resource = useObservationResource(enabled ? 'telemetry' : null, '', true);
  const now = useObservationClock();
  const rows = useMemo(() => normalizeTelemetryResponse(unwrapFleetTelemetryPayload(resource.response?.data || {}), {
    receivedAtMs: resource.receivedAtMs,
    serverNowMs: resource.response?.headers?.['x-mds-server-time'] ?? resource.response?.data?.timestamp,
  }), [resource.response, resource.receivedAtMs]);
  return { rows, now, loading: resource.loading, receivedAt: resource.receivedAtMs, refresh: resource.refresh };
}

export function useCurrentPx4Verdict(verdict) {
  const [, expire] = useState(0);
  const deadline = verdict?.local_deadline_ms;
  useEffect(() => {
    if (!Number.isFinite(deadline) || deadline <= performance.now()) return undefined;
    const timer = setTimeout(() => expire(value => value + 1), Math.ceil(deadline - performance.now()));
    return () => clearTimeout(timer);
  }, [deadline]);
  return Number.isFinite(deadline) && deadline <= performance.now() ? null : verdict;
}

export function usePx4Presentation(report, observation, hwId, takeoff = false) {
  const live = observation?.telemetry_available !== false;
  const current = useCurrentPx4Verdict(report);
  const source = takeoff ? observation?.px4_takeoff_arming_report : observation?.px4_arming_report;
  const confirmedOtherState = live && (observation?.is_armed === true || [2, 3, 4].includes(observation?.landed_state));
  const priorScope = useRef(null);
  const prior = priorScope.current?.hwId === hwId ? priorScope.current : null;
  const knownMode = !takeoff && live && Number.isInteger(observation?.flight_mode) ? observation.flight_mode : null;
  const mode = knownMode ?? prior?.mode;
  const nodeId = observation?.node_uuid ?? prior?.nodeId;
  const bootId = observation?.node_boot_status?.boot_id ?? prior?.bootId;
  const ip = observation?.ip ?? prior?.ip;
  useEffect(() => { priorScope.current = { hwId, mode, nodeId, bootId, ip }; }, [hwId, mode, nodeId, bootId, ip]);
  const missing = observation !== undefined && !current && !confirmedOtherState && (!live || !source);
  const { value, retained } = useBriefLossGrace(observation, missing, JSON.stringify([hwId, takeoff, mode, nodeId, bootId, ip]));
  const cachedReport = retained ? px4ArmingVerdict(value, Date.now(), takeoff) : null;
  const cached = useCurrentPx4Verdict(cachedReport && !Number.isFinite(cachedReport.local_deadline_ms)
    ? { ...cachedReport, local_deadline_ms: performance.now() + cachedReport.expires_at_gcs_ms - getDroneReferenceNowMs(value) }
    : cachedReport);
  return { verdict: current || cached, retained: Boolean(cached) };
}

function ArmingGlyph({ verdict, retained = false }) {
  const Icon = verdict?.can_arm ? FaCheckCircle : FaStopCircle;
  const label = verdict && `${retained ? 'Last reported · ' : ''}${verdict.label} · ${verdict.mode}`;
  return <span className="px4-arming-slot">
    {verdict && <span className={`px4-arming-badge is-${retained ? 'last-reported' : verdict.can_arm ? 'allowed' : 'blocked'}`}
      role="img" title={label} aria-label={label}><Icon aria-hidden="true" /></span>}
  </span>;
}

export function Px4ArmingBadge({ verdict }) {
  return <ArmingGlyph verdict={useCurrentPx4Verdict(verdict)} />;
}

function RecheckPx4({ refresh }) {
  return <ActionButton iconOnly pendingLabel="Rechecking PX4 report" type="button" className="operator-button operator-button--ghost px4-arming-recheck"
    aria-label="Recheck PX4 report" title="Recheck PX4 report" onClick={refresh}>
    <FaRedo aria-hidden="true" />
  </ActionButton>;
}

export function Px4ArmingDetails({ hwId, verdict: report, observation, takeoff, refresh }) {
  const { verdict, retained } = usePx4Presentation(report, observation, hwId, takeoff);
  const [details, setDetails] = useState(null);
  const [recheck, setRecheck] = useState(0);
  const revision = retained ? null : verdict?.revision;
  const mode = retained ? null : verdict?.mode;
  const [unavailable, setUnavailable] = useState(null);
  const [detailRetry, setDetailRetry] = useState(0);
  const bootId = observation?.node_boot_status?.boot_id ?? observation?.boot_id;
  const requestKey = JSON.stringify([hwId, bootId, mode, revision, recheck]);
  const saved = details?.hwId === hwId && details.bootId === bootId ? details : null;
  const isCurrent = Boolean(saved && saved.revision === revision && saved.mode === mode && saved.recheck === recheck);
  const retryKey = useRef(null);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  // A refresh may race cache expiry. Recheck the shared source once, without
  // polling arming data for aircraft that are already flying.
  const retryScope = JSON.stringify([hwId, takeoff, recheck, observation?.boot_id]);
  const needsRefresh = !revision || unavailable === requestKey;
  const airborne = observation?.is_armed || [2, 3, 4].includes(observation?.landed_state);
  useEffect(() => {
    if (airborne || !needsRefresh || !hwId || retryKey.current === retryScope) return undefined;
    const timer = setTimeout(() => {
      retryKey.current = retryScope;
      refreshRef.current?.();
      if (revision) setDetailRetry(value => value + 1);
    }, 1500);
    return () => clearTimeout(timer);
  }, [airborne, needsRefresh, retryScope, hwId, revision]);
  useEffect(() => {
    if (!revision || !hwId || isCurrent) return undefined;
    let active = true;
    const controller = new AbortController();
    fetchGcsResource(`/api/v1/fleet/aircraft/${encodeURIComponent(hwId)}/px4-arming-report`,
      { params: { revision }, signal: controller.signal, timeout: 5000 }).then(({ data }) => {
      if (!active) return;
      if (data?.revision === revision && Array.isArray(data.mode_problems)) {
        setUnavailable(null);
        setDetails({ hwId, bootId, mode, revision, recheck, mode_problems: data.mode_problems });
      } else setUnavailable(requestKey);
    }).catch(() => { if (active) setUnavailable(requestKey); });
    return () => { active = false; controller.abort(); };
  }, [hwId, bootId, revision, mode, isCurrent, requestKey, recheck, detailRetry]);
  const reasons = saved?.mode_problems;
  const refreshDetails = () => {
    const result = refresh();
    setRecheck(value => value + 1);
    return result;
  };
  return <div className="px4-arming-details">
    <div className="px4-arming-details__header">
      <div className="px4-arming-details__verdict">
        {verdict ? <ArmingGlyph verdict={verdict} retained={retained} /> : <FaRegClock aria-hidden="true" />}
        <strong title={retained ? 'Last reported' : undefined}>
          {verdict ? `${verdict.label} · ${verdict.mode}` : 'PX4 report unavailable'}
        </strong>
      </div>
      {refresh && <RecheckPx4 refresh={refreshDetails} />}
    </div>
    {verdict && !retained && !isCurrent && <p className="px4-arming-evidence" role="status">
      {unavailable === requestKey ? 'PX4 reasons unavailable' : 'Loading PX4 reasons…'}
    </p>}
    {isCurrent && reasons.length === 0 && <span className="px4-arming-evidence">No reported issues</span>}
    {reasons?.length > 0 && <div className="px4-arming-evidence">
      {!isCurrent ? `Last reported · ${saved.mode}`
        : verdict?.can_arm ? 'PX4 advisories · arming allowed' : 'PX4 reasons'}
    </div>}
    {reasons?.length > 0 && <ul className="px4-arming-reasons" aria-label="PX4 reasons">{reasons.map((reason, index) =>
      <li className="px4-arming-reason" key={`${reason.message}:${index}`}>
        {reason.description ? <details>
          <summary><span>{reason.message}</span><FaChevronRight aria-hidden="true" /></summary>
          <p>{reason.description}</p>
        </details> : <span>{reason.message}</span>}
      </li>)}</ul>}
  </div>;
}

function ReportTriggerContents({ verdict, retained, text }) {
  return <>
    {verdict ? <ArmingGlyph verdict={verdict} retained={retained} /> : <FaRegClock className="px4-arming-trigger__unknown" aria-hidden="true" />}
    <span>{text}</span>
    <FaChevronRight className="operator-review-chevron" aria-hidden="true" />
  </>;
}

export function Px4ArmingReportButton({ hwId, name, verdict: report, observation, takeoff, expanded, controls, onClick }) {
  const presentation = usePx4Presentation(report, observation, hwId, takeoff);
  return <button type="button" className="operator-review-trigger" aria-label={`PX4 report for ${name}`}
    aria-expanded={expanded} aria-controls={expanded ? controls : undefined} onClick={onClick}>
    <ReportTriggerContents {...presentation} text="PX4" />
  </button>;
}

export function Px4ArmingDisclosure({ hwId, verdict: report, observation, takeoff, refresh, name }) {
  const [open, setOpen] = useState(false);
  const presentation = usePx4Presentation(report, observation, hwId, takeoff);
  return <details className="px4-arming-disclosure" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="operator-review-trigger" aria-label={`PX4 report for ${name || `H${hwId}`}`}>
      <ReportTriggerContents {...presentation} text={name || 'PX4 report'} />
    </summary>
    {open && <Px4ArmingDetails hwId={hwId} verdict={report} observation={observation} takeoff={takeoff} refresh={refresh} />}
  </details>;
}

export function Px4MissionIndicators({ ids, rows, now, refresh, takeoff = false }) {
  const [open, setOpen] = useState(false);
  if (!ids.length) return null;
  return <details className="px4-arming-disclosure px4-mission-reports" onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="operator-review-trigger">
      <FaClipboardList aria-hidden="true" /><span>PX4 reports</span>
      <FaChevronRight className="operator-review-chevron" aria-hidden="true" />
    </summary>
    {open && <div className="px4-mission-reports__list">
      {[...new Set(ids.map(String).filter(Boolean))].map(id =>
        <Px4ArmingDisclosure key={id} hwId={id} name={`H${id}`} verdict={px4ArmingVerdict(rows[id], now, takeoff)}
          observation={rows[id] || null} takeoff={takeoff} refresh={refresh} />)}
    </div>}
  </details>;
}
