import APIClient from '../../functions/APIClient';

/**
 * One moment in a transcript.
 *
 * `precision` is part of the contract, not a detail: "cue" means the archive located
 * the exact sentence inside the chunk and `start_seconds` is that cue's beginning,
 * "chunk" means this is the start of a five-cue fragment and the real moment is
 * somewhere inside it. The UI must never present the second as if it were the first.
 */
export type SaidHitType = {
  youtube_id: string;
  title: string;
  channel: string;
  channel_id: string;
  start_seconds: number;
  start: string;
  end_seconds: number;
  lang: string;
  source: string;
  text: string;
  score: number;
  precision: 'cue' | 'chunk';
  excerpt: string | null;
  link: string;
};

export type SaidResultsType = {
  query: string;
  relaxation: string;
  count: number;
  total_fragments: number;
  hits: SaidHitType[];
};

const loadSaid = async (query: string, limit = 8) => {
  return APIClient<SaidResultsType>(
    `/api/said/?q=${encodeURIComponent(query)}&limit=${limit}`,
  );
};

export default loadSaid;
