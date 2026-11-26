import APIClient from '../../functions/APIClient';

/**
 * How much of a channel (or the whole archive) a phrase search can actually reach.
 *
 * `percent` counts any caption track at all -- YouTube auto-captions and transcripts
 * produced here both count, so it measures reachability, not quality. `by_source` is
 * how you tell them apart, and `silent` is the part no search will ever find.
 */
export type CoverageType = {
  videos: number;
  captioned: number;
  silent: number;
  percent: number;
  by_source: Record<string, number>;
  asr: number;
  note: string;
};

const loadCoverage = async (endpoint: string) => {
  return APIClient<CoverageType>(endpoint);
};

export const loadChannelCoverage = (channelId: string) =>
  loadCoverage(`/api/coverage/?channel=${encodeURIComponent(channelId)}`);

export const loadArchiveCoverage = () => loadCoverage('/api/coverage/');

export default loadCoverage;
