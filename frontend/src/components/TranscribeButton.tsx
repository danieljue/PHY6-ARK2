import { useState } from 'react';
import APIClient from '../functions/APIClient';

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
const TranscribeButton = ({ videoId }: TranscribeButtonProps) => {
  const [state, setState] = useState<'idle' | 'sending' | 'queued' | 'failed' | 'has-captions'>(
    'idle',
  );

  const request = async () => {
    setState('sending');
    const response = await APIClient<TranscribeResponse>('/api/transcribe/', {
      method: 'POST',
      body: { video_id: videoId },
    });

    if (response.status === 200) {
      setState('queued');
      return;
    }
    if (response.status === 409) {
      setState('has-captions');
      return;
    }
    setState('failed');
  };

  if (state === 'queued') {
    return (
      <p className="transcribe-state">
        Queued for transcription — the next GPU pass will pick it up.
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
      <button type="button" onClick={request} disabled={state === 'sending'}>
        {state === 'sending' ? 'Requesting…' : 'Transcribe this video'}
      </button>
      {state === 'failed' && <span className="transcribe-error"> — request failed</span>}
    </div>
  );
};

export default TranscribeButton;
