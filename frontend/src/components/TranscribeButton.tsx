import { useEffect, useState } from 'react';
import APIClient from '../functions/APIClient';
import errorMessage from '../functions/errorMessage';

type TranscribeButtonProps = {
  videoId: string;
};

type TranscribeResponse = {
  video_id: string;
  status: string;
  created: boolean;
};

/**
 * Ask the GPUs to transcribe a video that has no caption track.
 *
 * The browser cannot run whisper, so this records a request that the workstation
 * drains. It is deliberately honest about what happened: a request is not a transcript,
 * and the button says "queued" rather than implying the words are already there.
 */
type StateResponse = {
  video_id: string;
  state: 'done' | 'requested' | 'claimed' | 'no-speech' | 'none' | 'unknown';
};

const POLL_MS = 15000;

const TranscribeButton = ({ videoId }: TranscribeButtonProps) => {
  const [state, setState] = useState<
    'idle' | 'sending' | 'queued' | 'working' | 'done' | 'no-speech' | 'failed' | 'has-captions'
  >('idle');
  const [failureReason, setFailureReason] = useState<string>();

  // A request is not a transcript. While one is outstanding, ask the archive what
  // actually happened: "queued" that never changes is the same to the reader as "nothing
  // happened", and the GPU usually answers within a minute.
  useEffect(() => {
    if (state !== 'queued' && state !== 'working') return undefined;

    let active = true;
    const poll = async () => {
      // A poll is decoration on a page the reader is already using: a transient failure
      // must leave the last known state alone, not throw into the console.
      try {
        const response = await APIClient<StateResponse>(
          `/api/transcribe/?video_id=${encodeURIComponent(videoId)}`,
        );
        if (!active || response?.status !== 200 || !response?.data) return;
        if (response.data.state === 'done') {
          setState('done');
        } else if (response.data.state === 'no-speech') {
          setState('no-speech');
        } else if (response.data.state === 'claimed') {
          setState('working');
        }
      } catch {
        // ignore: the next tick will try again
      }
    };

    const timer = setInterval(poll, POLL_MS);
    poll();

    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [state, videoId]);

  const request = async () => {
    setState('sending');

    // The client throws for a 400/403 that carries an explanation, so the reset cannot
    // live after the call: a rejected request would leave the button on "Requesting…"
    // for as long as the page is open.
    try {
      const response = await APIClient<TranscribeResponse>('/api/transcribe/', {
        method: 'POST',
        body: { video_id: videoId },
      });

      if (response.status === 200) {
        setFailureReason(undefined);
        setState('queued');
        return;
      }
      if (response.status === 409) {
        setFailureReason(undefined);
        setState('has-captions');
        return;
      }

      setFailureReason(undefined);
      setState('failed');
    } catch (error) {
      setFailureReason(errorMessage(error));
      setState('failed');
    }
  };

  if (state === 'queued') {
    return (
      <p className="transcribe-state">
        Queued for transcription — the GPUs pick it up within a minute or two. This page will update
        itself when the words arrive.
      </p>
    );
  }

  if (state === 'working') {
    return <p className="transcribe-state">Transcribing now…</p>;
  }

  if (state === 'no-speech') {
    return (
      <p className="transcribe-state">
        Transcription finished with nothing to write — there is no speech in this audio, so it will
        stay unsearchable by phrase. That is a property of the video, not a failure.
      </p>
    );
  }

  if (state === 'done') {
    return (
      <p className="transcribe-state">
        Transcribed. Reload the page to read the transcript and search inside it.
      </p>
    );
  }

  if (state === 'has-captions') {
    return <p className="transcribe-state">This video already has a caption track.</p>;
  }

  return (
    <div className="transcribe-action">
      <p className="transcribe-state">
        No caption track. Phrase search cannot reach this video yet.
      </p>
      <button type="button" onClick={request} disabled={state === 'sending'} aria-live="polite">
        {state === 'sending' ? 'Requesting…' : 'Transcribe this video'}
      </button>
      {state === 'failed' && (
        <span className="transcribe-error">
          {' '}
          — request failed{failureReason ? `: ${failureReason}` : ''}
        </span>
      )}
    </div>
  );
};

export default TranscribeButton;
