import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import loadCommentsbyVideoId from '../api/loader/loadCommentsbyVideoId';
import loadPlaylistList from '../api/loader/loadPlaylistList';
import loadSimilarVideosById from '../api/loader/loadSimilarVideosById';
import loadVideoById from '../api/loader/loadVideoById';
import loadVideoNav from '../api/loader/loadVideoNav';
import useVideoPageData from './useVideoPageData';

vi.mock('../api/loader/loadVideoById', () => ({ default: vi.fn() }));
vi.mock('../api/loader/loadSimilarVideosById', () => ({ default: vi.fn() }));
vi.mock('../api/loader/loadPlaylistList', () => ({ default: vi.fn() }));
vi.mock('../api/loader/loadVideoNav', () => ({ default: vi.fn() }));
vi.mock('../api/loader/loadCommentsbyVideoId', () => ({ default: vi.fn() }));

const mockedVideo = vi.mocked(loadVideoById);

const video = { youtube_id: 'abc', title: 'TIG welding a thin wall' };

/**
 * A page that failed to load is not a video with nothing in it.
 *
 * The page used to run five unguarded awaits, so a single rejection left the route
 * returning an empty array: a blank page, no message, nothing to press. These pin the
 * failure as a visible, retryable state and keep one refused decoration from blanking
 * the others.
 */
describe('useVideoPageData', () => {
  beforeEach(() => {
    vi.mocked(loadSimilarVideosById).mockResolvedValue({ status: 200, data: [] } as never);
    vi.mocked(loadPlaylistList).mockResolvedValue({ status: 200, data: [] } as never);
    vi.mocked(loadVideoNav).mockResolvedValue({ status: 200, data: [] } as never);
    vi.mocked(loadCommentsbyVideoId).mockResolvedValue({ status: 200, data: [] } as never);
  });

  it('keeps the failure message and the video empty, and retries on demand', async () => {
    mockedVideo.mockRejectedValueOnce({ status: 500, message: 'the archive answered 500' });

    const onSettled = vi.fn();
    const { result } = renderHook(() => useVideoPageData('abc', false, onSettled));

    await waitFor(() => expect(result.current.loadFailed).toBe('the archive answered 500'));
    expect(result.current.videoResponse).toBeUndefined();

    mockedVideo.mockResolvedValueOnce({ status: 200, data: video } as never);

    act(() => result.current.retry());

    await waitFor(() => expect(result.current.videoResponse?.data?.title).toBe(video.title));
    expect(result.current.loadFailed).toBeUndefined();
    expect(onSettled).toHaveBeenCalled();
  });

  it('names a decoration that did not arrive while the video itself renders', async () => {
    mockedVideo.mockResolvedValue({ status: 200, data: video } as never);
    vi.mocked(loadSimilarVideosById).mockRejectedValue({
      status: 403,
      message: 'You do not have permission to do that.',
    });

    const { result } = renderHook(() => useVideoPageData('abc', false, vi.fn()));

    await waitFor(() => expect(result.current.partialFailures).toEqual(['similar videos']));
    expect(result.current.videoResponse?.data?.title).toBe(video.title);
    expect(result.current.loadFailed).toBeUndefined();
  });

  it('does not refetch a video it already holds when nothing asked it to', async () => {
    mockedVideo.mockResolvedValue({ status: 200, data: video } as never);

    const { result, rerender } = renderHook(
      ({ refresh }: { refresh: boolean }) => useVideoPageData('abc', refresh, vi.fn()),
      { initialProps: { refresh: false } },
    );

    await waitFor(() => expect(result.current.videoResponse?.data).toBeDefined());

    rerender({ refresh: false });

    expect(mockedVideo).toHaveBeenCalledTimes(1);
  });
});
