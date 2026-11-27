import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import loadSaid, { SaidHitType, SaidResultsType } from '../api/loader/loadSaid';
import Routes from '../configuration/routes/RouteList';
import Linkify from './Linkify';

type TranscriptMatchesProps = {
  query: string;
  limit?: number;
};

const RELAXATION_LABEL: Record<string, string> = {
  phrase: 'exact phrase',
  'all-words': 'all words, any order',
  loose: 'some words',
};

const sourceLabel = (source: string) => {
  if (source === 'asr') return 'transcribed';
  if (source === 'auto') return 'auto-caption';
  if (source === 'user') return 'manual caption';
  return source || 'caption';
};

/**
 * Moments inside transcripts that match the search, not videos that match it.
 *
 * The archive holds ten million citable cue fragments and, until now, the search box
 * could not reach any of them: a normal query only looks at titles, channels and
 * playlists, and transcript search sat behind a separate syntax that returned nothing
 * else. This runs beside the ordinary results and answers the question people actually
 * ask -- "who said this, and when".
 *
 * It is a separate request on purpose: the video search stays fast, and a slow or failed
 * transcript search must never take the page down with it.
 */
const TranscriptMatches = ({ query, limit = 8 }: TranscriptMatchesProps) => {
  const term = query.trim();
  const [results, setResults] = useState<SaidResultsType>();
  // Failure is recorded against the term it belongs to, so a search that failed for one
  // phrase cannot hide the results of the next. Nothing is reset synchronously inside the
  // effect: that is a cascading render, which is what the lint rule objects to, and it
  // also made the component render once with the previous phrase's hits highlighted with
  // the new words.
  const [failedFor, setFailedFor] = useState<string>();

  useEffect(() => {
    const current = query.trim();
    if (current === '') {
      return;
    }

    let active = true;

    loadSaid(current, limit)
      .then(response => {
        if (!active) return;
        if (response.status === 200 && response.data) {
          setResults(response.data);
        } else {
          setResults(undefined);
          setFailedFor(current);
        }
      })
      .catch(() => {
        if (active) setFailedFor(current);
      });

    return () => {
      active = false;
    };
  }, [query, limit]);

  const failed = term !== '' && failedFor === term;
  const loading = term !== '' && !failed && results?.query !== term;

  if (failed) {
    return null;
  }

  if (loading) {
    return (
      <div className="multi-search-result">
        <h2>Mentions in transcripts</h2>
        <p className="transcript-hint">searching captions…</p>
      </div>
    );
  }

  const hits = results?.hits ?? [];
  if (hits.length === 0) {
    return null;
  }

  const relaxation = results?.relaxation ?? 'phrase';

  return (
    <div className="multi-search-result">
      <h2>
        Mentions in transcripts{' '}
        <span className="transcript-hint">
          {hits.length} of {results?.total_fragments ?? hits.length} · matched on{' '}
          {RELAXATION_LABEL[relaxation] ?? relaxation}
        </span>
      </h2>
      <div id="transcript-results" className="transcript-list">
        {hits.map(hit => (
          <TranscriptHit key={`${hit.youtube_id}-${hit.start_seconds}`} hit={hit} query={query} />
        ))}
      </div>
    </div>
  );
};

const TranscriptHit = ({ hit, query }: { hit: SaidHitType; query: string }) => {
  const said = hit.excerpt ?? hit.text;

  return (
    <div className="transcript-hit">
      <div className="transcript-hit-stamp">
        <Link to={Routes.VideoAtTimestamp(hit.youtube_id, hit.start)}>{hit.start}</Link>
        {hit.precision === 'chunk' && (
          <span
            className="transcript-precision"
            title="The phrase is somewhere in this passage; the archive could not place it on an exact cue."
          >
            ≈
          </span>
        )}
      </div>
      <div className="transcript-hit-body">
        <Link
          className="transcript-hit-title"
          to={Routes.VideoAtTimestamp(hit.youtube_id, hit.start)}
        >
          {hit.title || hit.youtube_id}
        </Link>
        <div className="transcript-hit-meta">
          <Link to={Routes.Channel(hit.channel_id)}>{hit.channel}</Link>
          <span className="transcript-hint">{sourceLabel(hit.source)}</span>
        </div>
        <p className="transcript-hit-text">
          <Highlight text={said} query={query} />
        </p>
      </div>
    </div>
  );
};

/** Mark the searched words inside the sentence, so a long cue shows why it matched. */
const Highlight = ({ text, query }: { text: string; query: string }) => {
  const words = query
    .split(/\s+/)
    .map(word => word.trim())
    .filter(word => word.length > 2)
    .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));

  if (words.length === 0) {
    return <Linkify ignoreLineBreak>{text}</Linkify>;
  }

  const pattern = new RegExp(`(${words.join('|')})`, 'gi');
  // split() with a capture group alternates: [plain, match, plain, match, ...]. Testing
  // the shared /g regex instead would be stateful -- lastIndex carries between calls and
  // the same component renders differently on a re-render.
  const parts = text.split(pattern);

  return (
    <>
      {parts.map((part, index) =>
        index % 2 === 1 ? <mark key={index}>{part}</mark> : <span key={index}>{part}</span>,
      )}
    </>
  );
};

export default TranscriptMatches;
