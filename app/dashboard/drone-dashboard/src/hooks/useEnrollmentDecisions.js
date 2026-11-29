import { useRef, useState } from 'react';
import { acceptFleetCandidate, recoverFleetCandidate, getEnrollmentDecision } from '../services/fleetEnrollmentApiService';
import { browserUuid } from '../utilities/browserUuid';

function loadAttempts(key) {
  try {
    const rows = JSON.parse(sessionStorage.getItem(key));
    return Array.isArray(rows) ? rows.filter(row => row?.payload?.request_id && row?.candidateId
      && ['accept', 'recover'].includes(row.action)) : [];
  } catch {
    return [];
  }
}

function ambiguous(error) {
  const status = error?.response?.status;
  return !status || status === 408 || status >= 500;
}

export function useEnrollmentDecisions(scope) {
  const key = 'mds.enrollment.pending.v1.' + scope;
  const [pending, setPending] = useState(() => loadAttempts(key));
  const current = useRef(pending);
  const [missing, setMissing] = useState(null);

  function remember(rows) {
    current.current = rows;
    setPending(rows);
    try {
      if (rows.length) sessionStorage.setItem(key, JSON.stringify(rows));
      else sessionStorage.removeItem(key);
    } catch {
      // Private browsing can disable storage. The mounted page still retains the decision.
    }
  }

  function forget(id) {
    remember(current.current.filter(row => row.payload.request_id !== id));
    setMissing(null);
  }

  async function send(attempt) {
    setMissing(null);
    const submit = attempt.action === 'accept' ? acceptFleetCandidate : recoverFleetCandidate;
    try {
      const response = await submit(attempt.candidateId, attempt.payload, attempt.review);
      forget(attempt.payload.request_id);
      return response;
    } catch (error) {
      if (!ambiguous(error)) {
        forget(attempt.payload.request_id);
        throw error;
      }
      return null;
    }
  }

  function start(action, candidate, payload, review, stationRow) {
    if (current.current.some(row => row.candidateId === candidate.candidate_id)) {
      throw new Error('Check the previous save for this aircraft.');
    }
    const attempt = {
      action, candidateId: candidate.candidate_id, hw: candidate.hw_id, node: candidate.node_uuid,
      mode: candidate.runtime_mode, review, stationRow, payload: { ...payload, request_id: browserUuid() },
    };
    remember([...current.current, attempt]);
    return send(attempt);
  }

  async function check(attempt) {
    const id = attempt.payload.request_id;
    setMissing(null);
    let data;
    try {
      ({ data } = await getEnrollmentDecision(attempt.candidateId, id));
    } catch (error) {
      if (error.response?.status === 404 && error.response.data?.detail?.code === 'enrollment_decision_not_found') {
        setMissing(id);
        return false;
      }
      throw error;
    }
    if (data?.request_id !== id || data?.candidate_id !== attempt.candidateId || data?.action !== attempt.action) {
      throw new Error('The station could not confirm this decision.');
    }
    forget(id);
    return data;
  }

  return { pending, missing, start, check, send, forget };
}
