// The queue sort orders, mirroring the whitelist in backend/download/views.py
// QUEUE_SORTS. Split into two controls in the UI so the date ordering an
// operator wants is one click away instead of one scroll.

export interface QueueSortOption {
  group: 'Queue' | 'Published' | 'Length' | 'Alphabetical';
  value: string;
  label: string;
}

export const QUEUE_SORTS: QueueSortOption[] = [
  { group: 'Queue', value: 'queue', label: 'queue order (auto first, oldest added)' },
  {
    group: 'Queue',
    value: 'priority',
    label: 'priority order (moved-to-top first)',
  },
  { group: 'Queue', value: 'added-newest', label: 'added to queue: newest first' },
  { group: 'Queue', value: 'added-oldest', label: 'added to queue: oldest first' },
  { group: 'Published', value: 'published-newest', label: 'published: newest first' },
  { group: 'Published', value: 'published-oldest', label: 'published: oldest first' },
  { group: 'Length', value: 'length-longest', label: 'length: longest first' },
  { group: 'Length', value: 'length-shortest', label: 'length: shortest first' },
  { group: 'Alphabetical', value: 'title', label: 'title A\u2013Z' },
  { group: 'Alphabetical', value: 'channel', label: 'channel A\u2013Z' },
];

export const QUEUE_SORT_LABELS: Record<string, string> = Object.fromEntries(
  QUEUE_SORTS.map(sort => [sort.value, sort.label]),
);

/** `live` orders are also the order the downloader works in; the rest are views. */
export interface SortHelp {
  live: boolean;
  help: string;
}

// One entry per sortable order. Kept as data rather than inline JSX so the long
// sentences do not fight prettier's print width, and so the wording an operator
// reads lives in one auditable place.
export const QUEUE_SORT_HELP: Record<string, SortHelp> = {
  queue: {
    live: true,
    help: 'the raw queue: auto-start rows first, then oldest added. The downloader works this list top-down unless a row carries a priority bump.',
  },
  priority: {
    live: true,
    help: 'exactly what the downloader does next: rows with an explicit bump first (Move page N to top, keyword rules), then auto-start rows (Download Now), then oldest added.',
  },
  'added-newest': {
    live: false,
    help: 'newest queue entries at the top \u2014 use it to check what a fresh scan or subscription just added.',
  },
  'added-oldest': {
    live: false,
    help: 'oldest queue entries at the top \u2014 what has been waiting longest.',
  },
  'published-newest': {
    live: false,
    help: 'newest YouTube publish date first \u2014 the view for "what did this channel post lately?".',
  },
  'published-oldest': {
    live: false,
    help: 'oldest YouTube publish date first \u2014 catch a channel up from the beginning.',
  },
  'length-longest': {
    live: false,
    help: 'longest videos first (rows with no reported length last) \u2014 pick something for a long download window.',
  },
  'length-shortest': {
    live: false,
    help: 'shortest videos first (rows with no reported length last) \u2014 clear the quick wins.',
  },
  title: { live: false, help: 'alphabetical by video title.' },
  channel: { live: false, help: 'grouped alphabetically by channel name.' },
};
