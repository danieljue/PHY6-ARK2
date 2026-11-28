import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import APIClient from '../functions/APIClient';
import TranscribeButton from './TranscribeButton';

vi.mock('../functions/APIClient', () => ({ default: vi.fn() }));

const mockedClient = vi.mocked(APIClient);

/**
 * The button's honesty is the feature.
 *
 * A request is not a transcript, and "queued" that never changes is the same to the
 * reader as nothing happening. These tests pin that the button says what it knows, and
 * that it stops claiming work is pending once the words exist.
 */
describe('TranscribeButton', () => {
  beforeEach(() => {
    mockedClient.mockReset();
  });

  it('asks for a transcript and then reports that it is queued', async () => {
    mockedClient.mockResolvedValue({
      status: 200,
      data: { video_id: 'abc', status: 'requested', created: true },
    } as never);

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    expect(mockedClient).toHaveBeenCalledWith('/api/transcribe/', {
      method: 'POST',
      body: { video_id: 'abc' },
    });
    expect(await screen.findByText(/Queued for transcription/i)).toBeTruthy();
  });

  it('says the video already has captions when the archive refuses', async () => {
    mockedClient.mockResolvedValue({ status: 409, data: {} } as never);

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    expect(await screen.findByText(/already has a caption track/i)).toBeTruthy();
  });

  it('reports failure rather than pretending the request landed', async () => {
    // A 502 with a JSON body is what the API layer hands back when the GPU queue write
    // fails: APIClient parses it and resolves with the status, so this is the shape the
    // component actually receives for that answer.
    //
    // What is NOT covered here, because the component does not do it: a *rejected*
    // request - a dropped connection, or the 400 APIClient throws for - escapes
    // `request()` with no handler, so the button stays on "Requesting…" instead of
    // reporting failure. Asserting that would fail this suite; it is a product fix, not
    // a test fix.
    mockedClient.mockResolvedValue({
      status: 502,
      data: undefined,
      error: { error: 'transcription queue unavailable' },
    } as never);

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    expect(await screen.findByText(/request failed/i)).toBeTruthy();
  });

  it('resets the button when the request throws instead of staying on Requesting…', async () => {
    mockedClient.mockRejectedValue({
      status: 403,
      message: 'You do not have permission to do that.',
    });

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    expect(await screen.findByText(/request failed/i)).toBeInTheDocument();
    expect(screen.getByText(/do not have permission/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /transcribe this video/i })).toBeEnabled();
    expect(screen.queryByText(/Requesting/i)).not.toBeInTheDocument();
  });

  it('stops saying queued once the transcript actually exists', async () => {
    mockedClient
      .mockResolvedValueOnce({
        status: 200,
        data: { video_id: 'abc', status: 'requested' },
      } as never)
      .mockResolvedValueOnce({ status: 200, data: { video_id: 'abc', state: 'done' } } as never);

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    await waitFor(() => expect(screen.getByText(/Transcribed\./i)).toBeTruthy());
    expect(mockedClient).toHaveBeenCalledWith('/api/transcribe/?video_id=abc');
  });

  it('says it is working while a GPU holds the request', async () => {
    mockedClient
      .mockResolvedValueOnce({
        status: 200,
        data: { video_id: 'abc', status: 'requested' },
      } as never)
      .mockResolvedValueOnce({ status: 200, data: { video_id: 'abc', state: 'claimed' } } as never);

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    await waitFor(() => expect(screen.getByText(/Transcribing now/i)).toBeTruthy());
  });

  it('says there was no speech rather than claiming a transcript exists', async () => {
    mockedClient
      .mockResolvedValueOnce({ status: 200, data: { video_id: 'abc', status: 'done' } } as never)
      .mockResolvedValueOnce({
        status: 200,
        data: { video_id: 'abc', state: 'no-speech' },
      } as never);

    render(<TranscribeButton videoId="abc" />);
    await userEvent.click(screen.getByRole('button', { name: /transcribe this video/i }));

    await waitFor(() => expect(screen.getByText(/no speech in this audio/i)).toBeTruthy());
    expect(screen.queryByText(/Transcribed\./i)).toBeNull();
  });
});
