jest.mock('./gcsApiService', () => ({
  buildGcsUrl: jest.fn((routeOrPath) => {
    const routeMap = {
      fleetCandidates: '/api/v1/fleet/candidates',
    };
    const resolved = routeMap[routeOrPath] || routeOrPath;
    return `http://gcs.test:5030${resolved}`;
  }),
  fetchGcsResource: jest.fn(),
  postGcsResource: jest.fn(),
  putGcsResource: jest.fn(),
  GCS_ROUTE_KEYS: {
    fleetCandidates: 'fleetCandidates',
  },
  GCS_ROUTES: {
    fleetCandidates: '/api/v1/fleet/candidates',
  },
}));

describe('fleetEnrollmentApiService', () => {
  let service;
  let gcsApi;

  beforeEach(() => {
    jest.resetModules();
    gcsApi = require('./gcsApiService');
    jest.clearAllMocks();
    service = require('./fleetEnrollmentApiService');
  });

  it('builds canonical candidate urls', () => {
    expect(service.buildFleetCandidateUrl()).toBe('http://gcs.test:5030/api/v1/fleet/candidates');
    expect(service.buildFleetCandidateUrl('node/12')).toBe('http://gcs.test:5030/api/v1/fleet/candidates/node%2F12');
    expect(service.buildFleetCandidateUrl('node/12', '/recover')).toBe('http://gcs.test:5030/api/v1/fleet/candidates/node%2F12/recover');
  });

  it('lists and fetches candidates through the canonical registry routes', async () => {
    gcsApi.fetchGcsResource.mockResolvedValue({ data: { candidates: [] } });

    await service.listFleetCandidates({ includeInactive: true });
    await service.getFleetCandidate('hw-101');

    expect(gcsApi.fetchGcsResource).toHaveBeenNthCalledWith(
      1,
      'fleetCandidates',
      { params: { include_inactive: 'true', runtime_mode: 'current' } },
    );
    expect(gcsApi.fetchGcsResource).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/fleet/candidates/hw-101',
    );
  });

  it('reads bounded history with runtime scope and request cancellation', async () => {
    const { signal } = new AbortController();
    await service.listEnrollmentHistory({ runtimeMode: 'real', signal });
    expect(gcsApi.fetchGcsResource).toHaveBeenCalledWith('http://gcs.test:5030/api/v1/fleet/candidates/history', {
      signal, params: { runtime_mode: 'real', limit: 50 },
    });
  });

  it('uses the scoped connection routes with the same cancellable reviewed proposal', async () => {
    const { signal } = new AbortController();
    const proposal = { expected_revision: 'review', backup_ip: '192.0.2.61' };
    const route = 'http://gcs.test:5030/api/v1/fleet/candidates/real%3Anode%2F12/connections';
    await service.readAircraftConnections('real:node/12', signal);
    await service.probeAircraftConnection('real:node/12', proposal, signal);
    await service.saveAircraftConnections('real:node/12', { ...proposal, enabled: true }, signal);
    expect(gcsApi.fetchGcsResource).toHaveBeenCalledWith(route, { signal });
    expect(gcsApi.postGcsResource).toHaveBeenCalledWith(route + '/probe', proposal, { signal, timeout: 5000 });
    expect(gcsApi.putGcsResource).toHaveBeenCalledWith(route, { ...proposal, enabled: true }, { signal, timeout: 5000 });
  });

  it('checks the scoped recovery and sends the retained request identity with the review precondition', async () => {
    const { signal } = new AbortController();
    const candidateId = 'real:fixture-21';
    const route = 'http://gcs.test:5030/api/v1/fleet/candidates/real%3Afixture-21';
    const payload = { request_id: '11111111-2222-4333-8444-555555555555' };
    await service.readAircraftConfigurationRecovery(candidateId, signal);
    await service.getEnrollmentDecision(candidateId, payload.request_id, signal);
    await service.confirmAircraftConfigurationRecovery(candidateId, 'review', payload, signal);
    expect(gcsApi.fetchGcsResource).toHaveBeenNthCalledWith(1, route + '/configuration-recovery', { signal });
    expect(gcsApi.fetchGcsResource).toHaveBeenNthCalledWith(2, route + '/decisions/' + payload.request_id, { signal });
    expect(gcsApi.putGcsResource).toHaveBeenCalledWith(route + '/configuration-recovery', payload,
      { signal, timeout: 10000, headers: { 'If-Match': '"review"' } });
  });

  it('posts accept, replace, and recover mutations with optional reviewed project identity', async () => {
    gcsApi.postGcsResource.mockResolvedValue({ data: { status: 'success' } });

    await service.acceptFleetCandidate('hw-101', { pos_id: 12, mavlink_port: 14550 }, 'review-a');
    await service.replaceFleetCandidate('hw-101', { target_hw_id: 12 }, undefined);
    await service.recoverFleetCandidate('node-12b', { mavlink_port: 14620 }, 'review-a');

    expect(gcsApi.postGcsResource).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/fleet/candidates/hw-101/accept',
      { pos_id: 12, mavlink_port: 14550 },
      {headers:{'X-Project-Review':'review-a'}},
    );
    expect(gcsApi.postGcsResource).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/fleet/candidates/hw-101/replace',
      { target_hw_id: 12 },
      {},
    );
    expect(gcsApi.postGcsResource).toHaveBeenNthCalledWith(
      3,
      'http://gcs.test:5030/api/v1/fleet/candidates/node-12b/recover',
      { mavlink_port: 14620 },
      {headers:{'X-Project-Review':'review-a'}},
    );
  });

  it('posts announce, reject, and ignore mutations through canonical routes', async () => {
    gcsApi.postGcsResource.mockResolvedValue({ data: { status: 'success' } });

    await service.announceFleetCandidate({ hw_id: '101' });
    await service.rejectFleetCandidate('hw-101', { reason: 'duplicate' });
    await service.ignoreFleetCandidate('hw-101', { reason: 'bench spare' });

    expect(gcsApi.postGcsResource).toHaveBeenNthCalledWith(
      1,
      'http://gcs.test:5030/api/v1/fleet/candidates/announce',
      { hw_id: '101' },
    );
    expect(gcsApi.postGcsResource).toHaveBeenNthCalledWith(
      2,
      'http://gcs.test:5030/api/v1/fleet/candidates/hw-101/reject',
      { reason: 'duplicate' },
    );
    expect(gcsApi.postGcsResource).toHaveBeenNthCalledWith(
      3,
      'http://gcs.test:5030/api/v1/fleet/candidates/hw-101/ignore',
      { reason: 'bench spare' },
    );
  });
});
