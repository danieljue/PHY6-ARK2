import { useSearchParams } from 'react-router-dom';
import { useCallback, useEffect, useRef, useState } from 'react';
import loadSearch, { SearchResultsType } from '../api/loader/loadSearch';
import VideoList from '../components/VideoList';
import ChannelList from '../components/ChannelList';
import PlaylistList from '../components/PlaylistList';
import SubtitleList from '../components/SubtitleList';
import TranscriptMatches from '../components/TranscriptMatches';
import { ViewStylesEnum } from '../configuration/constants/ViewStyle';
import EmbeddableVideoPlayer from '../components/EmbeddableVideoPlayer';
import SearchExampleQueries from '../components/SearchExampleQueries';
import { useUserConfigStore } from '../stores/UserConfigStore';
import { ApiResponseType } from '../functions/APIClient';
import errorMessage from '../functions/errorMessage';

const EmptySearchResponse: ApiResponseType<SearchResultsType> = {
  data: {
    results: {
      video_results: [],
      channel_results: [],
      playlist_results: [],
      fulltext_results: [],
    },
    queryType: 'simple',
  },
  error: undefined,
  status: 200,
};

const Search = () => {
  const { userConfig } = useUserConfigStore();
  const [searchParams, setSearchParams] = useSearchParams();
  const videoId = searchParams.get('videoId');
  // PHY6: allow deep-linking a search, e.g. clicking a tag on the video page
  const queryParam = searchParams.get('query');
  // PHY6: caption filter -- which videos a search is allowed to return
  const captionParam = searchParams.get('captions') ?? '';

  const viewVideos = userConfig.view_style_home;
  const viewChannels = userConfig.view_style_channel;
  const viewPlaylists = userConfig.view_style_playlist;
  const gridItems = userConfig.grid_items || 3;

  const [searchTerm, setSearchTerm] = useState(queryParam ?? '');
  const [debouncedSearchTerm, setDebouncedSearchTerm] = useState<string>(queryParam ?? '');
  const [searchResults, setSearchResults] = useState<ApiResponseType<SearchResultsType>>();
  const [searchFailed, setSearchFailed] = useState<string>();

  const [refresh, setRefresh] = useState(false);

  const { data: searchResultsData } = searchResults ?? {};

  const videoList = searchResultsData?.results.video_results;
  const channelList = searchResultsData?.results.channel_results;
  const playlistList = searchResultsData?.results.playlist_results;
  const fulltextList = searchResultsData?.results.fulltext_results;
  const queryType = searchResultsData?.queryType;

  const hasSearchQuery = searchTerm.length > 0;
  const hasVideos = Number(videoList?.length) > 0;
  const hasChannels = Number(channelList?.length) > 0;
  const hasPlaylist = Number(playlistList?.length) > 0;
  const hasFulltext = Number(fulltextList?.length) > 0;

  const isSimpleQuery = queryType === 'simple';
  const isVideoQuery = queryType === 'video' || isSimpleQuery;
  const isChannelQuery = queryType === 'channel' || isSimpleQuery;
  const isPlaylistQuery = queryType === 'playlist' || isSimpleQuery;
  const isFullTextQuery = queryType === 'full' || isSimpleQuery;

  const isGridView = viewVideos === ViewStylesEnum.Grid;
  const gridView = isGridView ? `boxed-${gridItems}` : '';
  const gridViewGrid = isGridView ? `grid-${gridItems}` : '';

  // The newest query owns the page. Aborting the previous request stops most stale
  // answers at the network, and the sequence number drops the ones already in flight
  // when the fetch resolved before the abort landed -- a slow answer for a half-typed
  // phrase must never paint over the results for "welding rod".
  const requestSeq = useRef(0);
  const inFlight = useRef<AbortController | null>(null);

  const fetchResults = useCallback(
    async (searchQuery: string) => {
      inFlight.current?.abort();

      const controller = new AbortController();
      inFlight.current = controller;
      const seq = requestSeq.current + 1;
      requestSeq.current = seq;

      try {
        const results = await loadSearch(searchQuery, captionParam, controller.signal);

        if (seq !== requestSeq.current) {
          return;
        }

        setSearchResults(results);
        setSearchFailed(undefined);
        setRefresh(false);
      } catch (error) {
        if (seq !== requestSeq.current || controller.signal.aborted) {
          return;
        }

        setSearchFailed(errorMessage(error));
        setRefresh(false);
      }
    },
    [captionParam],
  );

  useEffect(() => {
    const handler = setTimeout(() => {
      setDebouncedSearchTerm(searchTerm);
    }, 300);

    return () => {
      clearTimeout(handler);
    };
  }, [searchTerm]);

  useEffect(() => {
    if (debouncedSearchTerm.trim() !== '') {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      fetchResults(debouncedSearchTerm);

      return () => {
        inFlight.current?.abort();
      };
    }

    setSearchResults(EmptySearchResponse);
    setSearchFailed(undefined);

    return undefined;
  }, [debouncedSearchTerm, refresh, videoId, captionParam, fetchResults]);

  return (
    <>
      <title>PHY6 ARK2</title>

      <EmbeddableVideoPlayer videoId={videoId} />

      <div className={`boxed-content ${gridView}`}>
        <div className="title-bar">
          <h1>Search your Archive</h1>
        </div>
        <div className="multi-search-box">
          <div>
            <input
              type="text"
              autoFocus
              autoComplete="off"
              value={searchTerm}
              onChange={event => {
                setSearchTerm(event.currentTarget.value);
              }}
              onKeyDown={event => {
                if (event.key === 'Enter') {
                  fetchResults(searchTerm);
                }
              }}
            />
          </div>
        </div>
        {hasSearchQuery && (
          <div className="search-filters">
            <span className="search-filter-note">captions:</span>
            {[
              ['', 'any'],
              ['auto', 'auto'],
              ['manual', 'manual'],
              ['asr', 'transcribed'],
              ['none', 'silent'],
            ].map(([value, label]) => (
              <button
                key={label}
                type="button"
                className={captionParam === value ? 'active' : ''}
                onClick={() => {
                  setSearchParams(params => {
                    if (value) {
                      params.set('captions', value);
                    } else {
                      params.delete('captions');
                    }
                    return params;
                  });
                }}
              >
                {label}
              </button>
            ))}
            {captionParam === 'none' && (
              <span className="search-filter-note">
                — no caption track: these are the videos a phrase search cannot reach
              </span>
            )}
          </div>
        )}

        <div id="multi-search-results">
          {searchFailed && (
            <p className="transcribe-error" role="alert">
              Search failed: {searchFailed}
            </p>
          )}
          {hasSearchQuery && isVideoQuery && (
            <div className="multi-search-result">
              <h2>Video Results</h2>
              <div id="video-results" className={`video-list ${viewVideos} ${gridViewGrid}`}>
                <VideoList
                  videoList={videoList}
                  viewStyle={viewVideos}
                  refreshVideoList={setRefresh}
                />
              </div>
            </div>
          )}

          {hasSearchQuery && isChannelQuery && (
            <div className="multi-search-result">
              <h2>Channel Results</h2>
              <div id="channel-results" className={`channel-list ${viewChannels} ${gridViewGrid}`}>
                <ChannelList channelList={channelList} refreshChannelList={setRefresh} />
              </div>
            </div>
          )}

          {hasSearchQuery && isPlaylistQuery && (
            <div className="multi-search-result">
              <h2>Playlist Results</h2>
              <div
                id="playlist-results"
                className={`playlist-list ${viewPlaylists} ${gridViewGrid}`}
              >
                <PlaylistList playlistList={playlistList} setRefresh={setRefresh} />
              </div>
            </div>
          )}

          {hasSearchQuery && isFullTextQuery && (
            <div className="multi-search-result">
              <h2>Fulltext Results</h2>
              <div id="fulltext-results" className="video-list list">
                <SubtitleList subtitleList={fulltextList} />
              </div>
            </div>
          )}

          {/* Moments people said, not just videos whose titles match. Separate request:
              a caption search must never slow down or break the ordinary results. */}
          {hasSearchQuery && <TranscriptMatches query={debouncedSearchTerm} limit={8} />}
        </div>

        {!hasVideos && !hasChannels && !hasPlaylist && !hasFulltext && <SearchExampleQueries />}
      </div>
    </>
  );
};

export default Search;
