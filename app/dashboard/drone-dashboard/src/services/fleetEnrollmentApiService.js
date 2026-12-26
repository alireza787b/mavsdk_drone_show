import {
  buildGcsUrl,
  fetchGcsResource,
  GCS_ROUTE_KEYS,
  GCS_ROUTES,
  postGcsResource,
  putGcsResource,
} from './gcsApiService';

export function buildFleetCandidateUrl(candidateId = '', suffix = '') {
  const baseRoute = GCS_ROUTES[GCS_ROUTE_KEYS.fleetCandidates];
  if (!candidateId) {
    return buildGcsUrl(`${baseRoute}${suffix}`);
  }
  return buildGcsUrl(
    `${baseRoute}/${encodeURIComponent(candidateId)}${suffix}`
  );
}

export async function listFleetCandidates({ includeInactive = false, runtimeMode = 'current', signal } = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetCandidates, {
    ...(signal && { signal }),
    params: {
      ...(includeInactive ? { include_inactive: 'true' } : {}),
      runtime_mode: runtimeMode,
    },
  });
}

export function listEnrollmentHistory({ runtimeMode = 'current', signal } = {}) {
  return fetchGcsResource(buildFleetCandidateUrl('', '/history'), {
    signal, params: { runtime_mode: runtimeMode, limit: 50 },
  });
}

export async function getFleetCandidate(candidateId) {
  return fetchGcsResource(buildFleetCandidateUrl(candidateId));
}

export async function findCurrentEnrolledCandidate(hwId, runtimeMode, signal) {
  const { data } = await listFleetCandidates({ includeInactive: true, signal });
  if (signal.aborted) return null;
  const rows = (data?.candidates || []).filter(row => row.registration_state === 'accepted'
    && String(row.hw_id) === String(hwId) && row.runtime_mode === runtimeMode && row.node_uuid);
  if (rows.length !== 1) throw new Error('Review this aircraft in Enrollment first.');
  return rows[0];
}

export function readAircraftConfigurationRecovery(candidateId, signal) {
  return fetchGcsResource(buildFleetCandidateUrl(candidateId, '/configuration-recovery'), { signal });
}

export function confirmAircraftConfigurationRecovery(candidateId, review, payload, signal) {
  return putGcsResource(buildFleetCandidateUrl(candidateId, '/configuration-recovery'), payload,
    { signal, timeout: 10000, headers: { 'If-Match': '"' + review + '"' } });
}

export function readAircraftConnections(candidateId, signal) {
  return fetchGcsResource(buildFleetCandidateUrl(candidateId, '/connections'), { signal });
}

export function probeAircraftConnection(candidateId, payload, signal) {
  return postGcsResource(buildFleetCandidateUrl(candidateId, '/connections/probe'), payload, { signal, timeout: 5000 });
}

export function saveAircraftConnections(candidateId, payload, signal) {
  return putGcsResource(buildFleetCandidateUrl(candidateId, '/connections'), payload, { signal, timeout: 5000 });
}

export function getEnrollmentDecision(candidateId, requestId, signal) {
  const url = buildFleetCandidateUrl(candidateId, '/decisions/' + encodeURIComponent(requestId));
  return signal ? fetchGcsResource(url, { signal }) : fetchGcsResource(url);
}

export async function announceFleetCandidate(payload) {
  return postGcsResource(buildFleetCandidateUrl('', '/announce'), payload);
}

export function enrollmentDefinitionPath(candidateId) {
  return buildFleetCandidateUrl(candidateId, '/project-definition');
}

export function finishEnrollmentDefinition(candidateId, review) {
  return putGcsResource(enrollmentDefinitionPath(candidateId), null, { headers: { 'If-Match': '"' + review + '"' } });
}

function recordEnrollment(candidateId, action, payload, projectReview) {
  const options = projectReview ? { headers: { 'X-Project-Review': projectReview } } : {};
  return postGcsResource(buildFleetCandidateUrl(candidateId, '/' + action), payload, options);
}

export function acceptFleetCandidate(candidateId, payload, review) {
  return recordEnrollment(candidateId, 'accept', payload, review);
}

export function replaceFleetCandidate(candidateId, payload, review) {
  return recordEnrollment(candidateId, 'replace', payload, review);
}

export function recoverFleetCandidate(candidateId, payload, review) {
  return recordEnrollment(candidateId, 'recover', payload, review);
}

export async function rejectFleetCandidate(candidateId, payload = {}) {
  return postGcsResource(buildFleetCandidateUrl(candidateId, '/reject'), payload);
}

export async function ignoreFleetCandidate(candidateId, payload = {}) {
  return postGcsResource(buildFleetCandidateUrl(candidateId, '/ignore'), payload);
}
