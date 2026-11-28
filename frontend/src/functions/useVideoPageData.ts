import { useCallback, useEffect, useState } from 'react';

import loadVideoById, { VideoResponseType } from '../api/loader/loadVideoById';
import loadSimilarVideosById from '../api/loader/loadSimilarVideosById';
import loadPlaylistList, { PlaylistsResponseType } from '../api/loader/loadPlaylistList';
import loadVideoNav, { VideoNavResponseType } from '../api/loader/loadVideoNav';
import loadCommentsbyVideoId, { CommentsResponseType } from '../api/loader/loadCommentsbyVideoId';
import { ApiResponseType } from './APIClient';
import errorMessage from './errorMessage';

/**
 * The requests behind a video page, and what happened to each of them.
 *
 * `loadFailed` is the video itself: without it there is no page, so the reader gets a
 * message and a retry rather than an empty document. `partialFailures` names the
 * decorations (similar videos, playlists, comments) that did not arrive -- one refused
 * request must not turn into a blank section that reads as "this video has none".
 */
export type VideoPageData = {
  videoResponse?: ApiResponseType<VideoResponseType>;
  similarVideos?: ApiResponseType<VideoResponseType[]>;
  videoPlaylistNav?: ApiResponseType<VideoNavResponseType[]>;
  customPlaylistsResponse?: ApiResponseType<PlaylistsResponseType>;
  commentsResponse?: ApiResponseType<CommentsResponseType>;
  loadFailed?: string;
  partialFailures: string[];
  retry: () => void;
};

type VideoPageResponses = Omit<VideoPageData, 'loadFailed' | 'partialFailures' | 'retry'>;

const useVideoPageData = (
  videoId: string,
  refresh: boolean,
  onSettled: () => void,
): VideoPageData => {
  const [responses, setResponses] = useState<VideoPageResponses>({});
  const [loadFailed, setLoadFailed] = useState<string>();
  const [partialFailures, setPartialFailures] = useState<string[]>([]);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;

    const load = async () => {
      if (!refresh && videoId === responses.videoResponse?.data?.youtube_id) {
        return;
      }

      let videoByIdResponse: ApiResponseType<VideoResponseType>;

      try {
        videoByIdResponse = await loadVideoById(videoId);
      } catch (error) {
        if (!active) return;
        setLoadFailed(errorMessage(error));
        return;
      }

      if (!active) return;
      setLoadFailed(undefined);
      setResponses(current => ({ ...current, videoResponse: videoByIdResponse }));

      // Each decoration is applied on its own answer, so one refusal cannot take the
      // others down with it.
      const [similarResult, playlistsResult, navResult, commentsResult] = await Promise.allSettled([
        loadSimilarVideosById(videoId),
        loadPlaylistList({ type: 'custom' }),
        loadVideoNav(videoId),
        loadCommentsbyVideoId(videoId),
      ]);

      if (!active) return;

      const failures: string[] = [];
      const next: VideoPageResponses = { videoResponse: videoByIdResponse };

      if (similarResult.status === 'fulfilled') {
        next.similarVideos = similarResult.value;
      } else {
        failures.push('similar videos');
      }

      if (playlistsResult.status === 'fulfilled') {
        next.customPlaylistsResponse = playlistsResult.value;
      } else {
        failures.push('playlists');
      }

      if (navResult.status === 'fulfilled') {
        next.videoPlaylistNav = navResult.value;
      } else {
        failures.push('playlist navigation');
      }

      if (commentsResult.status === 'fulfilled') {
        next.commentsResponse = commentsResult.value;
      } else {
        failures.push('comments');
      }

      setResponses(next);
      setPartialFailures(failures);
      onSettled();
    };

    load();

    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [videoId, refresh, attempt]);

  const retry = useCallback(() => {
    setAttempt(current => current + 1);
  }, []);

  return { ...responses, loadFailed, partialFailures, retry };
};

export default useVideoPageData;
