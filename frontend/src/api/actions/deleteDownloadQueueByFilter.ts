import APIClient from '../../functions/APIClient';

type FilterType = 'ignore' | 'pending';

const deleteDownloadQueueByFilter = async (
  filter: FilterType,
  channel: string | null,
  vid_type: string | null,
  q: string,
) => {
  const searchParams = new URLSearchParams();
  if (filter) searchParams.append('filter', filter);
  if (channel) searchParams.append('channel', channel);
  if (vid_type) searchParams.append('vid_type', vid_type);
  if (q.trim()) searchParams.append('q', q.trim());

  return APIClient(`/api/download/?${searchParams.toString()}`, {
    method: 'DELETE',
  });
};

export default deleteDownloadQueueByFilter;
