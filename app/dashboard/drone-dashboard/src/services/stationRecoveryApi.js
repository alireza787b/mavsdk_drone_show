import { buildGcsUrl, fetchGcsResource, GCS_ROUTES, GCS_ROUTE_KEYS, postGcsResource } from './gcsApiService';

const base = GCS_ROUTES[GCS_ROUTE_KEYS.stationRecovery];
const operation = id => `${base}/${encodeURIComponent(id)}`;

export const readRecovery = (requestId, options) => fetchGcsResource(base,
  { ...options, ...(requestId && { params: { request_id: requestId } }) });
export const createStationBackup = requestId => postGcsResource(`${base}/backup`, { request_id: requestId }, { timeout: 10000 });
export const uploadStationBackup = (file, requestId, onUploadProgress) => postGcsResource(`${base}/restore`, file,
  { headers: { 'Content-Type': 'application/octet-stream', 'X-MDS-Request-ID': requestId }, timeout: 0, onUploadProgress });
export const readRecoveryKey = id => postGcsResource(`${operation(id)}/key`, {}, { responseType: 'blob', timeout: 10000 });
export const verifyStationBackup = (id, identity, sha256) => postGcsResource(`${operation(id)}/verify`, { identity, sha256 }, { timeout: 10000 });
export const restoreStationBackup = id => postGcsResource(`${operation(id)}/apply`, { confirmed: true }, { timeout: 10000 });
export const discardStationRestore = id => postGcsResource(`${operation(id)}/discard`, {}, { timeout: 10000 });
export const stationBackupUrl = id => buildGcsUrl(`${operation(id)}/archive`);
