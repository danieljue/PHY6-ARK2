import APIClient from '../../functions/APIClient';

export type QueuePageMoveResponse = {
  action: string;
  target: string;
  page: { page: number; page_size: number; total_hits: number } | null;
  updated: number;
  queue?: Record<string, number>;
};

type QueuePageMoveParams = {
  /** 1-based page the operator is looking at */
  page: number;
  sort: string;
  filter: 'pending' | 'ignore';
  channel: string | null;
  vid_type: string | null;
  /** raw 'true'/'false' from the URL, or null when the filter is off */
  error: string | null;
  q: string;
};

/**
 * Move the CURRENT PAGE of the queue to the front.
 *
 * The page is resolved server-side with the same query, the same sort and the
 * same per-user page_size the list endpoint just used, so what gets promoted is
 * exactly what is on screen — not the whole 242k-row filtered set. Sending the
 * visible ids instead would drift the moment a video finishes downloading.
 */
const moveQueuePageToTop = async (params: QueuePageMoveParams) => {
  const body: Record<string, unknown> = {
    action: 'top',
    page: params.page || 1,
    sort: params.sort || 'queue',
    filter: params.filter,
  };

  if (params.channel) body.channel = params.channel;
  if (params.vid_type) body.vid_type = params.vid_type;
  if (params.error !== null) body.error = params.error === 'true';
  if (params.q.trim()) body.q = params.q.trim();

  return APIClient<QueuePageMoveResponse>('/api/download/priority/', {
    method: 'POST',
    body,
  });
};

export default moveQueuePageToTop;
