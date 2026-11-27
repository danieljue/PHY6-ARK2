import { useEffect, useState } from 'react';
import { loadChannelCoverage, CoverageType } from '../api/loader/loadCoverage';

type CoverageBadgeProps = {
  channelId: string;
};

const formatNumber = (value: number) => value.toLocaleString();

/**
 * Caption coverage for one channel.
 *
 * A channel page that shows 1,200 videos looks complete, and it is not: every video
 * without a caption track is invisible to a phrase search, so a third of the channel
 * can be unreadable while the grid looks full. This states the number instead of
 * leaving it to be discovered by a search that returns nothing.
 */
const CoverageBadge = ({ channelId }: CoverageBadgeProps) => {
  const [coverage, setCoverage] = useState<CoverageType>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;

    loadChannelCoverage(channelId)
      .then(response => {
        if (!active) return;
        if (response.status === 200 && response.data) {
          setCoverage(response.data);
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
  }, [channelId]);

  // A coverage number is a nicety: if the query fails, show nothing rather than an
  // error bar over a channel page that otherwise renders fine.
  if (failed || !coverage || coverage.videos === 0) {
    return null;
  }

  const { percent, captioned, silent, asr, videos, by_source } = coverage;
  const manual = (by_source.user ?? 0) + (by_source.manual ?? 0);
  const auto = by_source.auto ?? 0;

  return (
    <div className="coverage-badge">
      <span className={silent > 0 ? 'coverage-percent coverage-partial' : 'coverage-percent'}>
        {percent}% searchable
      </span>
      <span>
        {formatNumber(captioned)} of {formatNumber(videos)} videos have a caption track
      </span>
      {silent > 0 && (
        <span
          className="coverage-silent"
          title="No caption track: phrase search cannot reach these"
        >
          {formatNumber(silent)} silent
        </span>
      )}
      {asr > 0 && (
        <span title="Transcribed on the local GPUs">{formatNumber(asr)} transcribed</span>
      )}
      {manual > 0 && <span>{formatNumber(manual)} manual</span>}
      {auto > 0 && <span>{formatNumber(auto)} auto</span>}
    </div>
  );
};

export default CoverageBadge;
