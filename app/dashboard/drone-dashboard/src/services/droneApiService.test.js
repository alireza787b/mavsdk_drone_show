import {
  cancelSwarmTrajectoryProcessJob,
  clearProcessedData,
  createSwarmTrajectoryProcessJob,
  getSwarmTrajectoryElevationBatch,
  getSwarmTrajectoryPreview,
  getSwarmTrajectoryProcessJob,
  getSwarmTrajectoryValidation,
  getRecentCommands,
  getSwarmClusterStatus,
  processTrajectories,
  sendDroneCommand,
  serializeCommandSubmission,
  uploadSwarmTrajectory,
} from './droneApiService';
import {
  COMMAND_SUBMIT_TIMEOUT_MS,
  buildSwarmTrajectoryUrl,
  cancelSwarmTrajectoryProcessJobResponse,
  clearProcessedSwarmTrajectoriesResponse,
  createSwarmTrajectoryProcessJobResponse,
  getRecentCommandsResponse,
  fetchGcsResource,
  getSwarmLeadersResponse,
  getSwarmTrajectoryElevationBatchResponse,
  getSwarmTrajectoryPreviewResponse,
  getSwarmTrajectoryProcessJobResponse,
  getSwarmTrajectoryStatusResponse,
  getSwarmTrajectoryValidationResponse,
  postGcsResource,
  processSwarmTrajectoriesResponse,
  submitCommandResponse,
  startSmartSwarmRuntime,
} from './gcsApiService';

jest.mock('./gcsApiService', () => ({
  COMMAND_SUBMIT_TIMEOUT_MS: 12000,
  buildSwarmTrajectoryUrl: jest.fn(),
  cancelSwarmTrajectoryProcessJobResponse: jest.fn(),
  clearProcessedSwarmTrajectoriesResponse: jest.fn(),
  createSwarmTrajectoryProcessJobResponse: jest.fn(),
  getActiveCommandsResponse: jest.fn(),
  getCommandStatusResponse: jest.fn(),
  fetchGcsResource: jest.fn(),
  getRecentCommandsResponse: jest.fn(),
  getSwarmLeadersResponse: jest.fn(),
  getSwarmTrajectoryElevationBatchResponse: jest.fn(),
  getSwarmTrajectoryPolicyResponse: jest.fn(),
  getSwarmTrajectoryPreviewResponse: jest.fn(),
  getSwarmTrajectoryProcessJobResponse: jest.fn(),
  getSwarmTrajectoryStatusResponse: jest.fn(),
  getSwarmTrajectoryValidationResponse: jest.fn(),
  postGcsResource: jest.fn(),
  processSwarmTrajectoriesResponse: jest.fn(),
  submitCommandResponse: jest.fn(),
  startSmartSwarmRuntime: jest.fn(),
}));

describe('droneApiService', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('recovers a lost Smart Swarm start response with the exact same session key', async () => {
    const request = { cluster_id: '1', revision: 'abc', excluded_hw_ids: [], idempotency_key: 'stable' };
    startSmartSwarmRuntime.mockRejectedValueOnce({ code: 'ERR_NETWORK', request: {} });
    fetchGcsResource.mockResolvedValueOnce({ data: { accepted_for_tracking: true, command_id: 'one-command' } });
    const result = await sendDroneCommand({ smart_swarm_start: request });
    expect(result.command_id).toBe('one-command');
    expect(startSmartSwarmRuntime).toHaveBeenCalledTimes(1);
    expect(startSmartSwarmRuntime.mock.calls[0][0]).toBe(request);
    expect(fetchGcsResource).toHaveBeenCalledWith('/api/v1/commands/lookup', {
      params: { idempotency_key: 'stable' }, timeout: 1500,
    });
  });

  it('delegates command submission to the centralized GCS service', async () => {
    submitCommandResponse.mockResolvedValue({ data: { accepted_for_tracking: true, command_id: 'cmd-1' } });

    const result = await sendDroneCommand({
      mission_type: 4,
      trigger_time: 0,
      target_drone_ids: ['1'],
      uiMeta: { operatorLabel: 'Swarm Trajectory' },
    });

    expect(submitCommandResponse).toHaveBeenCalledWith(
      {
        mission_type: 4,
        trigger_time: 0,
        target_drone_ids: ['1'],
        operator_label: 'Swarm Trajectory',
        idempotency_key: expect.stringMatching(/^dashboard-/),
      },
      { timeout: COMMAND_SUBMIT_TIMEOUT_MS },
    );
    expect(result).toEqual({ accepted_for_tracking: true, command_id: 'cmd-1' });
    expect(fetchGcsResource).not.toHaveBeenCalled();
  });

  it('uses the browser UUID source for a stable first-party idempotency key', () => {
    const originalCrypto = Object.getOwnPropertyDescriptor(window, 'crypto');
    Object.defineProperty(window, 'crypto', {
      configurable: true,
      value: { randomUUID: () => 'browser-command-id' },
    });

    try {
      expect(serializeCommandSubmission({
        mission_type: 10,
        trigger_time: 0,
        target_drone_ids: ['1'],
      }).idempotency_key).toBe('dashboard-browser-command-id');
    } finally {
      if (originalCrypto) {
        Object.defineProperty(window, 'crypto', originalCrypto);
      } else {
        delete window.crypto;
      }
    }
  });

  it('serializes nested command data once without leaking UI metadata or legacy keys', () => {
    expect(serializeCommandSubmission({
      mission_type: '112',
      trigger_time: '0',
      target_drone_ids: [1],
      precision_move: {
        frame: 'body',
        translation_m: { forward: 1 },
        yaw: { mode: 'hold_current' },
      },
      idempotency_key: 'move-1',
      uiMeta: { operatorLabel: 'Precision Move', confirmationMessage: 'UI only' },
    })).toEqual({
      mission_type: 112,
      trigger_time: 0,
      target_drone_ids: ['1'],
      precision_move: {
        frame: 'body',
        translation_m: { forward: 1 },
        yaw: { mode: 'hold_current' },
      },
      idempotency_key: 'move-1',
      operator_label: 'Precision Move',
    });
  });

  it.each(['missionType', 'triggerTime', 'target_drones', 'operatorLabel', 'idempotencyKey'])(
    'rejects obsolete dashboard command key %s',
    (obsoleteKey) => {
      expect(() => serializeCommandSubmission({
        mission_type: 10,
        [obsoleteKey]: 'obsolete',
      })).toThrow(`Dashboard command uses obsolete envelope key: ${obsoleteKey}`);
    },
  );

  it('requires one explicit and non-conflicting command target scope', () => {
    expect(() => serializeCommandSubmission({
      mission_type: 10,
      target_drone_ids: [],
    })).toThrow('target_drone_ids must be a non-empty array');
    expect(() => serializeCommandSubmission({
      mission_type: 10,
      target_drone_ids: ['1'],
      target_scope: 'all',
    })).toThrow('Use target_drone_ids or target_scope, not both');
    expect(() => serializeCommandSubmission({
      mission_type: 10,
    })).toThrow("Command target is required; use target_scope: 'all' for the whole fleet");
    expect(serializeCommandSubmission({
      mission_type: 10,
      target_scope: 'all',
      idempotency_key: 'all-1',
    })).toEqual({
      mission_type: 10,
      trigger_time: 0,
      target_scope: 'all',
      idempotency_key: 'all-1',
    });
  });

  it('checks an ambiguous timeout using only GET with the same idempotency key', async () => {
    const timeoutError = Object.assign(new Error('timeout of 12000ms exceeded'), {
      code: 'ECONNABORTED',
      request: {},
    });
    submitCommandResponse.mockRejectedValueOnce(timeoutError);
    fetchGcsResource.mockRejectedValueOnce({ response: { status: 404 } })
      .mockRejectedValueOnce({ code: 'ERR_NETWORK' })
      .mockResolvedValueOnce({ data: { accepted_for_tracking: true, command_id: 'cmd-recovered' } });
    const onReceiptChecking = jest.fn();
    const result = await sendDroneCommand({ mission_type: 10, target_drone_ids: ['1'] }, { onReceiptChecking });

    expect(result.command_id).toBe('cmd-recovered');
    expect(submitCommandResponse).toHaveBeenCalledTimes(1);
    expect(onReceiptChecking).toHaveBeenCalledTimes(1);
    const key = submitCommandResponse.mock.calls[0][0].idempotency_key;
    expect(key).toMatch(/^dashboard-/);
    expect(fetchGcsResource).toHaveBeenCalledTimes(3);
    fetchGcsResource.mock.calls.forEach(([path, config]) => {
      expect(path).toBe('/api/v1/commands/lookup');
      expect(config).toEqual({ params: { idempotency_key: key }, timeout: 1500 });
    });
  });

  it('preserves original ambiguous failure when lookup is exhausted', async () => {
    const timeoutError = Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' });
    submitCommandResponse.mockRejectedValueOnce(timeoutError);
    fetchGcsResource.mockRejectedValue({ response: { status: 404 } });
    await expect(sendDroneCommand({ mission_type: 10, target_drone_ids: ['1'] })).rejects.toBe(timeoutError);
    expect(submitCommandResponse).toHaveBeenCalledTimes(1);
    expect(fetchGcsResource).toHaveBeenCalledTimes(3);
  });

  it('stops lookup on a definitive lookup rejection without replacing original ambiguity', async () => {
    const timeoutError = Object.assign(new Error('Network error'), { code: 'ERR_NETWORK' });
    submitCommandResponse.mockRejectedValueOnce(timeoutError);
    fetchGcsResource.mockRejectedValueOnce({ response: { status: 403 } });
    await expect(sendDroneCommand({ mission_type: 10, target_drone_ids: ['1'] })).rejects.toBe(timeoutError);
    expect(submitCommandResponse).toHaveBeenCalledTimes(1);
    expect(fetchGcsResource).toHaveBeenCalledTimes(1);
  });

  it('checks a missing receipt after a successful HTTP response', async () => {
    submitCommandResponse.mockResolvedValueOnce({ data: {} });
    const receipt = { accepted_for_tracking: true, command_id: 'cmd' };
    fetchGcsResource.mockResolvedValueOnce({ data: receipt });
    await expect(sendDroneCommand({ mission_type: 10, target_drone_ids: ['1'] })).resolves.toEqual(receipt);
    expect(submitCommandResponse).toHaveBeenCalledTimes(1);
    expect(fetchGcsResource).toHaveBeenCalledTimes(1);
  });

  it('does not check or repeat a definitive submission rejection', async () => {
    const error = { response: { status: 503, data: { detail: { dispatched: false } } } };
    submitCommandResponse.mockRejectedValueOnce(error);
    const onReceiptChecking = jest.fn();
    await expect(sendDroneCommand({ mission_type: 10, target_drone_ids: ['1'] }, { onReceiptChecking })).rejects.toBe(error);
    expect(submitCommandResponse).toHaveBeenCalledTimes(1);
    expect(fetchGcsResource).not.toHaveBeenCalled();
    expect(onReceiptChecking).not.toHaveBeenCalled();
  });

  it('preserves explicit opt-out from automatic lookup', async () => {
    const error = { code: 'ERR_NETWORK' };
    submitCommandResponse.mockRejectedValueOnce(error);
    await expect(sendDroneCommand({ mission_type: 10, target_drone_ids: ['1'] }, { recoverAmbiguousSubmission: false })).rejects.toBe(error);
    expect(submitCommandResponse).toHaveBeenCalledTimes(1);
    expect(fetchGcsResource).not.toHaveBeenCalled();
  });

  it('delegates recent command filtering to the centralized GCS service', async () => {
    getRecentCommandsResponse.mockResolvedValue({ data: { commands: [] } });

    await getRecentCommands({ limit: 5, status: 'running', missionType: 7 });

    expect(getRecentCommandsResponse).toHaveBeenCalledWith({
      limit: 5,
      status: 'running',
      missionType: 7,
    }, {});
  });

  it('uses centralized route building for swarm trajectory uploads', async () => {
    buildSwarmTrajectoryUrl.mockReturnValue('http://gcs.test:5030/api/v1/swarm-trajectories/upload/1');
    postGcsResource.mockResolvedValue({ data: { success: true } });

    const file = new Blob(['hw_id,follow\n1,0\n'], { type: 'text/csv' });
    await uploadSwarmTrajectory('1', file, 'Drone 1.csv');

    expect(buildSwarmTrajectoryUrl).toHaveBeenCalledWith('/upload/1');
    expect(postGcsResource).toHaveBeenCalledWith(
      'http://gcs.test:5030/api/v1/swarm-trajectories/upload/1',
      expect.any(FormData)
    );
  });

  it('combines leader and status responses into normalized cluster state', async () => {
    getSwarmLeadersResponse.mockResolvedValue({
      data: {
        success: true,
        leaders: ['1'],
        follower_details: { 1: ['2', '3'] },
        hierarchies: { 1: 2 },
        uploaded_leaders: ['1'],
      },
    });
    getSwarmTrajectoryStatusResponse.mockResolvedValue({
      data: {
        success: true,
        status: {
          clusters: [
            {
              leader_id: '1',
              follower_ids: ['2', '3'],
              follower_count: 2,
              expected_drone_count: 3,
              processed_drone_count: 3,
              ready: true,
              state: 'ready',
              leader_uploaded: true,
              leader_processed: true,
            },
          ],
          processed_trajectories: 3,
          processed_drones: ['1', '2', '3'],
          processed_leaders: ['1'],
          cluster_summary: { overall_state: 'ready' },
        },
      },
    });

    const result = await getSwarmClusterStatus();

    expect(result.total_leaders).toBe(1);
    expect(result.total_followers).toBe(2);
    expect(result.overall_state).toBe('ready');
    expect(result.clusters[0]).toMatchObject({
      leader_id: '1',
      follower_ids: ['2', '3'],
      ready: true,
      state: 'ready',
      follower_count: 2,
    });
  });

  it('delegates trajectory process and clear actions to the centralized GCS service', async () => {
    processSwarmTrajectoriesResponse.mockResolvedValue({ data: { success: true } });
    clearProcessedSwarmTrajectoriesResponse.mockResolvedValue({ data: { success: true } });

    await processTrajectories({ force_clear: true, auto_reload: false });
    await clearProcessedData();

    expect(processSwarmTrajectoriesResponse).toHaveBeenCalledWith({
      force_clear: true,
      auto_reload: false,
    });
    expect(clearProcessedSwarmTrajectoriesResponse).toHaveBeenCalledWith();
  });

  it('delegates swarm trajectory validation, preview, elevation, and process jobs', async () => {
    getSwarmTrajectoryValidationResponse.mockResolvedValue({ data: { success: true, ready: true } });
    getSwarmTrajectoryPreviewResponse.mockResolvedValue({ data: { success: true, drones: [] } });
    getSwarmTrajectoryElevationBatchResponse.mockResolvedValue({ data: { success: true, results: [] } });
    createSwarmTrajectoryProcessJobResponse.mockResolvedValue({ data: { job_id: 'job-1', status: 'queued' } });
    getSwarmTrajectoryProcessJobResponse.mockResolvedValue({ data: { job_id: 'job-1', status: 'running' } });
    cancelSwarmTrajectoryProcessJobResponse.mockResolvedValue({ data: { job_id: 'job-1', status: 'canceled' } });

    await getSwarmTrajectoryValidation();
    await getSwarmTrajectoryPreview({ maxPointsPerDrone: 100 });
    await getSwarmTrajectoryElevationBatch([{ id: 'wp-1', lat: 35, lng: 51 }]);
    await createSwarmTrajectoryProcessJob({ force_clear: true, auto_reload: false });
    await getSwarmTrajectoryProcessJob('job-1');
    await cancelSwarmTrajectoryProcessJob('job-1');

    expect(getSwarmTrajectoryValidationResponse).toHaveBeenCalledWith();
    expect(getSwarmTrajectoryPreviewResponse).toHaveBeenCalledWith({ maxPointsPerDrone: 100 });
    expect(getSwarmTrajectoryElevationBatchResponse).toHaveBeenCalledWith({
      points: [{ id: 'wp-1', lat: 35, lng: 51 }],
    });
    expect(createSwarmTrajectoryProcessJobResponse).toHaveBeenCalledWith({
      force_clear: true,
      auto_reload: false,
    });
    expect(getSwarmTrajectoryProcessJobResponse).toHaveBeenCalledWith('job-1');
    expect(cancelSwarmTrajectoryProcessJobResponse).toHaveBeenCalledWith('job-1');
  });
});
