import { useEffect, useState } from 'react';
import APIClient from '../functions/APIClient';

type RuleType = {
  label: string;
  field: string;
  match: string;
  value: string;
  priority: number;
  enabled: boolean;
};

type PacingType = {
  ceiling: { used: number; limit: number; resets_in: number };
  gate: { held: boolean; ttl: number };
};

type QueueStatsType = {
  total: number;
  by_status: Record<string, number>;
  pending: number;
  bumped: number;
  never_prioritised: number;
  top_channels: { channel_id: string; channel: string | null; count: number }[];
  by_type: Record<string, number>;
  rules: RuleType[];
};

const formatNumber = (value: number) => value.toLocaleString();

/**
 * The download queue at its actual size.
 *
 * The queue is six figures deep from years of subscriptions. A page that lists it
 * newest-first reads as "downloads are broken" when the truth is "downloads are behind
 * two hundred thousand items". These aggregates say which, and which rules promoted
 * things out of the pile.
 */
const QueueStats = () => {
  const [stats, setStats] = useState<QueueStatsType>();
  const [pacing, setPacing] = useState<PacingType>();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let active = true;

    APIClient<QueueStatsType>('/api/queue/stats/')
      .then(response => {
        if (!active) return;
        if (response.status === 200 && response.data) {
          setStats(response.data);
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
  }, []);

  // Pacing lives in redis, the queue lives in elasticsearch: fetched separately so a
  // problem with one never hides the other.
  useEffect(() => {
    let active = true;

    APIClient<PacingType>('/api/queue/pacing/')
      .then(response => {
        if (active && response.status === 200 && response.data) setPacing(response.data);
      })
      .catch(() => undefined);

    return () => {
      active = false;
    };
  }, []);

  if (failed || !stats || stats.total === 0) {
    return null;
  }

  const ignored = stats.by_status.ignore ?? 0;
  const priority = stats.by_status.priority ?? 0;
  const topRules = stats.rules.filter(rule => rule.enabled).slice(0, 4);

  return (
    <div className="queue-stats">
      {pacing && (
        <p className="queue-stats-note">
          {pacing.ceiling.limit > 0 ? (
            <>
              Pace: {pacing.ceiling.used} of {pacing.ceiling.limit} videos this hour
              {pacing.ceiling.resets_in > 0
                ? `, allowance resets in ${Math.ceil(pacing.ceiling.resets_in / 60)} min`
                : ''}
              .{' '}
            </>
          ) : (
            <>Pace: no hourly ceiling set. </>
          )}
          {pacing.gate.held
            ? 'A download is talking to YouTube right now, so other tasks are waiting.'
            : 'Nothing is talking to YouTube at the moment.'}
        </p>
      )}
      <div className="queue-stats-row">
        <span className="queue-stats-big">{formatNumber(stats.pending)}</span>
        <span>waiting</span>
        <span className="queue-stats-sep">·</span>
        <span>{formatNumber(stats.bumped)} promoted</span>
        <span className="queue-stats-sep">·</span>
        <span>{formatNumber(ignored)} ignored</span>
        <span className="queue-stats-sep">·</span>
        <span>{formatNumber(priority)} held at priority</span>
      </div>

      {stats.never_prioritised > 0 && (
        <p className="queue-stats-note">
          {formatNumber(stats.never_prioritised)} items have never been prioritised, so they sit
          behind everything that has. Downloads are working — they are simply this far back.
        </p>
      )}

      {topRules.length > 0 && (
        <p className="queue-stats-note">
          Rules promoting items:{' '}
          {topRules
            .map(rule => `${rule.label} (${rule.value}, priority ${rule.priority})`)
            .join(' · ')}
        </p>
      )}

      {Object.keys(stats.by_type ?? {}).length > 0 && (
        <p className="queue-stats-note">
          Backlog by kind:{' '}
          {Object.entries(stats.by_type)
            .map(([kind, count]) => `${formatNumber(count)} ${kind}`)
            .join(' · ')}
        </p>
      )}

      {stats.top_channels.length > 0 && (
        <p className="queue-stats-note">
          Largest backlogs:{' '}
          {stats.top_channels
            .slice(0, 3)
            .map(
              channel => `${channel.channel || channel.channel_id} ${formatNumber(channel.count)}`,
            )
            .join(' · ')}
        </p>
      )}
    </div>
  );
};

export default QueueStats;
