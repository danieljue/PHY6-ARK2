import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import APIClient from '../functions/APIClient';
import getApiUrl from '../configuration/getApiUrl';
import Routes from '../configuration/routes/RouteList';
import TranscribeButton from './TranscribeButton';

type Segment = {
  at: string;
  seconds: number;
  text: string;
};

type TranscriptType = {
  video_id: string;
  title: string;
  channel: string;
  lang: string;
  caption_source: string;
  fragments: number;
  text: string;
  segments: Segment[];
  truncated: boolean;
  chars: number;
};

type TranscriptPanelProps = {
  videoId: string;
  hasCaptions: boolean;
};

const sourceLabel = (source: string) => {
  if (source === 'asr') return 'transcribed here';
  if (source === 'auto') return 'YouTube auto-caption';
  if (source === 'user' || source === 'manual') return 'manual caption';
  return source || 'caption';
};

/**
 * The caption track as text, with the tools that make it usable.
 *
 * A transcript that can only be scrolled is a wall; what makes it useful is being able
 * to jump to a line, find a word inside it, and get a citation out of it. Loaded on
 * demand because a three-hour stream is 40,000 characters and nobody wants that on
 * every page open.
 */
const TranscriptPanel = ({ videoId, hasCaptions }: TranscriptPanelProps) => {
  const [open, setOpen] = useState(false);
  const [transcript, setTranscript] = useState<TranscriptType>();
  const [failed, setFailed] = useState(false);
  const [filter, setFilter] = useState('');
  const [copied, setCopied] = useState<string | null>(null);
  // Derived, not stored: setting a flag synchronously at the top of the effect is a
  // cascading render (the lint rule), and "we are waiting for the track we do not have
  // yet" is already computable from what we hold.
  const loading = open && hasCaptions && !transcript && !failed;

  useEffect(() => {
    if (!open || transcript || !hasCaptions) {
      return;
    }

    let active = true;

    APIClient<TranscriptType>(
      `/api/transcript/?video=${encodeURIComponent(videoId)}&max_chars=200000`,
    )
      .then(response => {
        if (!active) return;
        if (response.status === 200 && response.data) {
          setTranscript(response.data);
        } else {
          setFailed(true);
        }
      })
      .catch(() => {
        if (active) setFailed(true);
      });

    return () => {
      active = false;
    };
  }, [open, transcript, hasCaptions, videoId]);

  const copy = async (value: string, key: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(key);
      setTimeout(() => setCopied(null), 1500);
    } catch {
      setCopied(null);
    }
  };

  const citationFor = (segment: Segment) => {
    const title = transcript?.title || videoId;
    const url = `${window.location.origin}${Routes.VideoAtTimestamp(videoId, segment.at)}`;
    return `${title} @ ${segment.at} — ${url}`;
  };

  // ?export=, not ?format=: DRF reserves `format` for renderer selection and answers
  // 404 before the view is reached.
  const exportHref = (kind: string) =>
    `${getApiUrl()}/api/transcript/?video=${encodeURIComponent(videoId)}&export=${kind}`;

  if (!hasCaptions) {
    return (
      <div className="description-box transcript-panel">
        <h3>Transcript</h3>
        <TranscribeButton videoId={videoId} />
      </div>
    );
  }

  const segments = transcript?.segments ?? [];
  const needle = filter.trim().toLowerCase();
  const shown = needle
    ? segments.filter(segment => segment.text.toLowerCase().includes(needle))
    : segments;

  return (
    <div className="description-box transcript-panel">
      <h3>
        Transcript{' '}
        <button type="button" className="transcript-toggle" onClick={() => setOpen(!open)}>
          {open ? 'hide' : 'show'}
        </button>
      </h3>

      {open && (
        <>
          <div className="transcript-tools">
            <input
              type="search"
              placeholder="find in this transcript"
              value={filter}
              onChange={event => setFilter(event.currentTarget.value)}
            />
            <span className="transcript-hint">
              {transcript
                ? `${segments.length} lines · ${sourceLabel(transcript.caption_source)}`
                : ''}
            </span>
            <a href={exportHref('vtt')} download>
              .vtt
            </a>
            <a href={exportHref('srt')} download>
              .srt
            </a>
            <a href={exportHref('txt')} download>
              .txt
            </a>
            {transcript && (
              <button
                type="button"
                onClick={() => copy(transcript.text, 'all')}
                title="Copy the whole transcript"
              >
                {copied === 'all' ? 'copied' : 'copy all'}
              </button>
            )}
          </div>

          {loading && <p className="transcript-hint">loading transcript…</p>}
          {failed && <p className="transcribe-error">Could not load the transcript.</p>}
          {transcript?.truncated && (
            <p className="transcript-hint">
              Showing the first {transcript.chars.toLocaleString()} characters.
            </p>
          )}

          <div className="transcript-scroll">
            {shown.map(segment => (
              <div className="transcript-line" key={`${segment.seconds}-${segment.at}`}>
                <Link to={Routes.VideoAtTimestamp(videoId, segment.at)}>{segment.at}</Link>
                <span>{segment.text}</span>
                <button
                  type="button"
                  className="transcript-copy"
                  onClick={() => copy(citationFor(segment), segment.at)}
                  title="Copy a citation for this line"
                >
                  {copied === segment.at ? '✓' : 'cite'}
                </button>
              </div>
            ))}
            {needle && shown.length === 0 && (
              <p className="transcript-hint">Nothing matching “{filter}” in this transcript.</p>
            )}
          </div>
        </>
      )}
    </div>
  );
};

export default TranscriptPanel;
