import iconRescan from '/img/icon-rescan.svg';
import iconDownload from '/img/icon-download.svg';
import iconAdd from '/img/icon-add.svg';
import iconSubstract from '/img/icon-substract.svg';
import iconGridView from '/img/icon-gridview.svg';
import iconListView from '/img/icon-listview.svg';
import { Fragment, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useOutletContext, useSearchParams } from 'react-router-dom';
import { ConfigType } from './Home';
import loadDownloadQueue from '../api/loader/loadDownloadQueue';
import { OutletContextType } from './Base';
import Pagination, { PaginationType } from '../components/Pagination';
import { ViewStylesEnum, ViewStylesType } from '../configuration/constants/ViewStyle';
import updateDownloadQueue from '../api/actions/updateDownloadQueue';
import updateTaskByName from '../api/actions/updateTaskByName';
import Notifications from '../components/Notifications';
import ScrollToTopOnNavigate from '../components/ScrollToTop';
import Button from '../components/Button';
import DownloadListItem from '../components/DownloadListItem';
import loadDownloadAggs, { DownloadAggsType } from '../api/loader/loadDownloadAggs';
import { useUserConfigStore } from '../stores/UserConfigStore';
import updateUserConfig, { UserConfigType } from '../api/actions/updateUserConfig';
import { ApiResponseType, ApiError } from '../functions/APIClient';
import deleteDownloadQueueByFilter from '../api/actions/deleteDownloadQueueByFilter';
import LogPane from '../components/LogPane';
import updateDownloadQueueByFilter, {
  DownloadQueueStatus,
} from '../api/actions/updateDownloadQueueByFilter';
import moveQueuePageToTop from '../api/actions/moveQueuePageToTop';

type Download = {
  auto_start: boolean;
  channel_id: string;
  channel_indexed: boolean;
  channel_name: string;
  duration: string;
  message?: string;
  published: string | null;
  status: string;
  timestamp: number | null;
  title: string;
  vid_thumb_url: string | null;
  vid_type: string;
  youtube_id: string;
  _index: string;
  _score: number;
};

export type DownloadResponseType = {
  data?: Download[];
  config?: ConfigType;
  paginate?: PaginationType;
};

// Mirrors the whitelist in backend/download/views.py QUEUE_SORTS, split into
// two controls so the date ordering the operator wants is one click away.
const QUEUE_SORTS: { group: string; value: string; label: string }[] = [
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
  { group: 'Alphabetical', value: 'title', label: 'title A–Z' },
  { group: 'Alphabetical', value: 'channel', label: 'channel A–Z' },
];

const QUEUE_SORT_LABELS: Record<string, string> = Object.fromEntries(
  QUEUE_SORTS.map(sort => [sort.value, sort.label]),
);

// Help text for every queue control. Kept here rather than inline so the long
// sentences do not fight prettier's print width, and so the wording an
// operator is about to read lives in one auditable place.
type SortHelp = { live: boolean; help: string };

const QUEUE_SORT_HELP: Record<string, SortHelp> = {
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
    help: 'newest queue entries at the top — use it to check what a fresh scan or subscription just added.',
  },
  'added-oldest': {
    live: false,
    help: 'oldest queue entries at the top — what has been waiting longest.',
  },
  'published-newest': {
    live: false,
    help: 'newest YouTube publish date first — the view for "what did this channel post lately?".',
  },
  'published-oldest': {
    live: false,
    help: 'oldest YouTube publish date first — catch a channel up from the beginning.',
  },
  'length-longest': {
    live: false,
    help: 'longest videos first (rows with no reported length last) — pick something for a long download window.',
  },
  'length-shortest': {
    live: false,
    help: 'shortest videos first (rows with no reported length last) — clear the quick wins.',
  },
  title: { live: false, help: 'alphabetical by video title.' },
  channel: { live: false, help: 'grouped alphabetically by channel name.' },
};

const QUEUE_UI_TIPS = {
  vidType:
    'Narrow by video type: Videos = normal uploads, Streams = live and live-archive saves, Shorts = anything under 3 minutes. Every bulk action below obeys this filter.',
  channel:
    'Show only the rows belonging to one channel. The number in brackets is how many queue rows that channel has, so you can see which backlog you are about to act on.',
  error:
    'A failed download keeps its error message and is skipped by the downloader until that message is cleared. Filter to "has error" to review them, then use Clear Errors.',
  search:
    'Searches titles and channel names as you type. Start a word with channel:, title: or id: to search only that field, e.g. channel:welding',
  sort: 'Changes the order of this list. Only queue order and priority order describe what the downloader will do — the rest are views over the same rows.',
  sortHelp:
    'Live order = this is also the order the downloader works in. View only = the queue itself is untouched; you are looking at the same rows in another order.',
  addToQueue:
    'Set every matching row back to pending so the downloader picks it up again. Nothing is deleted.',
  ignore:
    'Set every matching row to ignored: it stays in the list but the downloader will not touch it. Switch the status filter to "ignored" to find them again.',
  downloadNow:
    'Start downloading every row matching the filters above, not just this page. Each row goes back to pending, gets auto-start so it is eligible for this run, and has its error message cleared — then a download run is fired immediately that only touches these rows. It stamps no priority bump, so it does not reorder the queue: use Move page N to top for that.',
  movePage: (pageSize: number, page: number) =>
    `Stamp only the ${pageSize} rows on page ${page} with a priority bump, so they beat every keyword rule and come out at the top of priority order. Other pages keep their place.`,
  clearErrors:
    'Clear the stored error message on every matching row so the downloader will try them again. This does not re-queue the rows by itself.',
  forget:
    'Remove every matching row from the download queue. Nothing is deleted from YouTube and already-archived videos are untouched — this only drops the queue entries.',
};

// The one-line caption under the sort control: says out loud whether the
// chosen order changes what gets downloaded or only what you are looking at.
const SortHelpLine = ({ sortKey }: { sortKey: string }) => {
  const help = QUEUE_SORT_HELP[sortKey];
  if (!help) return null;
  return (
    <p
      className="queue-sort-help"
      title={QUEUE_UI_TIPS.sortHelp}
      style={{ margin: '0 0 12px', fontSize: '0.85rem', opacity: 0.75 }}
    >
      <b>{help.live ? 'Live order' : 'View only'}</b>
      {': '}
      {help.help}
      {help.live ? null : <i> (download order unchanged)</i>}
    </p>
  );
};

const Download = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const { userConfig, setUserConfig } = useUserConfigStore();
  const { currentPage, setCurrentPage } = useOutletContext() as OutletContextType;

  const channelFilterFromUrl = searchParams.get('channel');
  const ignoredOnlyParam = searchParams.get('ignored');
  const vidTypeFilterFromUrl = searchParams.get('vid-type');
  const errorFilterFromUrl = searchParams.get('error');
  const sortFromUrl = searchParams.get('sort') || 'queue';

  const [refreshNonce, setRefreshNonce] = useState(0);
  const [showHiddenForm, setShowHiddenForm] = useState(false);
  const [addAsAutoStart, setAddAsAutoStart] = useState(false);
  const [addAsFlat, setAddAsFlat] = useState(false);
  const [addAsForce, setAddAsForce] = useState(false);
  const [searchInput, setSearchInput] = useState('');
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false);
  const [downloadPending, setDownloadPending] = useState(false);
  const [rescanPending, setRescanPending] = useState(false);
  const [showLogs, setShowLogs] = useState(false);
  const [pageMovePending, setPageMovePending] = useState(false);
  const [pageMoveNotice, setPageMoveNotice] = useState<string | null>(null);

  // Per-item status changes are applied locally and NOT followed by a list
  // refresh. "Download now" moves an item out of the pending filter, so a
  // refresh used to make the card vanish under the cursor — and a list that
  // shrinks past the viewport's scroll offset makes the browser clamp the
  // scroll position, i.e. "the page jumped to the top". Optimistic local state
  // keeps every card exactly where it was so the next one can be queued.
  const [statusOverrides, setStatusOverrides] = useState<Record<string, string>>({});

  // Scroll guard for refreshes that ARE justified (bulk actions, filter
  // changes): remember where the operator was and put them back after the new
  // list commits, next frame, so a shorter document cannot clamp us first.
  const scrollAnchor = useRef<number | null>(null);

  const [lastVideoCount, setLastVideoCount] = useState(0);

  const [downloadQueueText, setDownloadQueueText] = useState('');

  const [downloadResponse, setDownloadResponse] = useState<ApiResponseType<DownloadResponseType>>();
  const [downloadAggsResponse, setDownloadAggsResponse] =
    useState<ApiResponseType<DownloadAggsType>>();

  const { data: downloadResponseData } = downloadResponse ?? {};
  const { data: downloadAggsResponseData } = downloadAggsResponse ?? {};

  const downloadList = downloadResponseData?.data;
  const pagination = downloadResponseData?.paginate;
  const channelAggsList = downloadAggsResponseData?.buckets;

  const downloadCount = pagination?.total_hits;

  const channel_filter_name =
    downloadResponseData?.data?.length && downloadResponseData?.data?.length > 0
      ? downloadResponseData?.data[0].channel_name
      : '';

  const viewStyle = userConfig.view_style_downloads;
  const gridItems = userConfig.grid_items;
  const showIgnored =
    ignoredOnlyParam !== null ? ignoredOnlyParam === 'true' : userConfig.show_ignored_only;

  const showIgnoredFilter = showIgnored ? 'ignore' : 'pending';

  const isGridView = viewStyle === ViewStylesEnum.Grid;
  const gridView = isGridView ? `boxed-${gridItems}` : '';
  const gridViewGrid = isGridView ? `grid-${gridItems}` : '';

  const handleUserConfigUpdate = async (config: Partial<UserConfigType>) => {
    const updatedUserConfig = await updateUserConfig(config);
    const { data: updatedUserConfigData } = updatedUserConfig;

    if (updatedUserConfigData) {
      setUserConfig(updatedUserConfigData);
    }
  };

  const refreshDownloadQueue = (opts: { keepScroll?: boolean } = {}) => {
    if (opts.keepScroll !== false) {
      scrollAnchor.current = window.scrollY;
    }
    setRefreshNonce(current => current + 1);
  };

  // Put the operator back where they were once the replacement list has
  // painted. requestAnimationFrame keeps this after the browser's own clamp.
  useLayoutEffect(() => {
    if (scrollAnchor.current === null) return;
    const target = scrollAnchor.current;
    scrollAnchor.current = null;

    requestAnimationFrame(() => window.scrollTo(0, target));
  }, [downloadResponse]);

  const markStatusLocally = (youtubeId: string, status: string) => {
    setStatusOverrides(previous => ({ ...previous, [youtubeId]: status }));
  };

  useEffect(() => {
    (async () => {
      const videosResponse = await loadDownloadQueue(
        currentPage,
        channelFilterFromUrl,
        vidTypeFilterFromUrl,
        errorFilterFromUrl,
        showIgnored,
        searchInput,
        sortFromUrl,
      );
      const { data: channelResponseData } = videosResponse ?? {};
      const videoCount = channelResponseData?.paginate?.total_hits;

      if (videoCount && lastVideoCount !== videoCount) {
        setLastVideoCount(videoCount);
      }

      setDownloadResponse(videosResponse);
    })();

    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    channelFilterFromUrl,
    vidTypeFilterFromUrl,
    errorFilterFromUrl,
    currentPage,
    showIgnored,
    searchInput,
    sortFromUrl,
    refreshNonce,
  ]);

  useEffect(() => {
    (async () => {
      const downloadAggs = await loadDownloadAggs(showIgnored);

      setDownloadAggsResponse(downloadAggs);
    })();
  }, [lastVideoCount, showIgnored]);

  const handleBulkStatusUpdate = async (status: DownloadQueueStatus) => {
    await updateDownloadQueueByFilter(
      showIgnoredFilter,
      channelFilterFromUrl,
      vidTypeFilterFromUrl,
      errorFilterFromUrl,
      status,
    );
    refreshDownloadQueue();
  };

  // "Move this page to the top": the page is resolved on the SERVER with the
  // same filter, sort and per-user page_size the list request just used, so
  // exactly the rows on screen get promoted -- not the whole 242k pending set.
  // Switching to the priority order afterwards is what makes the result visible
  // without hunting for it.
  const handleMovePageToTop = async () => {
    setPageMovePending(true);
    setPageMoveNotice(null);
    try {
      const response = await moveQueuePageToTop({
        page: currentPage || 1,
        sort: sortFromUrl,
        filter: showIgnoredFilter as 'pending' | 'ignore',
        channel: channelFilterFromUrl,
        vid_type: vidTypeFilterFromUrl,
        error: errorFilterFromUrl,
        q: searchInput,
      });
      const moved = response?.data?.updated ?? 0;
      const pageNumber = response?.data?.page?.page ?? (currentPage || 1);
      setPageMoveNotice(
        moved
          ? `Moved ${moved} row${moved === 1 ? '' : 's'} from page ${pageNumber} to the front of the queue.`
          : 'Nothing on that page to move.',
      );

      const params = new URLSearchParams(searchParams);
      if (sortFromUrl !== 'priority') params.set('sort', 'priority');
      setSearchParams(params);
      setCurrentPage(1);
      refreshDownloadQueue({ keepScroll: false });
    } catch (error) {
      setPageMoveNotice((error as ApiError)?.message || 'Move to top failed.');
    } finally {
      setPageMovePending(false);
    }
  };

  return (
    <>
      <title>TA | Downloads</title>
      <ScrollToTopOnNavigate />
      <LogPane open={showLogs} onClose={() => setShowLogs(false)} />
      <div className="boxed-content">
        <div className="title-bar">
          <h1>Downloads {channelFilterFromUrl && ` for ${channel_filter_name}`}</h1>
          <Button onClick={() => setShowLogs(!showLogs)}>{showLogs ? 'Hide Logs' : 'Logs'}</Button>
        </div>
        <Notifications
          pageName="download"
          update={rescanPending || downloadPending}
          setShouldRefresh={isDone => {
            if (!isDone) {
              setRescanPending(false);
              setDownloadPending(false);
              refreshDownloadQueue();
            }
          }}
        />
        <div id="downloadControl"></div>
        <div className="info-box info-box-3">
          <div className="icon-text">
            <img
              id="rescan-icon"
              className={rescanPending ? 'rotate-img' : ''}
              onClick={async () => {
                setRescanPending(!rescanPending);
                await updateTaskByName('update_subscribed');
              }}
              src={iconRescan}
              alt="rescan-icon"
            />
            <p>Rescan subscriptions</p>
          </div>
          <div className="icon-text">
            <img
              id="download-icon"
              className={downloadPending ? 'bounce-img' : ''}
              onClick={async () => {
                setDownloadPending(!downloadPending);
                await updateTaskByName('download_pending');
              }}
              src={iconDownload}
              alt="download-icon"
            />
            <p>Start download</p>
          </div>
          <div className="icon-text">
            <img
              className={showHiddenForm ? 'pulse-img' : ''}
              onClick={() => {
                setShowHiddenForm(!showHiddenForm);
              }}
              src={iconAdd}
              alt="add-icon"
            />
            <p>Add to download queue</p>

            {showHiddenForm && (
              <div className="show-form">
                <div>
                  <div className="toggle">
                    <div className="toggleBox">
                      <input
                        id="hide_watched"
                        type="checkbox"
                        checked={addAsFlat}
                        onChange={() => setAddAsFlat(!addAsFlat)}
                      />
                      {addAsFlat ? (
                        <label htmlFor="" className="onbtn">
                          On
                        </label>
                      ) : (
                        <label htmlFor="" className="ofbtn">
                          Off
                        </label>
                      )}
                    </div>
                    <span>Fast add</span>
                  </div>
                  <div className="toggle">
                    <div className="toggleBox">
                      <input
                        id="add_force"
                        type="checkbox"
                        checked={addAsForce}
                        onChange={() => setAddAsForce(!addAsForce)}
                      />
                      {addAsForce ? (
                        <label htmlFor="" className="onbtn">
                          On
                        </label>
                      ) : (
                        <label htmlFor="" className="ofbtn">
                          Off
                        </label>
                      )}
                    </div>
                    <span>Re-Download</span>
                  </div>
                  <div className="toggle">
                    <div className="toggleBox">
                      <input
                        id="hide_watched"
                        type="checkbox"
                        checked={addAsAutoStart}
                        onChange={() => setAddAsAutoStart(!addAsAutoStart)}
                      />
                      {addAsAutoStart ? (
                        <label htmlFor="" className="onbtn">
                          On
                        </label>
                      ) : (
                        <label htmlFor="" className="ofbtn">
                          Off
                        </label>
                      )}
                    </div>
                    <span>Auto Download</span>
                  </div>
                  <textarea
                    value={downloadQueueText}
                    onChange={e => setDownloadQueueText(e.target.value)}
                    cols={40}
                    rows={4}
                    placeholder="Enter at least one video, channel or playlist id/URL here..."
                  />
                  <Button
                    label="Add to queue"
                    onClick={async () => {
                      if (downloadQueueText.trim()) {
                        await updateDownloadQueue({
                          youtubeIdStrings: downloadQueueText,
                          autostart: addAsAutoStart,
                          flat: addAsFlat,
                          force: addAsForce,
                        });
                        setDownloadQueueText('');
                        refreshDownloadQueue();
                        setShowHiddenForm(false);
                      }
                    }}
                  />{' '}
                </div>
              </div>
            )}
          </div>
        </div>
        <div className="view-controls three">
          <div className="toggle">
            <span>Show only ignored videos:</span>
            <div className="toggleBox">
              <input
                id="showIgnored"
                onChange={() => {
                  handleUserConfigUpdate({ show_ignored_only: !showIgnored });
                  const newParams = new URLSearchParams();
                  newParams.set('ignored', String(!showIgnored));
                  setSearchParams(newParams);
                  refreshDownloadQueue();
                }}
                type="checkbox"
                checked={showIgnored}
              />
              {!showIgnored && (
                <label htmlFor="" className="ofbtn">
                  Off
                </label>
              )}
              {showIgnored && (
                <label htmlFor="" className="onbtn">
                  On
                </label>
              )}
            </div>
          </div>
          <div className="view-icons">
            {isGridView && (
              <div className="grid-count">
                {gridItems < 7 && (
                  <img
                    src={iconAdd}
                    onClick={() => {
                      handleUserConfigUpdate({ grid_items: gridItems + 1 });
                    }}
                    alt="grid plus row"
                  />
                )}
                {gridItems > 3 && (
                  <img
                    src={iconSubstract}
                    onClick={() => {
                      handleUserConfigUpdate({ grid_items: gridItems - 1 });
                    }}
                    alt="grid minus row"
                  />
                )}
              </div>
            )}

            <img
              src={iconGridView}
              onClick={() => {
                handleUserConfigUpdate({
                  view_style_downloads: ViewStylesEnum.Grid as ViewStylesType,
                });
              }}
              alt="grid view"
            />
            <img
              src={iconListView}
              onClick={() => {
                handleUserConfigUpdate({
                  view_style_downloads: ViewStylesEnum.List as ViewStylesType,
                });
              }}
              alt="list view"
            />
          </div>
        </div>
        <h3>
          Total videos in queue: {downloadCount}
          {downloadCount == 10000 && '+'}{' '}
          {sortFromUrl !== 'queue' && (
            <>
              {' - sorted by '}
              <i>{QUEUE_SORT_LABELS[sortFromUrl] || sortFromUrl}</i>
            </>
          )}
          {channelFilterFromUrl && (
            <>
              {' - from channel '}
              <i>{channel_filter_name}</i>
            </>
          )}
          {vidTypeFilterFromUrl && (
            <>
              {' - by type '}
              <i>{vidTypeFilterFromUrl}</i>
            </>
          )}
        </h3>
        {/* Always open. This panel used to hide behind a "Show Advanced"
            button, which meant the sort order — and the only way to search a
            channel — was invisible unless you knew to click it. */}
        <div className="settings-group">
          <h3>Search &amp; Filter</h3>
          <select
              name="vid_type_filter"
              id="vid_type_filter"
              title={QUEUE_UI_TIPS.vidType}
              value={vidTypeFilterFromUrl || 'all'}
              onChange={async event => {
                const value = event.currentTarget.value;
                const params = searchParams;
                if (value !== 'all') {
                  params.set('vid-type', value);
                } else {
                  params.delete('vid-type');
                }
                setSearchParams(params);
              }}
            >
              <option value="all">all types</option>
              <option value="videos">Videos</option>
              <option value="streams">Streams</option>
              <option value="shorts">Shorts</option>
            </select>
            {channelAggsList && channelAggsList.length > 1 && (
              <select
                name="channel_filter"
                id="channel_filter"
                title={QUEUE_UI_TIPS.channel}
                value={channelFilterFromUrl || 'all'}
                onChange={async event => {
                  const value = event.currentTarget.value;

                  const params = searchParams;
                  if (value !== 'all') {
                    params.set('channel', value);
                  } else {
                    params.delete('channel');
                  }

                  setSearchParams(params);
                }}
              >
                <option value="all">all channels</option>
                {channelAggsList.map(channel => {
                  const [name, id] = channel.key;
                  const count = channel.doc_count;

                  return (
                    <option key={id} value={id}>
                      {name} ({count})
                    </option>
                  );
                })}
              </select>
            )}
            <select
              name="error_filter"
              id="error_filter"
              title={QUEUE_UI_TIPS.error}
              value={errorFilterFromUrl || 'all'}
              onChange={async event => {
                const value = event.currentTarget.value;
                const params = searchParams;
                if (value !== 'all') {
                  params.set('error', value);
                } else {
                  params.delete('error');
                }
                setSearchParams(params);
              }}
            >
              <option value="all">all error state</option>
              <option value="true">has error</option>
              <option value="false">has no error</option>
            </select>
            <input
              type="text"
              placeholder="Search title and channel — or channel:name, title:word, id:VIDEOID"
              value={searchInput}
              onChange={e => setSearchInput(e.target.value)}
              title={QUEUE_UI_TIPS.search}
              style={{ minWidth: '34ch' }}
            />
            {searchInput && <Button onClick={() => setSearchInput('')}>Clear</Button>}
            {/* Sort lives next to the search box, not in a hidden panel: the
                queue previously had exactly one order and no way to ask "what
                did this channel post most recently?". */}
            <select
              name="queue_sort"
              id="queue_sort"
              title={QUEUE_UI_TIPS.sort}
              value={sortFromUrl}
              onChange={event => {
                const value = event.currentTarget.value;
                const params = searchParams;
                if (value !== 'queue') {
                  params.set('sort', value);
                } else {
                  params.delete('sort');
                }
                setSearchParams(params);
              }}
            >
              {QUEUE_SORTS.map(sort => (
                <option key={sort.value} value={sort.value}>
                  {sort.label}
                </option>
              ))}
            </select>
            <SortHelpLine sortKey={sortFromUrl} />

            <h3>Bulk actions</h3>
            <p>
              Applied filtered by status <i>'{showIgnoredFilter}'</i>
              {vidTypeFilterFromUrl && (
                <span>
                  {' '}
                  and by type: <i>'{vidTypeFilterFromUrl}'</i>
                </span>
              )}
              {channelFilterFromUrl && (
                <span>
                  {' '}
                  and by channel: <i>'{channel_filter_name}'</i>
                </span>
              )}
              {errorFilterFromUrl && (
                <span>
                  {' '}
                  and by error state: <i>'{errorFilterFromUrl}'</i>
                </span>
              )}
            </p>
            <div>
              {showIgnored ? (
                <div className="button-box">
                  <Button
                    onClick={() => handleBulkStatusUpdate('pending')}
                    title={QUEUE_UI_TIPS.addToQueue}
                  >
                    Add to Queue
                  </Button>
                </div>
              ) : (
                <div className="button-box">
                  <Button
                    onClick={() => handleBulkStatusUpdate('ignore')}
                    title={QUEUE_UI_TIPS.ignore}
                  >
                    Ignore
                  </Button>
                  <Button
                    onClick={() => handleBulkStatusUpdate('priority')}
                    title={QUEUE_UI_TIPS.downloadNow}
                  >
                    Download Now
                  </Button>
                  <Button
                    onClick={handleMovePageToTop}
                    disabled={pageMovePending}
                    title={QUEUE_UI_TIPS.movePage(
                      userConfig.page_size,
                      currentPage || 1,
                    )}
                  >
                    {pageMovePending ? 'Moving…' : `Move page ${currentPage || 1} to top`}
                  </Button>
                  <Button
                    onClick={() => handleBulkStatusUpdate('clear_error')}
                    title={QUEUE_UI_TIPS.clearErrors}
                  >
                    Clear Errors
                  </Button>
                </div>
              )}
            </div>
            {pageMoveNotice && (
              <p className="queue-page-move-notice" role="status">
                {pageMoveNotice}
              </p>
            )}
            <div className="button-box">
              {showDeleteConfirm ? (
                <>
                  <Button
                    className="danger-button"
                    onClick={async () => {
                      await deleteDownloadQueueByFilter(
                        showIgnoredFilter,
                        channelFilterFromUrl,
                        vidTypeFilterFromUrl,
                      );
                      refreshDownloadQueue();
                      setShowDeleteConfirm(false);
                    }}
                  >
                    Confirm
                  </Button>
                  <Button onClick={() => setShowDeleteConfirm(false)}>Cancel</Button>
                </>
              ) : (
                <Button
                  onClick={() => setShowDeleteConfirm(!showDeleteConfirm)}
                  title={QUEUE_UI_TIPS.forget}
                >
                  Forget
                </Button>
              )}
            </div>
        </div>
      </div>

      <div className={`boxed-content ${gridView}`}>
        <div className={`video-list ${viewStyle} ${gridViewGrid}`}>
          {downloadList &&
            downloadList?.map(download => {
              // A status the operator just set in this session wins over what
              // the last fetch returned, so the card stays exactly where it is
              // instead of disappearing from the pending list mid-scroll.
              const override = statusOverrides[download.youtube_id];
              const item = override ? { ...download, status: override } : download;

              return (
                <Fragment
                  key={`${download.channel_id}_${download.timestamp}_${download.youtube_id}`}
                >
                  <DownloadListItem
                    download={item}
                    setRefresh={() => refreshDownloadQueue()}
                    onStatusChange={markStatusLocally}
                  />
                </Fragment>
              );
            })}
        </div>
      </div>

      <div className="boxed-content">
        {pagination && <Pagination pagination={pagination} setPage={setCurrentPage} />}
      </div>
    </>
  );
};

export default Download;
