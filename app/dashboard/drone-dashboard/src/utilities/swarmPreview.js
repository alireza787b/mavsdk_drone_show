import { isAmbiguousSubmissionTransportFailure } from '../services/droneApiService';

// A station decision, malformed reply or cancelled request is never a lost read.
export function isPreviewTransportLoss(error) {
  if (error?.response) return [408, 502, 503, 504].includes(error.response.status)
    && error.response.data?.detail?.dispatched !== false;
  return isAmbiguousSubmissionTransportFailure(error);
}
