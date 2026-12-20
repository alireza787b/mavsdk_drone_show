import axios from 'axios';
import { getBackendURL } from '../config/apiConfig';

const ABSOLUTE_URL_PATTERN = /^[a-z][a-z\d+\-.]*:\/\//i;
const ABSOLUTE_WS_URL_PATTERN = /^wss?:\/\//i;
export const COMMAND_SUBMIT_TIMEOUT_MS = 12000;

export const GCS_ROUTE_KEYS = Object.freeze({
  systemHealth: 'systemHealth',
  stationRecovery: 'stationRecovery',
  authStatus: 'authStatus',
  authLogin: 'authLogin',
  authLogout: 'authLogout',
  authMe: 'authMe',
  authMePassword: 'authMePassword',
  authUsers: 'authUsers',
  authTokens: 'authTokens',
  fleetTelemetry: 'fleetTelemetry',
  fleetHeartbeats: 'fleetHeartbeats',
  fleetNodeBootStatus: 'fleetNodeBootStatus',
  fleetCandidates: 'fleetCandidates',
  fleetNetworkStatus: 'fleetNetworkStatus',
  fleetConfig: 'fleetConfig',
  projectLibrary: 'projectLibrary',
  saveFleetConfig: 'saveFleetConfig',
  validateFleetConfig: 'validateFleetConfig',
  dronePositions: 'dronePositions',
  trajectoryFirstRow: 'trajectoryFirstRow',
  swarmConfig: 'swarmConfig',
  saveSwarmConfig: 'saveSwarmConfig',
  commandSubmit: 'commandSubmit',
  commandStatus: 'commandStatus',
  recentCommands: 'recentCommands',
  activeCommands: 'activeCommands',
  commandStatistics: 'commandStatistics',
  precisionMovePolicy: 'precisionMovePolicy',
  px4ParamsBase: 'px4ParamsBase',
  px4ParamsPolicy: 'px4ParamsPolicy',
  px4ParamsProfiles: 'px4ParamsProfiles',
  px4ParamsSnapshots: 'px4ParamsSnapshots',
  px4ParamsPatchJobs: 'px4ParamsPatchJobs',
  gitStatus: 'gitStatus',
  fleetGitSync: 'fleetGitSync',
  fleetGitSyncDryRun: 'fleetGitSyncDryRun',
  fleetGitSyncApply: 'fleetGitSyncApply',
  fleetSidecars: 'fleetSidecars',
  connectivityProfile: 'connectivityProfile',
  origin: 'origin',
  setOrigin: 'setOrigin',
  globalOrigin: 'globalOrigin',
  elevation: 'elevation',
  originForDrone: 'originForDrone',
  positionDeviations: 'positionDeviations',
  computeOrigin: 'computeOrigin',
  originShowSlots: 'originShowSlots',
  desiredLaunchPositions: 'desiredLaunchPositions',
  gcsConfig: 'gcsConfig',
  gcsConfigApply: 'gcsConfigApply',
  envRegistry: 'envRegistry',
  gcsEnv: 'gcsEnv',
  gcsEnvApply: 'gcsEnvApply',
  fleetEnvPlan: 'fleetEnvPlan',
  fleetNodeEnv: 'fleetNodeEnv',
  systemRuntimeUpdate: 'systemRuntimeUpdate',
  systemRuntimeStatus: 'systemRuntimeStatus',
  sitlControlPolicy: 'sitlControlPolicy',
  sitlControlHost: 'sitlControlHost',
  sitlControlImages: 'sitlControlImages',
  sitlControlImageRelease: 'sitlControlImageRelease',
  sitlControlInstances: 'sitlControlInstances',
  sitlControlInstanceActions: 'sitlControlInstanceActions',
  sitlControlReconcile: 'sitlControlReconcile',
  sitlControlOperations: 'sitlControlOperations',
  networkInfo: 'networkInfo',
  swarmLeaders: 'swarmLeaders',
  showInfo: 'showInfo',
  showWorkspace: 'showWorkspace',
  showOperationStatus: 'showOperationStatus',
  comprehensiveMetrics: 'comprehensiveMetrics',
  customShowInfo: 'customShowInfo',
  customShowInstallation: 'customShowInstallation',
  skybrushShowInstallation: 'skybrushShowInstallation',
  importShow: 'importShow',
  importCustomShow: 'importCustomShow',
  showPlots: 'showPlots',
  sourceShowDownload: 'sourceShowDownload',
  rawShowDownload: 'rawShowDownload',
  processedShowDownload: 'processedShowDownload',
  customShowImage: 'customShowImage',
  customShowSource: 'customShowSource',
  staticPlotsBase: 'staticPlotsBase',
  swarmTrajectoryBase: 'swarmTrajectoryBase',
  swarmTrajectoryProject: 'swarmTrajectoryProject',
  swarmTrajectoryProjectRoutes: 'swarmTrajectoryProjectRoutes',
  swarmTrajectoryProjectSource: 'swarmTrajectoryProjectSource',
  swarmTrajectoryStatus: 'swarmTrajectoryStatus',
  swarmTrajectoryValidation: 'swarmTrajectoryValidation',
  swarmTrajectoryPreview: 'swarmTrajectoryPreview',
  swarmTrajectoryElevationBatch: 'swarmTrajectoryElevationBatch',
  swarmTrajectoryPolicy: 'swarmTrajectoryPolicy',
  swarmTrajectoryProcess: 'swarmTrajectoryProcess',
  swarmTrajectoryProcessJobs: 'swarmTrajectoryProcessJobs',
  swarmTrajectoryClearProcessed: 'swarmTrajectoryClearProcessed',
  simurghStatus: 'simurghStatus',
  simurghPolicy: 'simurghPolicy',
  simurghTools: 'simurghTools',
  simurghToolCandidates: 'simurghToolCandidates',
  simurghContext: 'simurghContext',
  simurghSessions: 'simurghSessions',
  simurghAudit: 'simurghAudit',
  simurghActionRuns: 'simurghActionRuns',
  simurghAssistantTurns: 'simurghAssistantTurns',
  simurghAssistantTurnsStream: 'simurghAssistantTurnsStream',
  simurghRuntimeSettings: 'simurghRuntimeSettings',
  simurghProviderCredentials: 'simurghProviderCredentials',
  logsBase: 'logsBase',
  sarBase: 'sarBase',
});

export const GCS_ROUTES = Object.freeze({
  [GCS_ROUTE_KEYS.systemHealth]: '/api/v1/system/health',
  [GCS_ROUTE_KEYS.stationRecovery]: '/api/v1/system/recovery',
  [GCS_ROUTE_KEYS.authStatus]: '/api/v1/auth/status',
  [GCS_ROUTE_KEYS.authLogin]: '/api/v1/auth/login',
  [GCS_ROUTE_KEYS.authLogout]: '/api/v1/auth/logout',
  [GCS_ROUTE_KEYS.authMe]: '/api/v1/auth/me',
  [GCS_ROUTE_KEYS.authMePassword]: '/api/v1/auth/me/password',
  [GCS_ROUTE_KEYS.authUsers]: '/api/v1/auth/users',
  [GCS_ROUTE_KEYS.authTokens]: '/api/v1/auth/tokens',
  [GCS_ROUTE_KEYS.fleetTelemetry]: '/api/v1/fleet/telemetry',
  [GCS_ROUTE_KEYS.fleetHeartbeats]: '/api/v1/fleet/heartbeats',
  [GCS_ROUTE_KEYS.fleetNodeBootStatus]: '/api/v1/fleet/node-boot-status',
  [GCS_ROUTE_KEYS.fleetCandidates]: '/api/v1/fleet/candidates',
  [GCS_ROUTE_KEYS.fleetNetworkStatus]: '/api/v1/fleet/network-status',
  [GCS_ROUTE_KEYS.fleetConfig]: '/api/v1/config/fleet',
  [GCS_ROUTE_KEYS.projectLibrary]: '/api/v1/system/projects',
  [GCS_ROUTE_KEYS.saveFleetConfig]: '/api/v1/config/fleet',
  [GCS_ROUTE_KEYS.validateFleetConfig]: '/api/v1/config/fleet/validation',
  [GCS_ROUTE_KEYS.dronePositions]: '/api/v1/config/fleet/trajectory-start-positions',
  [GCS_ROUTE_KEYS.trajectoryFirstRow]: '/api/v1/config/fleet/trajectory-start-positions',
  [GCS_ROUTE_KEYS.swarmConfig]: '/api/v1/config/swarm',
  [GCS_ROUTE_KEYS.saveSwarmConfig]: '/api/v1/config/swarm',
  [GCS_ROUTE_KEYS.commandSubmit]: '/api/v1/commands',
  [GCS_ROUTE_KEYS.commandStatus]: '/api/v1/commands',
  [GCS_ROUTE_KEYS.recentCommands]: '/api/v1/commands/recent',
  [GCS_ROUTE_KEYS.activeCommands]: '/api/v1/commands/active',
  [GCS_ROUTE_KEYS.commandStatistics]: '/api/v1/commands/statistics',
  [GCS_ROUTE_KEYS.precisionMovePolicy]: '/api/v1/commands/policy/precision-move',
  [GCS_ROUTE_KEYS.px4ParamsBase]: '/api/v1/px4-params',
  [GCS_ROUTE_KEYS.px4ParamsPolicy]: '/api/v1/px4-params/policy',
  [GCS_ROUTE_KEYS.px4ParamsProfiles]: '/api/v1/px4-params/profiles',
  [GCS_ROUTE_KEYS.px4ParamsSnapshots]: '/api/v1/px4-params/snapshots',
  [GCS_ROUTE_KEYS.px4ParamsPatchJobs]: '/api/v1/px4-params/patch-jobs',
  [GCS_ROUTE_KEYS.gitStatus]: '/api/v1/git/status',
  [GCS_ROUTE_KEYS.fleetGitSync]: '/api/v1/fleet/git-sync',
  [GCS_ROUTE_KEYS.fleetGitSyncDryRun]: '/api/v1/fleet/git-sync/dry-run',
  [GCS_ROUTE_KEYS.fleetGitSyncApply]: '/api/v1/fleet/git-sync/apply',
  [GCS_ROUTE_KEYS.fleetSidecars]: '/api/v1/fleet/sidecars',
  [GCS_ROUTE_KEYS.connectivityProfile]: '/api/v1/fleet/sidecars/connectivity/profile',
  [GCS_ROUTE_KEYS.origin]: '/api/v1/origin',
  [GCS_ROUTE_KEYS.setOrigin]: '/api/v1/origin',
  [GCS_ROUTE_KEYS.globalOrigin]: '/api/v1/navigation/global-origin',
  [GCS_ROUTE_KEYS.elevation]: '/api/v1/origin/elevation',
  [GCS_ROUTE_KEYS.originForDrone]: '/api/v1/origin/bootstrap',
  [GCS_ROUTE_KEYS.positionDeviations]: '/api/v1/origin/deviations',
  [GCS_ROUTE_KEYS.computeOrigin]: '/api/v1/origin/compute',
  [GCS_ROUTE_KEYS.originShowSlots]: '/api/v1/origin/show-slots',
  [GCS_ROUTE_KEYS.desiredLaunchPositions]: '/api/v1/origin/launch-positions',
  [GCS_ROUTE_KEYS.gcsConfig]: '/api/v1/system/gcs-config',
  [GCS_ROUTE_KEYS.gcsConfigApply]: '/api/v1/system/gcs-config/apply',
  [GCS_ROUTE_KEYS.envRegistry]: '/api/v1/system/env/registry',
  [GCS_ROUTE_KEYS.gcsEnv]: '/api/v1/system/env/gcs',
  [GCS_ROUTE_KEYS.gcsEnvApply]: '/api/v1/system/env/gcs/apply',
  [GCS_ROUTE_KEYS.fleetEnvPlan]: '/api/v1/system/env/fleet/plan',
  [GCS_ROUTE_KEYS.fleetNodeEnv]: '/api/v1/system/env/fleet/nodes',
  [GCS_ROUTE_KEYS.systemRuntimeUpdate]: '/api/v1/system/runtime-update',
  [GCS_ROUTE_KEYS.systemRuntimeStatus]: '/api/v1/system/runtime-status',
  [GCS_ROUTE_KEYS.sitlControlPolicy]: '/api/v1/system/sitl/policy',
  [GCS_ROUTE_KEYS.sitlControlHost]: '/api/v1/system/sitl/host',
  [GCS_ROUTE_KEYS.sitlControlImages]: '/api/v1/system/sitl/images',
  [GCS_ROUTE_KEYS.sitlControlImageRelease]: '/api/v1/system/sitl/images/release',
  [GCS_ROUTE_KEYS.sitlControlInstances]: '/api/v1/system/sitl/instances',
  [GCS_ROUTE_KEYS.sitlControlInstanceActions]: '/api/v1/system/sitl/instances/actions',
  [GCS_ROUTE_KEYS.sitlControlReconcile]: '/api/v1/system/sitl/reconcile',
  [GCS_ROUTE_KEYS.sitlControlOperations]: '/api/v1/system/sitl/operations',
  [GCS_ROUTE_KEYS.networkInfo]: '/api/v1/fleet/network-details',
  [GCS_ROUTE_KEYS.swarmLeaders]: '/api/v1/swarm-trajectories/leaders',
  [GCS_ROUTE_KEYS.showInfo]: '/api/v1/shows/skybrush',
  [GCS_ROUTE_KEYS.showWorkspace]: '/api/v1/shows/skybrush/workspace',
  [GCS_ROUTE_KEYS.showOperationStatus]: '/api/v1/shows/operation/status',
  [GCS_ROUTE_KEYS.comprehensiveMetrics]: '/api/v1/shows/skybrush/metrics',
  [GCS_ROUTE_KEYS.customShowInfo]: '/api/v1/shows/custom',
  [GCS_ROUTE_KEYS.customShowInstallation]: '/api/v1/shows/custom/installation',
  [GCS_ROUTE_KEYS.skybrushShowInstallation]: '/api/v1/shows/skybrush/installation',
  [GCS_ROUTE_KEYS.importShow]: '/api/v1/shows/skybrush/import',
  [GCS_ROUTE_KEYS.importCustomShow]: '/api/v1/shows/custom/import',
  [GCS_ROUTE_KEYS.showPlots]: '/api/v1/shows/skybrush/plots',
  [GCS_ROUTE_KEYS.sourceShowDownload]: '/api/v1/shows/skybrush/archives/source',
  [GCS_ROUTE_KEYS.rawShowDownload]: '/api/v1/shows/skybrush/archives/raw',
  [GCS_ROUTE_KEYS.processedShowDownload]: '/api/v1/shows/skybrush/archives/processed',
  [GCS_ROUTE_KEYS.customShowImage]: '/api/v1/shows/custom/preview',
  [GCS_ROUTE_KEYS.customShowSource]: '/api/v1/shows/custom/source',
  [GCS_ROUTE_KEYS.staticPlotsBase]: '/api/v1/swarm-trajectories/plots',
  [GCS_ROUTE_KEYS.swarmTrajectoryBase]: '/api/v1/swarm-trajectories',
  [GCS_ROUTE_KEYS.swarmTrajectoryProject]: '/api/v1/swarm-trajectories/project',
  [GCS_ROUTE_KEYS.swarmTrajectoryProjectRoutes]: '/api/v1/swarm-trajectories/project/routes',
  [GCS_ROUTE_KEYS.swarmTrajectoryProjectSource]: '/api/v1/swarm-trajectories/project/source',
  [GCS_ROUTE_KEYS.swarmTrajectoryStatus]: '/api/v1/swarm-trajectories/status',
  [GCS_ROUTE_KEYS.swarmTrajectoryValidation]: '/api/v1/swarm-trajectories/validate',
  [GCS_ROUTE_KEYS.swarmTrajectoryPreview]: '/api/v1/swarm-trajectories/preview',
  [GCS_ROUTE_KEYS.swarmTrajectoryElevationBatch]: '/api/v1/swarm-trajectories/elevation/batch',
  [GCS_ROUTE_KEYS.swarmTrajectoryPolicy]: '/api/v1/swarm-trajectories/policy',
  [GCS_ROUTE_KEYS.swarmTrajectoryProcess]: '/api/v1/swarm-trajectories/process',
  [GCS_ROUTE_KEYS.swarmTrajectoryProcessJobs]: '/api/v1/swarm-trajectories/process/jobs',
  [GCS_ROUTE_KEYS.swarmTrajectoryClearProcessed]: '/api/v1/swarm-trajectories/clear-processed',
  [GCS_ROUTE_KEYS.simurghStatus]: '/api/v1/simurgh/status',
  [GCS_ROUTE_KEYS.simurghPolicy]: '/api/v1/simurgh/policy',
  [GCS_ROUTE_KEYS.simurghTools]: '/api/v1/simurgh/tools',
  [GCS_ROUTE_KEYS.simurghToolCandidates]: '/api/v1/simurgh/tool-candidates',
  [GCS_ROUTE_KEYS.simurghContext]: '/api/v1/simurgh/context',
  [GCS_ROUTE_KEYS.simurghSessions]: '/api/v1/simurgh/sessions',
  [GCS_ROUTE_KEYS.simurghAudit]: '/api/v1/simurgh/audit',
  [GCS_ROUTE_KEYS.simurghActionRuns]: '/api/v1/simurgh/action-runs',
  [GCS_ROUTE_KEYS.simurghAssistantTurns]: '/api/v1/simurgh/assistant/turns',
  [GCS_ROUTE_KEYS.simurghAssistantTurnsStream]: '/api/v1/simurgh/assistant/turns/stream',
  [GCS_ROUTE_KEYS.simurghRuntimeSettings]: '/api/v1/simurgh/runtime-settings',
  [GCS_ROUTE_KEYS.simurghProviderCredentials]: '/api/v1/simurgh/provider-credentials',
  [GCS_ROUTE_KEYS.logsBase]: '/api/logs',
  [GCS_ROUTE_KEYS.sarBase]: '/api/sar',
});

export const GCS_WS_ROUTES = Object.freeze({
  telemetry: '/ws/telemetry',
  heartbeats: '/ws/heartbeats',
  gitStatus: '/ws/git-status',
});

const ROUTE_KEY_BY_PATH = Object.freeze({
  '/ping': GCS_ROUTE_KEYS.systemHealth,
  '/health': GCS_ROUTE_KEYS.systemHealth,
  '/api/v1/system/health': GCS_ROUTE_KEYS.systemHealth,
  '/api/v1/auth/status': GCS_ROUTE_KEYS.authStatus,
  '/api/v1/auth/login': GCS_ROUTE_KEYS.authLogin,
  '/api/v1/auth/logout': GCS_ROUTE_KEYS.authLogout,
  '/api/v1/auth/me': GCS_ROUTE_KEYS.authMe,
  '/api/v1/auth/me/password': GCS_ROUTE_KEYS.authMePassword,
  '/api/v1/auth/users': GCS_ROUTE_KEYS.authUsers,
  '/api/v1/auth/tokens': GCS_ROUTE_KEYS.authTokens,
  '/api/v1/fleet/telemetry': GCS_ROUTE_KEYS.fleetTelemetry,
  '/api/v1/fleet/heartbeats': GCS_ROUTE_KEYS.fleetHeartbeats,
  '/api/v1/fleet/node-boot-status': GCS_ROUTE_KEYS.fleetNodeBootStatus,
  '/api/v1/fleet/candidates': GCS_ROUTE_KEYS.fleetCandidates,
  '/api/v1/fleet/network-status': GCS_ROUTE_KEYS.fleetNetworkStatus,
  '/api/v1/config/fleet': GCS_ROUTE_KEYS.fleetConfig,
  '/api/v1/config/fleet/validation': GCS_ROUTE_KEYS.validateFleetConfig,
  '/api/v1/config/fleet/trajectory-start-positions': GCS_ROUTE_KEYS.dronePositions,
  '/api/v1/config/swarm': GCS_ROUTE_KEYS.swarmConfig,
  '/api/v1/commands': GCS_ROUTE_KEYS.commandSubmit,
  '/api/v1/commands/policy/precision-move': GCS_ROUTE_KEYS.precisionMovePolicy,
  '/api/v1/px4-params': GCS_ROUTE_KEYS.px4ParamsBase,
  '/api/v1/px4-params/policy': GCS_ROUTE_KEYS.px4ParamsPolicy,
  '/api/v1/px4-params/profiles': GCS_ROUTE_KEYS.px4ParamsProfiles,
  '/api/v1/px4-params/snapshots': GCS_ROUTE_KEYS.px4ParamsSnapshots,
  '/api/v1/px4-params/patch-jobs': GCS_ROUTE_KEYS.px4ParamsPatchJobs,
  '/api/v1/commands/recent': GCS_ROUTE_KEYS.recentCommands,
  '/api/v1/commands/active': GCS_ROUTE_KEYS.activeCommands,
  '/api/v1/commands/statistics': GCS_ROUTE_KEYS.commandStatistics,
  '/api/v1/git/status': GCS_ROUTE_KEYS.gitStatus,
  '/api/v1/fleet/git-sync': GCS_ROUTE_KEYS.fleetGitSync,
  '/api/v1/fleet/git-sync/dry-run': GCS_ROUTE_KEYS.fleetGitSyncDryRun,
  '/api/v1/fleet/git-sync/apply': GCS_ROUTE_KEYS.fleetGitSyncApply,
  '/api/v1/fleet/sidecars': GCS_ROUTE_KEYS.fleetSidecars,
  '/api/v1/fleet/sidecars/connectivity/profile': GCS_ROUTE_KEYS.connectivityProfile,
  '/api/v1/origin': GCS_ROUTE_KEYS.origin,
  '/api/v1/navigation/global-origin': GCS_ROUTE_KEYS.globalOrigin,
  '/api/v1/origin/elevation': GCS_ROUTE_KEYS.elevation,
  '/api/v1/origin/bootstrap': GCS_ROUTE_KEYS.originForDrone,
  '/api/v1/origin/deviations': GCS_ROUTE_KEYS.positionDeviations,
  '/api/v1/origin/compute': GCS_ROUTE_KEYS.computeOrigin,
  '/api/v1/origin/show-slots': GCS_ROUTE_KEYS.originShowSlots,
  '/api/v1/origin/launch-positions': GCS_ROUTE_KEYS.desiredLaunchPositions,
  '/api/v1/system/gcs-config': GCS_ROUTE_KEYS.gcsConfig,
  '/api/v1/system/gcs-config/apply': GCS_ROUTE_KEYS.gcsConfigApply,
  '/api/v1/system/env/registry': GCS_ROUTE_KEYS.envRegistry,
  '/api/v1/system/env/gcs': GCS_ROUTE_KEYS.gcsEnv,
  '/api/v1/system/env/gcs/apply': GCS_ROUTE_KEYS.gcsEnvApply,
  '/api/v1/system/env/fleet/plan': GCS_ROUTE_KEYS.fleetEnvPlan,
  '/api/v1/system/env/fleet/nodes': GCS_ROUTE_KEYS.fleetNodeEnv,
  '/api/v1/system/runtime-update': GCS_ROUTE_KEYS.systemRuntimeUpdate,
  '/api/v1/system/runtime-status': GCS_ROUTE_KEYS.systemRuntimeStatus,
  '/api/v1/system/sitl/policy': GCS_ROUTE_KEYS.sitlControlPolicy,
  '/api/v1/system/sitl/host': GCS_ROUTE_KEYS.sitlControlHost,
  '/api/v1/system/sitl/images': GCS_ROUTE_KEYS.sitlControlImages,
  '/api/v1/system/sitl/images/release': GCS_ROUTE_KEYS.sitlControlImageRelease,
  '/api/v1/system/sitl/instances': GCS_ROUTE_KEYS.sitlControlInstances,
  '/api/v1/system/sitl/instances/actions': GCS_ROUTE_KEYS.sitlControlInstanceActions,
  '/api/v1/system/sitl/reconcile': GCS_ROUTE_KEYS.sitlControlReconcile,
  '/api/v1/system/sitl/operations': GCS_ROUTE_KEYS.sitlControlOperations,
  '/api/v1/fleet/network-details': GCS_ROUTE_KEYS.networkInfo,
  '/api/v1/swarm-trajectories/leaders': GCS_ROUTE_KEYS.swarmLeaders,
  '/api/v1/shows/skybrush': GCS_ROUTE_KEYS.showInfo,
  '/api/v1/shows/skybrush/workspace': GCS_ROUTE_KEYS.showWorkspace,
  '/api/v1/shows/operation/status': GCS_ROUTE_KEYS.showOperationStatus,
  '/api/v1/shows/skybrush/metrics': GCS_ROUTE_KEYS.comprehensiveMetrics,
  '/api/v1/shows/custom': GCS_ROUTE_KEYS.customShowInfo,
  '/api/v1/shows/custom/installation': GCS_ROUTE_KEYS.customShowInstallation,
  '/api/v1/shows/skybrush/installation': GCS_ROUTE_KEYS.skybrushShowInstallation,
  '/api/v1/shows/skybrush/import': GCS_ROUTE_KEYS.importShow,
  '/api/v1/shows/custom/import': GCS_ROUTE_KEYS.importCustomShow,
  '/api/v1/shows/skybrush/plots': GCS_ROUTE_KEYS.showPlots,
  '/api/v1/shows/skybrush/archives/source': GCS_ROUTE_KEYS.sourceShowDownload,
  '/api/v1/shows/skybrush/archives/raw': GCS_ROUTE_KEYS.rawShowDownload,
  '/api/v1/shows/skybrush/archives/processed': GCS_ROUTE_KEYS.processedShowDownload,
  '/api/v1/shows/custom/preview': GCS_ROUTE_KEYS.customShowImage,
  '/api/v1/shows/custom/source': GCS_ROUTE_KEYS.customShowSource,
  '/api/v1/swarm-trajectories/plots': GCS_ROUTE_KEYS.staticPlotsBase,
  '/api/v1/swarm-trajectories': GCS_ROUTE_KEYS.swarmTrajectoryBase,
  '/api/v1/swarm-trajectories/project': GCS_ROUTE_KEYS.swarmTrajectoryProject,
  '/api/v1/swarm-trajectories/project/routes': GCS_ROUTE_KEYS.swarmTrajectoryProjectRoutes,
  '/api/v1/swarm-trajectories/project/source': GCS_ROUTE_KEYS.swarmTrajectoryProjectSource,
  '/api/v1/swarm-trajectories/status': GCS_ROUTE_KEYS.swarmTrajectoryStatus,
  '/api/v1/swarm-trajectories/validate': GCS_ROUTE_KEYS.swarmTrajectoryValidation,
  '/api/v1/swarm-trajectories/preview': GCS_ROUTE_KEYS.swarmTrajectoryPreview,
  '/api/v1/swarm-trajectories/elevation/batch': GCS_ROUTE_KEYS.swarmTrajectoryElevationBatch,
  '/api/v1/swarm-trajectories/policy': GCS_ROUTE_KEYS.swarmTrajectoryPolicy,
  '/api/v1/swarm-trajectories/process': GCS_ROUTE_KEYS.swarmTrajectoryProcess,
  '/api/v1/swarm-trajectories/process/jobs': GCS_ROUTE_KEYS.swarmTrajectoryProcessJobs,
  '/api/v1/swarm-trajectories/clear-processed': GCS_ROUTE_KEYS.swarmTrajectoryClearProcessed,
  '/api/v1/simurgh/status': GCS_ROUTE_KEYS.simurghStatus,
  '/api/v1/simurgh/policy': GCS_ROUTE_KEYS.simurghPolicy,
  '/api/v1/simurgh/tools': GCS_ROUTE_KEYS.simurghTools,
  '/api/v1/simurgh/tool-candidates': GCS_ROUTE_KEYS.simurghToolCandidates,
  '/api/v1/simurgh/context': GCS_ROUTE_KEYS.simurghContext,
  '/api/v1/simurgh/sessions': GCS_ROUTE_KEYS.simurghSessions,
  '/api/v1/simurgh/audit': GCS_ROUTE_KEYS.simurghAudit,
  '/api/v1/simurgh/action-runs': GCS_ROUTE_KEYS.simurghActionRuns,
  '/api/v1/simurgh/assistant/turns': GCS_ROUTE_KEYS.simurghAssistantTurns,
  '/api/v1/simurgh/assistant/turns/stream': GCS_ROUTE_KEYS.simurghAssistantTurnsStream,
  '/api/v1/simurgh/runtime-settings': GCS_ROUTE_KEYS.simurghRuntimeSettings,
  '/api/v1/simurgh/provider-credentials': GCS_ROUTE_KEYS.simurghProviderCredentials,
});

export function resolveGcsRoute(routeOrPath) {
  if (!routeOrPath) {
    return routeOrPath;
  }

  if (typeof routeOrPath === 'string') {
    if (GCS_ROUTES[routeOrPath]) {
      return GCS_ROUTES[routeOrPath];
    }

    const [base, query = null] = routeOrPath.split('?');
    if (GCS_ROUTES[base]) {
      return query !== null ? `${GCS_ROUTES[base]}?${query}` : GCS_ROUTES[base];
    }
  }

  return routeOrPath;
}

export function resolveGcsRouteKey(routeOrPath) {
  if (!routeOrPath || typeof routeOrPath !== 'string') {
    return null;
  }

  if (GCS_ROUTES[routeOrPath]) {
    return routeOrPath;
  }

  const [path] = routeOrPath.split('?');
  if (GCS_ROUTES[path]) {
    return path;
  }
  return ROUTE_KEY_BY_PATH[path] || null;
}

export function buildGcsUrl(routeOrPath) {
  const path = resolveGcsRoute(routeOrPath);
  if (typeof path === 'string' && ABSOLUTE_URL_PATTERN.test(path)) {
    return path;
  }
  return `${getBackendURL()}${path}`;
}

export function buildGcsWebSocketUrl(path) {
  if (typeof path === 'string' && ABSOLUTE_WS_URL_PATTERN.test(path)) {
    return path;
  }

  const base = new URL(getBackendURL());
  base.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:';
  base.pathname = path.startsWith('/') ? path : `/${path}`;
  base.search = '';
  base.hash = '';
  return base.toString();
}

let currentCsrfToken = null;

export function setGcsCsrfToken(token) {
  currentCsrfToken = token || null;
}

function withGcsAuthConfig(config = {}, method = 'GET') {
  const normalizedMethod = String(method || 'GET').toUpperCase();
  const headers = {
    ...(config.headers || {}),
  };

  if (!['GET', 'HEAD', 'OPTIONS'].includes(normalizedMethod) && currentCsrfToken && !headers['X-MDS-CSRF-Token']) {
    headers['X-MDS-CSRF-Token'] = currentCsrfToken;
  }

  const authConfig = {
    ...config,
    withCredentials: true,
  };
  if (Object.keys(headers).length > 0) {
    authConfig.headers = headers;
  }
  return authConfig;
}

function readFleetOpsMutationToken() {
  if (typeof window === 'undefined') {
    return '';
  }
  try {
    return window.sessionStorage?.getItem('fleetOpsMutationToken') || '';
  } catch (error) {
    return '';
  }
}

function withFleetOpsMutationToken(config = {}) {
  const token = readFleetOpsMutationToken();
  if (!token) {
    return config;
  }
  return {
    ...config,
    headers: {
      ...(config.headers || {}),
      'x-fleet-ops-token': token,
    },
  };
}

export function buildTelemetryWebSocketUrl() {
  return buildGcsWebSocketUrl(GCS_WS_ROUTES.telemetry);
}

export function buildHeartbeatWebSocketUrl() {
  return buildGcsWebSocketUrl(GCS_WS_ROUTES.heartbeats);
}

export function buildGitStatusWebSocketUrl() {
  return buildGcsWebSocketUrl(GCS_WS_ROUTES.gitStatus);
}

export function buildLogsUrl(suffix = '') {
  return buildGcsUrl(`${GCS_ROUTES[GCS_ROUTE_KEYS.logsBase]}${suffix}`);
}

export function buildSarUrl(suffix = '') {
  return buildGcsUrl(`${GCS_ROUTES[GCS_ROUTE_KEYS.sarBase]}${suffix}`);
}

function showArtifactUrl(path, workspace, params = {}) {
  const query = new URLSearchParams(params);
  if (workspace?.source === 'project') {
    query.set('view', 'design');
    query.set('project_id', workspace.project_id);
    query.set('show_revision', workspace.show_revision);
  }
  const url = buildGcsUrl(path);
  return query.toString() ? `${url}?${query}` : url;
}

export function buildCustomShowPreviewUrl(info, theme, refresh) {
  const params = info.source === 'project' ? { theme }
    : { theme, revision: info.sha256 || '', refresh };
  return showArtifactUrl(GCS_ROUTE_KEYS.customShowImage, info, params);
}

export function buildCustomShowSourceUrl(info) {
  return showArtifactUrl(GCS_ROUTE_KEYS.customShowSource, info);
}

export function buildShowPlotUrl(filename = '', workspace) {
  const base = GCS_ROUTES[GCS_ROUTE_KEYS.showPlots];
  return showArtifactUrl(filename ? `${base}/${encodeURIComponent(filename)}` : base, workspace);
}

export function buildShowDownloadUrl(type = 'raw', workspace) {
  const routes = { source: GCS_ROUTE_KEYS.sourceShowDownload, raw: GCS_ROUTE_KEYS.rawShowDownload,
    processed: GCS_ROUTE_KEYS.processedShowDownload };
  return showArtifactUrl(routes[type] || routes.raw, workspace);
}

export function buildStaticPlotUrl(filename) {
  return buildGcsUrl(`${GCS_ROUTES[GCS_ROUTE_KEYS.staticPlotsBase]}/${encodeURIComponent(filename)}`);
}

export function buildSwarmTrajectoryUrl(suffix = '') {
  return buildGcsUrl(`${GCS_ROUTES[GCS_ROUTE_KEYS.swarmTrajectoryBase]}${suffix}`);
}

export function unwrapFleetTelemetryPayload(payload) {
  if (payload && typeof payload === 'object' && payload.telemetry && typeof payload.telemetry === 'object') {
    return payload.telemetry;
  }
  return payload || {};
}

export function unwrapSwarmConfigPayload(payload) {
  if (Array.isArray(payload)) {
    return payload;
  }
  if (payload && typeof payload === 'object' && Array.isArray(payload.assignments)) {
    return payload.assignments;
  }
  return [];
}

export async function fetchGcsResource(routeOrPath, config = {}) {
  return axios.get(buildGcsUrl(routeOrPath), withGcsAuthConfig(config, 'GET'));
}

export async function fetchBlobGcsResource(routeOrPath, config = {}) {
  return axios.get(buildGcsUrl(routeOrPath), withGcsAuthConfig({
    ...config,
    responseType: config.responseType || 'blob',
  }, 'GET'));
}

function projectImportPath(id) {
  return `${GCS_ROUTES[GCS_ROUTE_KEYS.projectLibrary]}/imports/${encodeURIComponent(id)}`;
}

export const PROJECT_TRANSFER_LIMIT_MIB = 256;

export function importProjectCopy(id, file, reviewedDigest) {
  return postGcsResource(projectImportPath(id), file, {
    headers: { 'Content-Type': 'application/zip', ...(reviewedDigest && { 'If-Match': `"bundle:${reviewedDigest}"` }) }, timeout: 0,
  });
}

const workspacePath = GCS_ROUTES[GCS_ROUTE_KEYS.projectLibrary] + '/current';

export function getCurrentProject(signal) {
  return fetchGcsResource(workspacePath, { signal, timeout: 8000 });
}

const projectProfilesPath = workspacePath + '/parameter-profiles';

export function listProjectParameterProfiles() {
  return fetchGcsResource(projectProfilesPath, { timeout: 8000 });
}

export function getProjectParameterProfile(id) {
  return fetchGcsResource(`${projectProfilesPath}/${encodeURIComponent(id)}`, { timeout: 8000 });
}

export function saveProjectParameterProfile(id, payload) {
  return putGcsResource(`${projectProfilesPath}/${encodeURIComponent(id)}`, payload, { timeout: 12000 });
}

export function getProjectSettingsPreset(signal, scope) {
  const suffix = scope ? `?scope=${encodeURIComponent(scope)}` : '';
  return fetchGcsResource(`${workspacePath}/settings-preset${suffix}`, { signal, timeout: 8000 });
}

export function getSettingsUpgrade(scope, signal) {
  return fetchGcsResource(`${workspacePath}/settings-preset/upgrade-comparison`, { signal, timeout: 8000, params: { scope } });
}

export function getModeSettingsPreset(mode, scope, signal) {
  return fetchGcsResource(`${workspacePath}/settings-preset/comparison/${encodeURIComponent(mode)}`,
    { signal, timeout: 8000, params: { scope } });
}

export function saveProjectSettingsPreset(payload, signal, scope) {
  const suffix = scope ? `?scope=${encodeURIComponent(scope)}` : '';
  return putGcsResource(`${workspacePath}/settings-preset${suffix}`, payload, { signal, timeout: 12000 });
}

export function getReceiverSettingsPreset(hwId, signal) {
  return fetchGcsResource(`${workspacePath}/settings-preset/receiver/${encodeURIComponent(hwId)}`, { signal, timeout: 8000 });
}

export function stageReceiverSettingsPreset(hwId, payload, signal) {
  return putGcsResource(`${workspacePath}/settings-preset/receiver/${encodeURIComponent(hwId)}`, payload, { signal, timeout: 12000 });
}

export function removeReceiverSettingsPreset(hwId, stageId, signal) {
  return deleteGcsResource(`${workspacePath}/settings-preset/receiver/${encodeURIComponent(hwId)}`, {
    headers: { 'If-Match': `"${stageId}"` }, signal, timeout: 12000,
  });
}

export function selectCurrentProject(projectId, tag, candidateTag, signal) {
  return putGcsResource(workspacePath, { project_id: projectId, ...(candidateTag && { candidate_etag: candidateTag }) }, {
    signal, headers: { 'If-Match': tag }, timeout: 12000,
  });
}

export function previewProjectBackup(file, signal) {
  return postGcsResource(GCS_ROUTES[GCS_ROUTE_KEYS.projectLibrary] + '/import-preview', file, {
    signal, headers: { 'Content-Type': 'application/zip' }, timeout: 0,
  });
}

export function getProjectImport(id, reviewedDigest) {
  return fetchGcsResource(projectImportPath(id), { timeout: 8000, ...(reviewedDigest && { headers: { 'If-Match': `"bundle:${reviewedDigest}"` } }) });
}

export function downloadProjectBundle(id, signal) {
  const path = `${GCS_ROUTES[GCS_ROUTE_KEYS.projectLibrary]}/${encodeURIComponent(id)}/bundle`;
  return fetchBlobGcsResource(path, { signal, timeout: 0 });
}

function savedProjectPath(id, action) {
  return `${GCS_ROUTES[GCS_ROUTE_KEYS.projectLibrary]}/${encodeURIComponent(id)}/${action}`;
}

export function getSavedConfiguration(id, signal) {
  return fetchGcsResource(savedProjectPath(id, 'configuration'), { signal, timeout: 8000 });
}

export function saveProjectConfiguration(id, configuration, tag) {
  return putGcsResource(savedProjectPath(id, 'configuration'), configuration, {
    headers: { 'If-Match': tag }, timeout: 12000,
  });
}

export async function postGcsResource(routeOrPath, payload = {}, config = {}) {
  return axios.post(buildGcsUrl(routeOrPath), payload, withGcsAuthConfig(config, 'POST'));
}

export async function getSmartSwarmRuntimePreview(config = {}) {
  return fetchGcsResource('/api/v1/swarm/runtime/preview', config);
}

export async function startSmartSwarmRuntime(payload, config = {}) {
  return postGcsResource('/api/v1/swarm/runtime/start', payload, config);
}

function withGcsFetchConfig(config = {}, method = 'POST') {
  const authConfig = withGcsAuthConfig(config, method);
  return {
    credentials: 'include',
    signal: authConfig.signal,
    headers: {
      ...(authConfig.headers || {}),
    },
  };
}

function parseServerSentEventBlock(block) {
  const lines = String(block || '').split(/\r?\n/);
  let event = 'message';
  const dataLines = [];
  lines.forEach((line) => {
    if (line.startsWith('event:')) {
      event = line.slice(6).trim() || 'message';
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).replace(/^ /, ''));
    }
  });
  if (!dataLines.length) {
    return null;
  }
  const dataText = dataLines.join('\n');
  let data = dataText;
  try {
    data = JSON.parse(dataText);
  } catch (error) {
    data = dataText;
  }
  return { event, data };
}

function simurghStreamErrorFromEventData(data) {
  if (typeof data === 'string') {
    return { message: data || 'Simurgh stream failed.', statusCode: undefined };
  }
  if (data && typeof data === 'object') {
    return {
      message: data.detail || data.message || data.error || 'Simurgh stream failed.',
      statusCode: data.status_code || data.statusCode,
    };
  }
  return { message: 'Simurgh stream failed.', statusCode: undefined };
}

async function readStreamError(response) {
  try {
    const payload = await response.json();
    return payload?.detail || payload?.message || `Simurgh stream failed with status ${response.status}`;
  } catch (jsonError) {
    try {
      const text = await response.text();
      return text || `Simurgh stream failed with status ${response.status}`;
    } catch (textError) {
      return `Simurgh stream failed with status ${response.status}`;
    }
  }
}

async function consumeSimurghEventStream(response, config = {}) {
  if (!response.body || typeof response.body.getReader !== 'function') {
    throw new Error('Simurgh stream response is not readable.');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let finalPayload = null;
  let lastPayload = null;

  const handleBlock = (block) => {
    const eventPayload = parseServerSentEventBlock(block);
    if (!eventPayload) {
      return;
    }
    lastPayload = eventPayload.data;
    if (typeof config.onEvent === 'function') {
      config.onEvent(eventPayload);
    }
    if (eventPayload.event === 'final') {
      finalPayload = eventPayload.data;
    } else if (eventPayload.event === 'error') {
      const streamError = simurghStreamErrorFromEventData(eventPayload.data);
      const error = new Error(streamError.message);
      error.statusCode = streamError.statusCode;
      throw error;
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split(/\r?\n\r?\n/);
    buffer = parts.pop() || '';
    parts.forEach(handleBlock);
  }

  buffer += decoder.decode();
  if (buffer.trim()) {
    handleBlock(buffer);
  }
  return { finalPayload, lastPayload };
}

export async function streamSimurghAssistantTurnResponse(payload = {}, config = {}) {
  const fetchImpl = config.fetchImpl || (typeof fetch === 'function' ? fetch : null);
  if (!fetchImpl) {
    throw new Error('Streaming fetch is not available in this browser.');
  }

  const fetchConfig = withGcsFetchConfig(config, 'POST');
  const response = await fetchImpl(buildGcsUrl(GCS_ROUTE_KEYS.simurghAssistantTurnsStream), {
    method: 'POST',
    credentials: fetchConfig.credentials,
    signal: fetchConfig.signal,
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(fetchConfig.headers || {}),
    },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const error = new Error(await readStreamError(response));
    error.statusCode = response.status;
    throw error;
  }
  const { finalPayload } = await consumeSimurghEventStream(response, config);

  if (!finalPayload) {
    throw new Error('Simurgh stream ended before a final answer was received.');
  }
  return { data: finalPayload };
}

export async function putGcsResource(routeOrPath, payload = {}, config = {}) {
  return axios.put(buildGcsUrl(routeOrPath), payload, withGcsAuthConfig(config, 'PUT'));
}

export async function patchGcsResource(routeOrPath, payload = {}, config = {}) {
  return axios.patch(buildGcsUrl(routeOrPath), payload, withGcsAuthConfig(config, 'PATCH'));
}

export async function deleteGcsResource(routeOrPath, config = {}) {
  return axios.delete(buildGcsUrl(routeOrPath), withGcsAuthConfig(config, 'DELETE'));
}

export async function getAuthStatusResponse(config = {}) {
  const response = await fetchGcsResource(GCS_ROUTE_KEYS.authStatus, config);
  if (response?.data?.csrf_token) {
    setGcsCsrfToken(response.data.csrf_token);
  }
  return response;
}

export async function loginResponse(payload, config = {}) {
  const response = await postGcsResource(GCS_ROUTE_KEYS.authLogin, payload, config);
  if (response?.data?.csrf_token) {
    setGcsCsrfToken(response.data.csrf_token);
  }
  return response;
}

export async function logoutResponse(config = {}) {
  const response = await postGcsResource(GCS_ROUTE_KEYS.authLogout, {}, config);
  setGcsCsrfToken(null);
  return response;
}

export async function changeOwnPasswordResponse(payload, config = {}) {
  return patchGcsResource(GCS_ROUTE_KEYS.authMePassword, payload, config);
}

export async function listAuthUsersResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.authUsers, config);
}

export async function createAuthUserResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.authUsers, payload, config);
}

export async function updateAuthUserResponse(username, payload, config = {}) {
  return patchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.authUsers]}/${encodeURIComponent(username)}`, payload, config);
}

export async function listAuthTokensResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.authTokens, config);
}

export async function createAuthTokenResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.authTokens, payload, config);
}

export async function revokeAuthTokenResponse(tokenId, config = {}) {
  return postGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.authTokens]}/${encodeURIComponent(tokenId)}/revoke`, {}, config);
}

export async function getFleetTelemetryResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetTelemetry, config);
}

export async function getFleetConfigResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetConfig, config);
}

export async function getFleetHeartbeatsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetHeartbeats, config);
}

export async function getFleetNodeBootStatusResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetNodeBootStatus, config);
}

export async function saveFleetConfigResponse(payload, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.saveFleetConfig, payload, config);
}

export async function validateFleetConfigResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.validateFleetConfig, payload, config);
}

export async function getSwarmConfigResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmConfig, config);
}

export async function saveSwarmConfigResponse(payload, { commit = false, revision = '', acknowledgedUnavailableIds = [], requireInactiveHwIds = [], ...config } = {}) {
  const payloadBody = {
    version: 1,
    assignments: payload,
  };
  if (revision) payloadBody.revision = revision;
  if (acknowledgedUnavailableIds.length) payloadBody.acknowledged_unavailable_hw_ids = acknowledgedUnavailableIds;
  if (requireInactiveHwIds.length) payloadBody.require_inactive_hw_ids = requireInactiveHwIds;
  return putGcsResource(GCS_ROUTE_KEYS.saveSwarmConfig, payloadBody, {
    ...config,
    params: {
      ...(config.params || {}),
      commit: commit ? 'true' : 'false',
    },
  });
}

export function previewSwarmCaptureResponse(payload, config = {}) {
  return postGcsResource('/api/v1/config/swarm/capture-preview', payload, { timeout: 15000, ...config });
}

export function getSwarmDesignStatusResponse(config = {}) {
  return fetchGcsResource('/api/v1/config/swarm/status', config);
}

export async function getUnifiedGitStatusResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.gitStatus, config);
}

export async function submitCommandResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.commandSubmit, payload, config);
}

export async function getCommandStatusResponse(commandId, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.commandStatus]}/${encodeURIComponent(commandId)}`, config);
}

export async function getRecentCommandsResponse(
  { limit = 8, status = null, missionType = null } = {},
  config = {}
) {
  return fetchGcsResource(GCS_ROUTE_KEYS.recentCommands, {
    ...config,
    params: {
      limit,
      ...(status ? { status } : {}),
      ...(missionType !== null && missionType !== undefined ? { mission_type: missionType } : {}),
      ...(config.params || {}),
    },
  });
}

export async function getActiveCommandsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.activeCommands, config);
}

export async function getPrecisionMovePolicyResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.precisionMovePolicy, config);
}

export async function getFleetGitSyncResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetGitSync, config);
}

export async function dryRunFleetGitSyncResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.fleetGitSyncDryRun, payload, withFleetOpsMutationToken(config));
}

export async function applyFleetGitSyncResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.fleetGitSyncApply, payload, withFleetOpsMutationToken(config));
}

export async function getFleetGitOperationResponse(id, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetGitSync]}/operations/${encodeURIComponent(id)}`, withFleetOpsMutationToken(config));
}

export async function getFleetSidecarsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.fleetSidecars, config);
}

export async function getFleetSidecarResponse(sidecar, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}`, config);
}

export async function getFleetSidecarBaselineResponse(sidecar, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/baseline`, config);
}

export async function getFleetSidecarNodeResponse(sidecar, hwId, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/nodes/${encodeURIComponent(hwId)}`, config);
}

export async function getFleetSidecarJobResponse(jobId, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/jobs/${encodeURIComponent(jobId)}`, config);
}

export async function promoteFleetSidecarDraftResponse(sidecar, payload = {}, config = {}) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/promote-draft`,
    payload,
    withFleetOpsMutationToken(config)
  );
}

export async function dryRunFleetSidecarPolicyResponse(sidecar, payload = {}, config = {}) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/policy/dry-run`,
    payload,
    withFleetOpsMutationToken(config)
  );
}

export async function applyFleetSidecarPolicyResponse(sidecar, payload = {}, config = {}) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/policy/apply`,
    payload,
    withFleetOpsMutationToken(config)
  );
}

export async function dryRunFleetSidecarReconcileResponse(sidecar, payload = {}, config = {}) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/reconcile/dry-run`,
    payload,
    withFleetOpsMutationToken(config)
  );
}

export async function reviewFleetSidecarBaselineResponse(sidecar, payload) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/baseline/review`,
    payload,
    withFleetOpsMutationToken({})
  );
}

export async function exportFleetSidecarBaselineResponse(sidecar) {
  return fetchGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/baseline/export`
  );
}

export async function saveFleetSidecarBaselineResponse(sidecar, review) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/baseline/save`,
    {
      dry_run_id: review.job_id,
      confirmation: { acknowledged_risks: true, confirmation_token: review.confirmation_token },
    },
    withFleetOpsMutationToken({})
  );
}

export async function applyFleetSidecarReconcileResponse(sidecar, payload = {}, config = {}) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.fleetSidecars]}/${encodeURIComponent(sidecar)}/reconcile/apply`,
    payload,
    withFleetOpsMutationToken(config)
  );
}

export async function getConnectivityProfileResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.connectivityProfile, config);
}

export async function updateConnectivityProfileResponse(payload = {}, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.connectivityProfile, payload, config);
}

export async function getOriginResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.origin, config);
}

export async function setOriginResponse(payload, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.setOrigin, payload, config);
}

export async function getPositionDeviationsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.positionDeviations, config);
}

export async function getDronePositionsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.dronePositions, config);
}

export async function getNetworkInfoResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.networkInfo, config);
}

export async function getGcsConfigResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.gcsConfig, config);
}

export async function saveGcsConfigResponse(payload, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.gcsConfig, payload, config);
}

export async function applyGcsConfigResponse(config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.gcsConfigApply, {}, config);
}

export async function getEnvRegistryResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.envRegistry, config);
}

export async function getGcsEnvResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.gcsEnv, config);
}

export async function updateGcsEnvResponse(payload = {}, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.gcsEnv, payload, config);
}

export async function applyGcsEnvResponse(config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.gcsEnvApply, {}, config);
}

export async function planFleetEnvResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.fleetEnvPlan, payload, config);
}

export async function getFleetNodeEnvResponse(hwId, config = {}) {
  return fetchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetNodeEnv]}/${encodeURIComponent(hwId)}`, { timeout: 12000, ...config });
}

export async function patchFleetNodeEnvResponse(hwId, payload, config = {}) {
  return patchGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetNodeEnv]}/${encodeURIComponent(hwId)}`, payload, { timeout: 12000, ...config });
}

export async function updateFleetNodeEnvResponse(hwId, payload = {}, config = {}) {
  return putGcsResource(`${GCS_ROUTES[GCS_ROUTE_KEYS.fleetNodeEnv]}/${encodeURIComponent(hwId)}`, payload, config);
}

export async function applyRuntimeUpdateResponse(config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.systemRuntimeUpdate, {}, config);
}

export async function getRuntimeStatusResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.systemRuntimeStatus, config);
}

export async function getSimurghStatusResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghStatus, config);
}

export async function getSimurghPolicyResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghPolicy, config);
}

export async function getSimurghToolsResponse({ includeExcluded = true } = {}, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghTools, {
    ...config,
    params: {
      include_excluded: includeExcluded ? 'true' : 'false',
      ...(config.params || {}),
    },
  });
}

export async function getSimurghToolCandidatesResponse({ eligibleReadOnly = null, riskClass = '', search = '', limit = 50, offset = 0 } = {}, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghToolCandidates, {
    ...config,
    params: {
      ...(eligibleReadOnly === null || eligibleReadOnly === undefined ? {} : { eligible_read_only: eligibleReadOnly ? 'true' : 'false' }),
      ...(riskClass ? { risk_class: riskClass } : {}),
      ...(search ? { search } : {}),
      limit,
      offset,
      ...(config.params || {}),
    },
  });
}

export async function getSimurghContextResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghContext, config);
}

export async function getSimurghSessionsResponse({ includeClosed = true } = {}, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghSessions, {
    ...config,
    params: {
      include_closed: includeClosed ? 'true' : 'false',
      ...(config.params || {}),
    },
  });
}

export async function getSimurghAuditResponse({ sessionId = null } = {}, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghAudit, {
    ...config,
    params: {
      ...(sessionId ? { session_id: sessionId } : {}),
      ...(config.params || {}),
    },
  });
}

function simurghActionRunPath(runId, suffix = '') {
  return `${GCS_ROUTES[GCS_ROUTE_KEYS.simurghActionRuns]}/${encodeURIComponent(String(runId || ''))}${suffix}`;
}

export async function getSimurghActionRunsResponse({ actor = null, sessionId = null, activeOnly = false, limit = 20 } = {}, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghActionRuns, {
    ...config,
    params: {
      ...(actor ? { actor } : {}),
      ...(sessionId ? { session_id: sessionId } : {}),
      active_only: activeOnly ? 'true' : 'false',
      limit,
      ...(config.params || {}),
    },
  });
}

export async function getSimurghActionRunResponse(runId, config = {}) {
  return fetchGcsResource(simurghActionRunPath(runId), config);
}

export async function getSimurghActionRunEventsResponse(runId, { after = 0, limit = 200 } = {}, config = {}) {
  return fetchGcsResource(simurghActionRunPath(runId, '/events'), {
    ...config,
    params: {
      after,
      limit,
      ...(config.params || {}),
    },
  });
}

export async function controlSimurghActionRunResponse(runId, payload = {}, config = {}) {
  return postGcsResource(simurghActionRunPath(runId, '/controls'), payload, config);
}

export async function streamSimurghActionRunEventsResponse(runId, { after = 0 } = {}, config = {}) {
  const fetchImpl = config.fetchImpl || (typeof fetch === 'function' ? fetch : null);
  if (!fetchImpl) {
    throw new Error('Streaming fetch is not available in this browser.');
  }
  const fetchConfig = withGcsFetchConfig(config, 'GET');
  const query = after > 0 ? `?after=${encodeURIComponent(after)}` : '';
  const response = await fetchImpl(buildGcsUrl(`${simurghActionRunPath(runId, '/events/stream')}${query}`), {
    method: 'GET',
    credentials: fetchConfig.credentials,
    signal: fetchConfig.signal,
    headers: {
      Accept: 'text/event-stream',
      ...(fetchConfig.headers || {}),
    },
  });
  if (!response.ok) {
    const error = new Error(await readStreamError(response));
    error.statusCode = response.status;
    throw error;
  }
  const result = await consumeSimurghEventStream(response, config);
  return { data: result.lastPayload };
}

export async function getSimurghAssistantTurnsResponse({ sessionId = null, actor = null, limit = 20 } = {}, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghAssistantTurns, {
    ...config,
    params: {
      ...(sessionId ? { session_id: sessionId } : {}),
      ...(actor ? { actor } : {}),
      limit,
      ...(config.params || {}),
    },
  });
}

export async function createSimurghAssistantTurnResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.simurghAssistantTurns, payload, config);
}

export async function getSimurghRuntimeSettingsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghRuntimeSettings, config);
}

export async function updateSimurghRuntimeSettingsResponse(payload = {}, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.simurghRuntimeSettings, payload, config);
}

export async function getSimurghProviderCredentialsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.simurghProviderCredentials, config);
}

export async function updateSimurghProviderCredentialsResponse(payload = {}, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.simurghProviderCredentials, payload, config);
}

export async function computeOriginResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.computeOrigin, payload, config);
}

export async function getSwarmLeadersResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmLeaders, config);
}

export async function getShowInfoResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.showInfo, config);
}

export async function getShowWorkspaceResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.showWorkspace, config);
}

export async function getShowOperationStatusResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.showOperationStatus, config);
}

export async function getShowPlotsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.showPlots, config);
}

export async function getComprehensiveMetricsResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.comprehensiveMetrics, config);
}

export async function getCustomShowInfoResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.customShowInfo, config);
}

export async function importShowResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.importShow, payload, config);
}

export async function importCustomShowResponse(payload, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.importCustomShow, payload, config);
}

export async function getTrajectoryFirstRowResponse(posId, config = {}) {
  return fetchGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.trajectoryFirstRow]}/${encodeURIComponent(posId)}`,
    config,
  );
}

export function listProjectTrajectoriesResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProjectRoutes, { timeout: 8000, ...config });
}

export function getProjectTrajectoryResponse(resourceId, config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProject, {
    timeout: 12000,
    ...config,
    params: { ...config.params, resource_id: resourceId },
  });
}

export function saveProjectTrajectoryResponse(payload, config = {}) {
  return putGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProject, payload, { timeout: 30000, ...config });
}

export function saveProjectTrajectorySourceResponse(review, file, config = {}) {
  const form = new FormData();
  form.append('review', JSON.stringify(review));
  form.append('file', file);
  return postGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProjectSource, form, { timeout: 120000, ...config });
}

export function getProjectTrajectorySourceResponse(reference, config = {}) {
  return fetchBlobGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProjectSource, {
    timeout: 120000, ...config, params: { ...config.params, ...reference },
  });
}

export async function getSwarmTrajectoryStatusResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryStatus, config);
}

export async function getSwarmTrajectoryValidationResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryValidation, config);
}

export async function getSwarmTrajectoryPreviewResponse({ maxPointsPerDrone = 500 } = {}, config = {}) {
  const params = new URLSearchParams();
  if (maxPointsPerDrone) {
    params.set('max_points_per_drone', String(maxPointsPerDrone));
  }
  const query = params.toString();
  return fetchGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.swarmTrajectoryPreview]}${query ? `?${query}` : ''}`,
    config,
  );
}

export async function getSwarmTrajectoryElevationBatchResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryElevationBatch, payload, config);
}

export async function getSwarmTrajectoryPolicyResponse(config = {}) {
  return fetchGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryPolicy, config);
}

export async function processSwarmTrajectoriesResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProcess, payload, config);
}

export async function createSwarmTrajectoryProcessJobResponse(payload = {}, config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryProcessJobs, payload, config);
}

export async function getSwarmTrajectoryProcessJobResponse(jobId, config = {}) {
  return fetchGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.swarmTrajectoryProcessJobs]}/${encodeURIComponent(jobId)}`,
    config,
  );
}

export async function cancelSwarmTrajectoryProcessJobResponse(jobId, config = {}) {
  return postGcsResource(
    `${GCS_ROUTES[GCS_ROUTE_KEYS.swarmTrajectoryProcessJobs]}/${encodeURIComponent(jobId)}/cancel`,
    {},
    config,
  );
}

export async function clearProcessedSwarmTrajectoriesResponse(config = {}) {
  return postGcsResource(GCS_ROUTE_KEYS.swarmTrajectoryClearProcessed, {}, config);
}
