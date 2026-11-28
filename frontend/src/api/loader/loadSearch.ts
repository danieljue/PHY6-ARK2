import APIClient from '../../functions/APIClient';
import { ChannelType } from '../../pages/Channels';
import { VideoType } from '../../pages/Home';
import { PlaylistType } from './loadPlaylistById';

type SearchResultType = {
  video_results: VideoType[];
  channel_results: ChannelType[];
  playlist_results: PlaylistType[];
  fulltext_results: [];
};

export type SearchResultsType = {
  results: SearchResultType;
  queryType: string;
};

/**
 * `captions` narrows video results by caption track: auto (YouTube), manual (uploaded),
 * asr (transcribed here) or none (silent -- the videos phrase search cannot reach).
 * Channels and playlists are never filtered by it.
 *
 * `signal` lets the caller abandon a query that has been typed over; a stale answer that
 * arrives after a newer one must never be painted as the newer one's.
 */
const loadSearch = async (query: string, captions?: string, signal?: AbortSignal) => {
  const params = new URLSearchParams({ query: query });
  if (captions) {
    params.set('captions', captions);
  }
  return APIClient<SearchResultsType>(`/api/search/?${params.toString()}`, { signal });
};

export default loadSearch;
