// Help text for every queue control, shown as the element's native tooltip.
// The owner reads these to learn the UI, so they state what a control does to
// the archive, not just what it does to the screen.

export const QUEUE_UI_TIPS = {
  vidType:
    'Narrow by video type: Videos = normal uploads, Streams = live and live-archive saves, Shorts = anything under 3 minutes. Every bulk action below obeys this filter.',
  channel:
    'Show only the rows belonging to one channel. The number in brackets is how many queue rows that channel has, so you can see which backlog you are about to act on.',
  error:
    'A failed download keeps its error message and is skipped by the downloader until that message is cleared. Filter to "has error" to review them, then use Clear Errors.',
  search:
    'Searches titles and channel names as you type. Start a word with channel:, title: or id: to search only that field, e.g. channel:welding',
  sort: 'Changes the order of this list. Only queue order and priority order describe what the downloader will do \u2014 the rest are views over the same rows.',
  sortHelp:
    'Live order = this is also the order the downloader works in. View only = the queue itself is untouched; you are looking at the same rows in another order.',
  addToQueue:
    'Set every matching row back to pending so the downloader picks it up again. Nothing is deleted.',
  ignore:
    'Set every matching row to ignored: it stays in the list but the downloader will not touch it. Switch the status filter to "ignored" to find them again.',
  downloadNow:
    'Start downloading every row matching the filters above, not just this page. Each row goes back to pending, gets auto-start so it is eligible for this run, and has its error message cleared \u2014 then a download run is fired immediately that only touches these rows. It stamps no priority bump, so it does not reorder the queue: use Move page N to top for that.',
  movePage: (pageSize: number, page: number) =>
    `Stamp only the ${pageSize} rows on page ${page} with a priority bump, so they beat every keyword rule and come out at the top of priority order. Other pages keep their place.`,
  clearErrors:
    'Clear the stored error message on every matching row so the downloader will try them again. This does not re-queue the rows by itself.',
  forget:
    'Remove every matching row from the download queue. Nothing is deleted from YouTube and already-archived videos are untouched \u2014 this only drops the queue entries.',
} as const;
