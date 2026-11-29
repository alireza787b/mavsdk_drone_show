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

export async function listFleetCandidates({ includeInactive = false, runtimeMode = 'current' } = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetCandidates, {
    params: {
      ...(includeInactive ? { include_inactive: 'true' } : {}),
      runtime_mode: runtimeMode,
    },
  });
}

export async function getFleetCandidate(candidateId) {
  return fetchGcsResource(buildFleetCandidateUrl(candidateId));
}

export function getEnrollmentDecision(candidateId, requestId) {
  return fetchGcsResource(buildFleetCandidateUrl(candidateId, '/decisions/' + encodeURIComponent(requestId)));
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
