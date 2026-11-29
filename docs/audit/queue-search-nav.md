# Queue / Search / Home / Nav — legacy SPA vs v2 shell audit

Source of truth: `frontend/src/pages/{Download,Home,Search,Base}.tsx`, the components and API wrappers under `frontend/src/{components,api}/`, against the v2 shell `backend/ui/` (templates `ui/queue/*`, `ui/find/page.html`, `ui/continue/page.html`, `ui/words/page.html`, `ui/library/page.html`, `ui/base.html`; views `views.py`, `views_queue_actions.py`, `views_find.py`, `views_continue.py`; `ui/src/find.py`, `ui/src/watchstate.py`, `download/src/queue_page.py`).

Verdicts: **covered** = v2 has it, **partial** = subset/different shape, **missing** = nothing in v2, **drop** = intentionally not carried.

## 1. Queue / Download page (legacy `/downloads`)

### Layout & controls
| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Status filter toggle (`show_ignored_only`, user config + `?ignored=true/false`) | Switches list between `filter=pending` and `filter=ignore` | `filter` select in `queue/page.html:34` (options all/pending/ignored via `chip_list`, `views_queue_actions.py` FILTER_OPTIONS) | covered | high |
| View style grid/list + grid_items 3–6 density (`view_style_downloads`, `grid_items`) | Card grid vs list, column density | none — v2 is a fixed `<table>` (`_rows.html`) | drop (deliberate: table only) | low |
| Total count line `Total videos in queue: N (10000+)` with live "sorted by … / from channel … / by type …" annotations | Shows filtered total + active filter names | `{{ page.total }} videos waiting` in `queue/page.html:12`; active filters visible in the form values + `self_qs` | partial (no explicit "sorted by X" annotation) | med |
| Add to download queue form (textarea, `POST /api/download/` with `autostart/flat/force`) | Paste video/channel/playlist URLs; "Fast add" (flat), "Re-Download" (force), "Auto Download" (autostart) toggles | none — `_rail.html:51-55` states "It cannot remove, ignore or edit a row: that is not a missing button, it is the current policy" | missing | high |
| Rescan subscriptions button (`updateTaskByName('update_subscribed')`) | Kicks the rescan task, spinning icon while pending | none | missing | med |
| Start download button (`updateTaskByName('download_pending')`) | Kicks a download run | partially: flipping auto switch ON dispatches `download_pending.delay(force=True)` (`views.py:229-237`); per-row Download now also starts a run; no standalone "Start now" button | partial | high |
| Logs button → LogPane | see Nav section | none | missing | high |

### Filters (QueueSearchPanel)
| Element | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Vid-type filter (select: `all / videos / streams / shorts` → `?vid-type=`) | Narrows by `vid_type` | none — v2 queue has no vid-type select (only find/continue have one) | missing | med |
| Channel filter (select built from `/api/download/aggs/` channel agg buckets, `name (doc_count)`, shown only when >1 channel) | Narrows to `?channel=<id>` | none — v2 queue parses `channel` (`views.py:91`) but renders no channel select and calls no aggs endpoint | partial (backend ready, no UI) | med |
| Error filter (select: `all` / `true`=has error / `false`=no error → `?error=`) | Filters rows by error message presence | `error` select in `queue/page.html:46-49`, options built from ERROR_OPTIONS `(''→any, 1→with errors, 0→clean only)` (`views_queue_actions.py`) | covered | high |
| Free-text queue search (`q`, sent as-is; supports `channel:name`, `title:word`, `id:VIDEOID` prefixes per placeholder) | Narrows the queue server-side | `q` input `queue/page.html:30`, placeholder "title, channel, or title:word" | partial (v2 placeholder documents fewer prefixes; the prefix grammar comes from the shared query builder, so likely works) | high |
| Sort select (see next table) | Server-side ordering | `sort` select `queue/page.html:40-42`, from `SORTS` in `views.py:39-50` | covered | high |
| SortHelpLine — per-sort caption, "Live order" vs "View only" + "(download order unchanged)" | Explains whether a sort affects download order | none | missing | med |
| All filters in URL (`?channel&vid-type&error&sort&ignored`) | Bookmarkable/shareable queue views | same: `_filters()` (`views.py:79-112`) reads all from query string, invalid values 400 with the offending value named | covered | high |
| Filters auto-submit on change (`data-autosubmit` + Apply fallback) | One-click filter changes, works without JS | same design: `data-autosubmit` form + Apply button (`queue/page.html:27-52`, `enhance.js`) | covered | high |
| Clear link when any param set | Reset all filters | `<a class="clear">` `queue/page.html:51` | covered | low |

### Sort options (legacy `QueueSorts.ts` = v2 `views.py:39-50`, identical whitelist)
`queue` (raw queue: auto-start rows first, then oldest added — live), `priority` (explicit bumps → auto-start → oldest added — live), `added-newest`, `added-oldest`, `published-newest`, `published-oldest`, `length-longest`, `length-shortest`, `title` (A–Z), `channel` (A–Z). Default `queue`. All covered 1:1; only the help captions ("Live order"/"View only") did not come across.

### Bulk actions (QueueBulkActions)
All act on the whole **filtered set** (filter/channel/vid_type/error/q), not just the page; caption spells out the active filters.
| Action | Legacy call | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Add to Queue (ignored view) — bulk `status=pending` | `PATCH /api/download/?filter=ignore…` | none | missing | high |
| Ignore — bulk `status=ignore` | same PATCH | none | missing | high |
| Download Now — bulk `status=priority` | same PATCH | per-row only (`queue_download` POST, `views_queue_actions.py`) | partial | high |
| **Move page N to top** — resolves the visible page server-side with same filter/sort/page_size, promotes exactly those rows (`POST /api/download/priority/`, body `action:top,page,sort,filter,channel,vid_type,error,q`), switches sort to `priority`, reports "Moved N rows…" | see `moveQueuePageToTop.ts`, `Download.tsx:243-274` | none | missing | **high** — the flagship bulk action for a six-figure queue |
| Clear Errors — bulk `status=clear_error` | same PATCH | none | missing | high |
| Forget (with Confirm/Cancel two-step) — `DELETE /api/download/` with filter/channel/vid_type/q; drops matching queue rows, no undo | `deleteDownloadQueueByFilter` | none | missing | high |
| Bulk caption listing active filters ("Applied filtered by status 'pending' and by type…") | transparency of what the bulk action will hit | none | missing | med |

### Per-item actions (DownloadListItem)
| Action | Legacy | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Ignore (`POST /api/download/<id>/ {status:ignore}`) + optimistic local status | card keeps position, no refetch | none (read-only policy) | missing | high |
| Download now (`status=priority`, optimistic) | same | per-row POST `ui:queue_download` `dl/<video_id>/` (`_rows.html:38-52`): pending → start run; ignored → un-ignore then start (button title says so). Staff-gated, POST-only, redirects with `qs` so filters survive, refuses second run when one is active, read-only mode refuses with 503 | covered (single-row) | high |
| Add to queue / Forget (ignored rows) (`status=pending`, `DELETE /api/download/<id>/`) | card-level | none | missing | med |
| Delete on errored rows (`DELETE /api/download/<id>/`) | clears an errored row + its message | none | missing | med |
| Error message display (`download.message`, red) | shows yt-dlp failure text | `row.message` under title `_rows.html:24` | covered | high |
| Status badges: ignored / queued / "download now" / vid_type / auto | per-card tags | status badge + `auto` badge `_rows.html:19-20`; no vid_type badge on queue rows | partial | low |
| Channel link (indexed) / plain name (not indexed), YouTube watch link on title | navigation | title → `ui:video`; channel name plain text only (`_rows.html:26`) | partial (no YT external link on queue rows, channel not linked) | med |
| Published date + duration + youtube id line | metadata | Length (duration), Added (timestamp) columns; no published date, no id column | partial | low |

### Pagination
| Behaviour | Legacy | v2 | Verdict |
|---|---|---|---|
| Page size | `userConfig.page_size` (per-user setting) | `?size=` param, default 50, max 200 (`queue_page.py:39-42`); not a user setting in v2 | partial |
| Page controls | First / prev_pages window / "Page N >" / next_pages / "Last (N)" / "Max (N)" when `max_hits` | prev/next links only + "rows a–b of N · page x of y" (`queue/page.html:57-66`) | partial (no numbered pages, no jump-to-last; deliberate simplification) |
| Keyboard paging: ← / → arrows move page (skipped when a video overlay is open) | `Pagination.tsx:41-72` | none | missing (low-med) |
| `max_hits` cap display ("Max (last_page)") | ES 10k result window handling | find page names the window (`find/page.html:194-200`); queue relies on page range 1–100_000 | partial |

### Rail
| Element | Legacy | v2 | Verdict |
|---|---|---|---|
| AutoDownloadToggle — optimistic switch, polls `/api/download/auto/` every 20 s + on focus, OFF ≠ stopped copy, "Run dispatched" notice, started_task id | see `AutoDownloadToggle.tsx` | `auto` rail form POST `ui:queue_auto` (`_rail.html:12-21`, `views.py:201-244`): on = resume + dispatch run now; select + data-autosubmit; staff only; messages feedback | covered (different mechanism: form POST vs fetch/poll; no 20 s polling, no per-second live re-read) |
| QueueStats — `/api/queue/stats/`: pending/bumped/ignored/priority counts, never_prioritised note, top promoting rules (top 4), backlog by kind, top 3 channels; `/api/queue/pacing/`: hourly ceiling used/limit + resets-in, gate held message | see `QueueStats.tsx` | `Waiting` rail card shows `counts.by_status` only (`_rail.html:34-47`); "queue index did not answer — counts are unknown, not zero" honesty matches | partial (bulk of stats missing) |
| Notifications — polls `/api/notification/?filter=download` every 1 s, task title/messages, level class, progress bar, Stop button (`POST /api/task/by-id/<id>/ {command:stop}`) | `Notifications.tsx` | none in v2 (Django messages flash only) | missing (high) |

### Behavioural details worth keeping
- **Optimistic per-item status** (`statusOverrides`): "Download now" must not refetch — a card that leaves the pending filter disappears mid-click; v2's redirect-with-qs achieves the same by re-rendering server-side. Covered by design.
- **Scroll anchor** after justified refreshes (`scrollAnchor` + `requestAnimationFrame`) — irrelevant server-side; the POST-redirect-GET cannot clamp scroll the same way. Drop.
- Error visibility: v2 renders "Could not read the queue" / `PageRefused` text instead of an empty list (`queue/page.html:16-17`, `_rows.html` empty state distinguishing "filter too narrow" vs "genuinely empty"). Legacy had no such distinction. Covered (improved).

## 2. Search (legacy `/search`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Multi-search box, debounced 300 ms, Enter forces refetch | Live-as-you-type archive search | Find page `q` input — explicit submit only, no debounce/live results | partial (server-rendered shell cannot do live search without breaking "no scripts" posture) | med |
| Query types: `simple` (implied, titles/channels/playlists), `video:`, `channel:`, `playlist:`, `full:` (subtitles) with sub-keys `active:yes/no`, `subscribed:yes/no`, `lang:`, `source:auto/user`, `channel:` inside full | Keyword grammar, four result sections (Video/Channel/Playlist/Fulltext) | v2 splits by surface: **Find** (titles/descriptions/tags/channel names, videos only), **Words** (captions: q + relax match + channel/video/lang scope filters, `words/page.html`), Find/Library for channels & playlists. No `video:/channel:/playlist:` prefix grammar | partial | high |
| Example queries + keywords cheatsheet (SearchExampleQueries: 5 examples, full keyword tree) | Teaches the grammar on the empty state | Find page empty state has statlines explaining all-words vs exact phrase, filters, sorts; Words page has its own guidance. No examples list | partial | med |
| Caption filter chips: `any / auto / manual / asr(transcribed) / none(silent)` with "videos a phrase search cannot reach" note | Narrows video results by caption track | Find has `has: any / with a transcript / without a transcript` (`find.py` HAS) — coarser; Words page scopes by lang/channel/video | partial | med |
| `TranscriptMatches` — separate parallel request, top 8 caption moments per query, must not slow/break main results | Inline transcript hits | **Words** page is this feature as its own screen (rows = video + second + line) | covered (different layout: separate page vs inline section) | high |
| Stale-answer guard: AbortController + request sequence number | A slow answer for a half-typed phrase never paints over the newest query | Irrelevant server-side (one GET = one answer) | drop | low |
| Deep link `?query=` (e.g. from video tags) | Pre-filled search | Find `?q=` carries the words; pagination links re-carry them | covered | med |
| Result metadata | video cards (thumb, channel, watched, progress), channel cards, playlist cards, fulltext rows | Find table: transcript badge, title→video, channel→channel, length, size, date downloaded; `row-note` vid_type for non-videos | partial (no thumbnails on search results in v2) | med |
| Sort | none in legacy search (relevance implicit) | Find has sorts: `relevance` (best match), `newest` (newest downloaded), `oldest`, `duration` (longest first), `size` (biggest file first), `views` (most views) — `find.py:51-59` | covered (v2 superset) | med |
| Match mode | not in legacy (except keyword grammar) | `exact` select: `''`=all words (every word must appear in the same field) vs `1`=exact phrase (`multi_match type:phrase`), carried through paging | covered | high |
| Pagination | legacy search was unpaged (single result set per section) | 50 rows/page, max 200 pages (ES result window), gte/eq count relation ("at least N"), no next link past the window, "search without filters" recovery link on zero hits | covered (v2 superset) | high |
| Saved/recent searches | **none in legacy** | none in v2 | drop (nothing to port) | n/a |
| Error surface | "Search failed: <msg>" role=alert | 503 page: "The search did not run…" — index failure is never an empty table | covered | high |

## 3. Home / Continue

| Element / behaviour | Legacy (`Home.tsx`) | v2 (`continue/page.html`, `views_continue.py`) | Verdict | Value |
|---|---|---|---|---|
| Continue Watching row — `loadVideoListByFilter({watch:'continue'})`, cards with progress bars and resume (`player.position`) | Continues playback at saved position via video page | **Unfinished** page: unwatched-flag listing, newest downloaded first; sub states for flag_unknown / archive_empty / never_set / all_watched / none_of_type / past_end; explicit "the index keeps a flag, not a playhead — this page cannot say where you stopped" | partial (no playhead/resume — the data doesn't exist in the index; honest about it) | med |
| Recent Videos grid + Filterbar (hide watched toggle, vid_type filter, sort by/order user config, layout height) | Full filterbar with URL state | Find (all words) + Unfinished (type tabs any/videos/shorts/streams via `watchstate.TYPES`) + Library (channels, needs-transcript tab, order select) split across pages | partial | med |
| Inline embeddable player (`?videoId=`) on home/search | Watch without leaving the list | v2 has a video page with transcript (playable flag shown); no in-list embed | drop (deliberate: shell is read/browse-first) | low |
| Empty-archive hint linking to Downloads to start scan | Onboarding | none (Continue has rich empty-state prose; no "go start a scan" pointer) | missing | low |
| Pagination | shared Pagination (see above) | prev/next + counts | partial | low |
| Home title-bar "Continue Watching"/"Recent Videos" | sections | single-page-per-purpose design | covered | low |

## 4. Nav / chrome

| Element / behaviour | Legacy | v2 | Verdict | Value |
|---|---|---|---|---|
| Top nav: home, channels, playlists, downloads (admin), search icon, settings, logout | `Navigation.tsx` | `base.html:25-47`: Queue, Find, Words, Library, Channels, Playlists, Continue + admin (Transcribing, Status, Integrity, Posture, Curate) + Settings; active-link `class="on"`; sign-out is a POST form (CSRF); user name shown | covered | high |
| UI switch link (`/v2/` "New UI" ↔ `/` "Old UI") | cross-link between interfaces | `base.html:47` "Old UI" link back | covered | med |
| Admin gating of Downloads nav item | `useIsAdmin()` | `{% if request.user.is_staff %}` block | covered | high |
| Notifications pane (poll 1 s, progress bars, stop-task buttons) | Downloads rail | none | missing | high |
| LogPane — `/api/logs/?lines=N` poll 3 s, lines 500/1000/2000/5000, Pause/Follow, text filter, Problems-only (ERROR/CRITICAL/Traceback/Bad Request/… regex with WARNING excluded, count badge), collapse identical lines with `xN` count keeping first-seen order, Copy (clipboard w/ selection fallback), offline/last-updated status | see `LogPane.tsx` | none | missing | **high** — its dedupe/collapse and honest "problems" regex are hard-won behaviour |
| Footer: © years, version, upstream-update notice ("X available", breaking-changes flag, release link), About/GitHub/Docker/Discord/Reddit links | `Footer.tsx` | one static line: "Server-rendered. No scripts, no bundle…" | drop (deliberate: shell has no version/update plumbing) | low |
| Scroll restore after refresh (`scrollAnchor`) | queue only | not applicable (full page loads) | drop | low |
| ScrollToTopOnNavigate | every page | not applicable | drop | low |
| LoadingIndicator (`lds-ring`) | used around fetches | not applicable | drop | low |
| FormattedNumber (compact long notation ≥1M) | stats/counts | `shortcount` filter in rail counts | covered | low |
| Keyboard shortcuts: ← / → pagination | Pagination.tsx | none | missing | low |
| Django messages flash rail | n/a | `shell-messages` in base.html:54-58 (used by auto switch, queue actions) | v2-only (legacy used in-page notices) | high |

## 2. MUST PORT (one-line specs)

1. **Queue bulk actions** (`PATCH /api/download/?filter&channel&vid_type&error&q` with body `{status}`): bulk Ignore, bulk Download Now (`priority`), bulk Clear Errors (`clear_error`), bulk Add to Queue from ignored view — POST forms on the queue page, staff-gated, caption naming the filters in force, redirect back to `self_qs`.
2. **Move page N to top** (`POST /api/download/priority/`, body `action:top,page,sort,filter,channel,vid_type,error,q`): promote exactly the visible page server-side, report "Moved N rows from page P…", then flip the view to `sort=priority`. The highest-value missing feature for a six-figure queue.
3. **Forget (bulk delete queue rows)** (`DELETE /api/download/?filter&channel&vid_type&q`): two-step Confirm/Cancel, acting on the filtered set.
4. **Add-to-queue form** (paste URLs; `POST /api/download/` with `autostart/flat/force`): with the Fast add / Re-Download / Auto Download toggles.
5. **Rescan subscriptions** + a standalone **Start download** button (`POST /api/task/by-name/{update_subscribed,download_pending}/`).
6. **Queue stats card** (`/api/queue/stats/` + `/api/queue/pacing/`): waiting/promoted/ignored/priority counts, never-prioritised note, top promoting rules, backlog by kind, top-3 channel backlogs, hourly pacing + gate status.
7. **Log pane**: `/api/logs/?lines=N` with 500/1000/2000/5000 sizes, pause/follow, text filter, Problems-only with the exact regex (`ERROR|CRITICAL|Traceback|Exception|Bad Request|Not Found|Method Not Allowed|Internal Server Error|OperationalError|Timeout` — WARNING deliberately excluded) and count, collapse-identical-lines `xN` keeping first-seen order, Copy.
8. **Task notifications with progress + stop**: `/api/notification/?filter=download` polling (or equivalent server-side status card), progress bar, stop-task button.
9. **Queue channel filter** (aggs-driven select) and **vid-type filter** — the backend already parses `channel` and `vid_type` on the v2 queue; only the selects are missing.
10. **Sort help captions**: per-order "Live order" vs "View only" line explaining whether the sort changes download order (data in `QueueSorts.ts QUEUE_SORT_HELP`).
11. **Per-row YouTube external link + channel link** on queue rows; published date on rows.
12. **Caption-track filter on Find** matching legacy granularity: `auto / manual / asr / none` (v2 `has: transcript/none` is coarser), with the "videos a phrase search cannot reach" note.
13. **Search example queries/cheatsheet**: restore a curated examples block on the Find empty state (adapted to v2's all-words/exact-phrase grammar), since the keyword grammar differs from legacy.

## 3. DELIBERATELY DROP

- **Grid/list view styles + grid density on queue/home** — v2 tables are the shell's idiom; density controls are a React-store feature with no server equivalent.
- **Debounced live-as-you-type search** — incompatible with the no-scripts posture; explicit Find submit is the accepted trade.
- **Inline embeddable player on home/search** — watching is the video page's job in v2.
- **20 s polling of the auto-download switch** — the form POST + Django messages covers the flip; polling was for a long-lived SPA session.
- **Scroll anchoring / ScrollToTopOnNavigate / LoadingIndicator** — full-page navigation makes them meaningless.
- **Footer version/update/community links** — the shell intentionally carries no upstream-update plumbing; keep out until there is a server-side source for it.
- **Continue-watching resume position** — the index stores a watched flag, not a playhead; v2's Unfinished page already says so explicitly rather than implying resume.
- **Legacy keyword prefix grammar (`video:`/`channel:`/`playlist:`/`full:` with `active:`/`subscribed:`)** — v2 deliberately splits by surface (Find = metadata, Words = captions); porting the grammar would reintroduce one mega-query.
- **Saved/recent searches** — never existed in the legacy SPA either.
- **Numbered pagination pages / jump-to-last** — prev/next + row range is the shell's pager idiom on every page; consistency wins.
