import APIClient from '../../functions/APIClient';
import { DownloadResponseType } from '../../pages/Download';

const loadDownloadQueue = async (
  page: number,
  channelId: string | null,
  vid_type: string | null,
  errorFilterFromUrl: string | null,
  showIgnored: boolean,
  search: string,
  sort: string | null,
) => {
  const searchParams = new URLSearchParams();

  if (page) searchParams.append('page', page.toString());
  if (channelId) searchParams.append('channel', channelId);
  if (vid_type) searchParams.append('vid_type', vid_type);
  // Append the raw string: URLSearchParams does the encoding. Wrapping it in
  // encodeURIComponent() as well sent "andy%20ward" to the backend, which then
  // searched for that literal text and found nothing — the reason multi-word
  // search looked broken.
  if (search) searchParams.append('q', search.trim());
  if (errorFilterFromUrl !== null) searchParams.append('error', errorFilterFromUrl);
  // server-side order; whitelisted in backend download/views.QUEUE_SORTS
  if (sort && sort !== 'queue') searchParams.append('sort', sort);
  searchParams.append('filter', showIgnored ? 'ignore' : 'pending');

  const endpoint = `/api/download/${searchParams.toString() ? `?${searchParams.toString()}` : ''}`;

  return APIClient<DownloadResponseType>(endpoint);
};

export default loadDownloadQueue;
