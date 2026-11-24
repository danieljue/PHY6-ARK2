import { QUEUE_SORTS } from '../configuration/constants/QueueSorts';
import { QUEUE_UI_TIPS } from '../configuration/constants/QueueUiTips';
import type { DownloadAggsType } from '../api/loader/loadDownloadAggs';
import Button from './Button';
import SortHelpLine from './SortHelpLine';

export type QueueParamKey = 'vid-type' | 'channel' | 'error' | 'sort';

export interface QueueSearchPanelProps {
  /** Current value from the URL, or null when unset. */
  vidType: string | null;
  channel: string | null;
  error: string | null;
  sort: string;
  searchInput: string;
  channelAggs?: DownloadAggsType['buckets'] | null;
  /** Called with null when a filter goes back to "all". */
  onParamChange: (key: QueueParamKey, value: string | null) => void;
  onSearchInputChange: (value: string) => void;
}

/**
 * The search and filter row above the queue.
 *
 * Controlled on purpose: every value is a URL search param owned by the page, and
 * every change is reported as (key, value) with null meaning "drop the param".
 * The panel never touches `searchParams` itself, so the page stays the only place
 * that knows how the queue's URL is spelled.
 *
 * Always visible, never behind a disclosure: this row holds the sort order and the
 * only way to search a channel, so hiding it makes both invisible.
 */
const QueueSearchPanel = ({
  vidType,
  channel,
  error,
  sort,
  searchInput,
  channelAggs,
  onParamChange,
  onSearchInputChange,
}: QueueSearchPanelProps) => {
  return (
    <div className="settings-group">
      <h3>Search &amp; Filter</h3>
      <select
        name="vid_type_filter"
        id="vid_type_filter"
        title={QUEUE_UI_TIPS.vidType}
        value={vidType || 'all'}
        onChange={event => {
          const value = event.currentTarget.value;
          onParamChange('vid-type', value === 'all' ? null : value);
        }}
      >
        <option value="all">all types</option>
        <option value="videos">Videos</option>
        <option value="streams">Streams</option>
        <option value="shorts">Shorts</option>
      </select>
      {channelAggs && channelAggs.length > 1 && (
        <select
          name="channel_filter"
          id="channel_filter"
          title={QUEUE_UI_TIPS.channel}
          value={channel || 'all'}
          onChange={event => {
            const value = event.currentTarget.value;
            onParamChange('channel', value === 'all' ? null : value);
          }}
        >
          <option value="all">all channels</option>
          {channelAggs.map(bucket => {
            const [name, id] = bucket.key;

            return (
              <option key={id} value={id}>
                {name} ({bucket.doc_count})
              </option>
            );
          })}
        </select>
      )}
      <select
        name="error_filter"
        id="error_filter"
        title={QUEUE_UI_TIPS.error}
        value={error || 'all'}
        onChange={event => {
          const value = event.currentTarget.value;
          onParamChange('error', value === 'all' ? null : value);
        }}
      >
        <option value="all">all error state</option>
        <option value="true">has error</option>
        <option value="false">has no error</option>
      </select>
      <input
        type="text"
        placeholder="Search title and channel \u2014 or channel:name, title:word, id:VIDEOID"
        value={searchInput}
        onChange={e => onSearchInputChange(e.target.value)}
        title={QUEUE_UI_TIPS.search}
        style={{ minWidth: '34ch' }}
      />
      {searchInput && <Button onClick={() => onSearchInputChange('')}>Clear</Button>}
      {/* Sort sits next to the search box, not in a hidden panel: "what did this
          channel post most recently" is an everyday question about the queue. */}
      <select
        name="queue_sort"
        id="queue_sort"
        title={QUEUE_UI_TIPS.sort}
        value={sort}
        onChange={event => {
          const value = event.currentTarget.value;
          onParamChange('sort', value === 'queue' ? null : value);
        }}
      >
        {QUEUE_SORTS.map(option => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <SortHelpLine sortKey={sort} />
    </div>
  );
};

export default QueueSearchPanel;
