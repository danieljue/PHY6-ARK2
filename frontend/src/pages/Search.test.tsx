import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import loadSearch, { SearchResultsType } from '../api/loader/loadSearch';
import { ApiResponseType } from '../functions/APIClient';
import type { VideoType } from './Home';
import Search from './Search';

vi.mock('../api/loader/loadSearch', () => ({ default: vi.fn() }));
vi.mock('../components/EmbeddableVideoPlayer', () => ({ default: () => null }));
vi.mock('../components/TranscriptMatches', () => ({ default: () => null }));
vi.mock('../components/ChannelList', () => ({ default: () => null }));
vi.mock('../components/PlaylistList', () => ({ default: () => null }));
vi.mock('../components/SubtitleList', () => ({ default: () => null }));
vi.mock('../components/SearchExampleQueries', () => ({ default: () => null }));
vi.mock('../components/VideoList', () => ({
  default: ({ videoList }: { videoList?: VideoType[] }) => (
    <ul>
      {videoList?.map(video => (
        <li key={video.youtube_id}>{video.title}</li>
      ))}
    </ul>
  ),
}));

const mockedLoadSearch = vi.mocked(loadSearch);

// Only the two fields this page's list mock reads; the rest is the archive's payload.
const video = (title: string) => ({ youtube_id: title, title }) as unknown as VideoType;

const results = (title: string): ApiResponseType<SearchResultsType> => ({
  status: 200,
  data: {
    queryType: 'simple',
    results: {
      video_results: [video(title)],
      channel_results: [],
      playlist_results: [],
      fulltext_results: [],
    },
  },
});

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolveFn, rejectFn) => {
    resolve = resolveFn;
    reject = rejectFn;
  });

  return { promise, resolve, reject };
};

const renderSearch = () =>
  render(
    <MemoryRouter initialEntries={['/search']}>
      <Search />
    </MemoryRouter>,
  );

/**
 * The newest query owns the page.
 *
 * The page debounces, then fires a request per term. Without a sequence guard the answer
 * that arrives last wins, not the answer for the term in the box -- type slowly and read
 * someone else's results. This pins that a slow earlier query cannot overwrite a newer
 * one, whichever order the two answers arrive in.
 */
describe('Search request ordering', () => {
  beforeEach(() => {
    mockedLoadSearch.mockReset();
  });

  it('keeps the newest results when an older, slower request answers last', async () => {
    const slow = deferred<ApiResponseType<SearchResultsType>>();

    mockedLoadSearch.mockImplementation((query: string) =>
      query === 'slow' ? slow.promise : Promise.resolve(results('Fast video')),
    );

    renderSearch();

    const input = screen.getByRole('textbox');

    await userEvent.type(input, 'slow');
    await waitFor(() => expect(mockedLoadSearch).toHaveBeenCalledTimes(1));

    await userEvent.type(input, ' two');
    await waitFor(() => expect(mockedLoadSearch).toHaveBeenCalledTimes(2));

    expect(await screen.findByText('Fast video')).toBeInTheDocument();

    // The request for "slow" was abandoned the moment "slow two" was typed, and its
    // answer, arriving now, must not paint over the newer results.
    slow.resolve(results('Stale video'));

    await waitFor(() => expect(mockedLoadSearch).toHaveBeenCalledTimes(2));
    expect(screen.queryByText('Stale video')).not.toBeInTheDocument();
    expect(screen.getByText('Fast video')).toBeInTheDocument();

    const firstSignal = mockedLoadSearch.mock.calls[0][2];
    expect(firstSignal).toBeInstanceOf(AbortSignal);
    expect(firstSignal?.aborted).toBe(true);
  });

  it('shows a failure instead of silently keeping the previous results', async () => {
    mockedLoadSearch.mockRejectedValue({ status: 403, message: 'You do not have permission.' });

    renderSearch();

    await userEvent.type(screen.getByRole('textbox'), 'welding');

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Search failed: You do not have permission.',
    );
  });
});
