# Feature audit: Channels & Playlists — legacy SPA vs v2 shell

Forensic audit of `frontend/src` channel/playlist features against `backend/ui`. Repo-wide
scope: the SPA files listed in the task; v2 files are `ui/templates/ui/channels/page.html`,
`ui/templates/ui/channel/page.html`, `ui/templates/ui/playlists/{index,page}.html`,
`ui/urls_channels.py`, `ui/urls_playlists.py`, `ui/views_channels.py`, `ui/views_playlists.py`,
`ui/views.py` (ChannelView), `ui/src/channels.py`, `ui/src/playlists.py`, `ui/src/catalog.py`
(`channel`, `channel_facts`), and tests `test_channel.py`, `test_channels.py`, `test_playlists.py`.

Line refs: SPA lines are file:line in `frontend/src/...`; v2 lines are `backend/ui/...`.

## 1. Feature table

### Channel index (`/channels`, SPA `pages/Channels.tsx`, `components/ChannelList.tsx`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Channel list | Table of indexed channels | `ui/templates/ui/channels/page.html:52-75` (`table.rows`) | covered | high |
| Subscribe / unsubscribe per channel | POST `/api/channel/<id>/` `{channel_subscribed}` (`api/actions/updateChannelSubscription.ts:6-14`; toggled from `ChannelList.tsx:69-92` and `ChannelOverview.tsx:45-70`) | none — v2 only *displays* a static "subscribed" badge (`channels/page.html:66`) | **missing** | **high** |
| Bulk subscribe from IDs/URLs | Admin textarea, one channel/URL/video per line → POST `/api/channel/` `{data:[...]}` (`Channels.tsx:104-132`, `updateBulkChannelSubscriptions.ts`) | none | **missing** | high |
| Filter: subscribed-only / unsubscribed-only / all | Select stored in user config `show_subed_only`, sent as `?filter=` (`Channels.tsx:149-174`, `loadChannelList.ts:14-16`) | none — v2 index has no filter at all (`channels.py:90-111` parses only page+sort) | **missing** | high |
| View style: grid / list toggle | Per-user `view_style_channel` (grid cards with banner vs compact list) (`Channels.tsx:176-201`) | none — v2 is a single table; grid/list of *channels* is a presentation choice, low value in the shell | missing (arguably deliberate drop) | low |
| Sorting | SPA: none explicit (API default order) | v2 adds name / subs / most-videos sorts (`channels.py:51-56`, `channels/page.html:41-45`) | covered (v2 exceeds SPA) | high |
| Video count per channel | SPA: not shown on the index | v2: "Videos here" column via aggregation (`channels/page.html:57,70`) | covered (v2 exceeds) | med |
| Pagination | SPA: numbered pager `components/Pagination.tsx`, page state in URL | v2: prev/next + "page N of M", sort carried in QS (`channels/page.html:77-92`) | covered | high |
| Banner in list rows | `ChannelList.tsx:35-42` per-row banner image | none — v2 rows are text only | missing | low |
| Empty-state / broken-index states | SPA: "No channels found..." only | v2: distinct empty sentence vs 503 refusal page (`channels/page.html:17-38`, `views_channels.py:33-41`) | covered (v2 exceeds) | med |

### Channel base / header (`pages/ChannelBase.tsx`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Channel banner (full-width) | `ChannelBase.tsx:56-60` → `ChannelBanner.tsx` with fallback default image | none — no banner on `ui/channel/page.html` | missing | low |
| Tab nav: Videos / Streams / Shorts / Playlists / About (+ admin Downloads/Ignored) | Conditional links from `/api/channel/<id>/nav/` has_* flags (`ChannelBase.tsx:63-95`) | none — v2 channel page has only All / Needs-transcript tabs (`channel/page.html:23-26`); no streams/shorts/playlists/about sub-pages exist in v2 at all | **missing** | **high** |
| Coverage badge (sponsorblock coverage) | `ChannelBase.tsx:61` `components/CoverageBadge` | none | missing | low |
| Channel notifications (reindex/refresh status polling) | `ChannelBase.tsx:97-102` `Notifications pageName="channel"` | none | missing | low |
| Per-channel video type filtering | SPA routes ChannelStream/ChannelShorts pass `videoType` to `/api/...?type=videos|streams|shorts` (`ChannelVideo.tsx:87`) | none — v2 `catalog.channel()` has no vid_type param (`catalog.py:153-173`) | **missing** | med |
| Deep-link playback in list (`?videoId=`) | `ChannelVideo.tsx:46,177` opens `EmbeddableVideoPlayer` inline over the list | none — v2 links to per-video page only | missing (v2 video page covers playback; inline-in-list context lost) | low |

### Channel videos tab (`pages/ChannelVideo.tsx`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Channel video list, paginated | `loadVideoListByFilter({channel})` | `catalog.channel()` + `channel/page.html:28-76`, pager at 78-82 | covered | high |
| Mark ALL channel videos watched / unwatched | POST bulk watch state for `channel.channel_id` (`ChannelVideo.tsx:134-163`) | none — no write action on the v2 channel page | **missing** | **high** |
| Channel aggs stats line: total videos, total playback duration, total disk size | `/api/channel/<id>/aggs/` (`ChannelVideo.tsx:126-133`, `loadChannelAggs.ts`) | partial — v2 shows in-archive/with-transcript/without counts (`catalog.channel_facts`, `channel/page.html:16-20`); no total duration or size | partial (duration/size absent) | med |
| Sort by (published/downloaded/views/likes, asc/desc) | Filterbar uses user config `sort_by`/`sort_order` (`ChannelVideo.tsx:85-86`) | none — v2 hard-codes `date_downloaded desc` (`catalog.py:173`) | **missing** | med |
| Hide watched toggle (channel-scoped `hide_watched_channel`) | Filterbar + `WatchTypes` param (`ChannelVideo.tsx:79-84`) | none — v2's only filter is needs-transcript | missing | med |
| Resolution/height filter (`filterHeight`) | Filterbar temp conf → `?height=` (`ChannelVideo.tsx:88`) | none | missing | low |
| Video type filter (regular/shorts/streams) | Filterbar `vid_type_filter` | none | missing | med |
| Grid/list/table view + items-per-row (`grid_items`) | user-config driven (`ChannelVideo.tsx:68-71`) | none (single table) | missing | low |
| Empty-state hint → downloads page | `ChannelVideo.tsx:182-187` | v2 has an equivalent sentence for the no-videos case (`channel/page.html:83-90`) | covered | low |
| "Ask for a transcript" per video (PHY6 addition) | v2-only; SPA counterpart is video-page transcription | `channel/page.html:57-69`, tested in `test_channel.py` | covered (v2 exceeds SPA) | high |

### Channel about tab (`pages/ChannelAbout.tsx`, `components/ChannelOverview.tsx`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Channel about page | Dedicated SPA route | none — no about page/sub-route in v2 | **missing (page)** | **high** |
| Description (linkified, show more/less expand) | `ChannelAbout.tsx:214-229` + `Linkify` | none — `channels.py` doesn't even fetch `channel_description`; playlist description *is* shown on playlist page (`playlists/page.html` meta) | **missing** | **high** |
| Subscriber count | `ChannelOverview.tsx:43` formatted number | v2 index + channel page both show subs (`channels/page.html:69`; channel page itself does not) | partial (index yes; channel page no) | med |
| Channel tags | `ChannelAbout.tsx:231-243` | none | missing | low |
| Last refreshed timestamp | `ChannelAbout.tsx:128` | index column `channels/page.html:71`; channel page: no | partial | med |
| YouTube active/deactivated state + outbound link | `ChannelAbout.tsx:129-141` | index badge "gone" (`channels/page.html:67`) | partial (badge yes, outbound YT link no) | low |
| Channel icon (avatar) | `ChannelOverview.tsx:31-35`, `ChannelIcon.tsx` | none — no images anywhere on v2 channel screens | missing | low |
| External link to YouTube channel | `ChannelExternalLink.tsx` (icon next to name, everywhere) | none — v2 has no outbound channel link (channel page has a "classic UI" link instead, `channel/page.html:107`) | missing | low |
| Delete channel (confirm flow) | `deleteChannel()` DELETE `/api/channel/<id>/` (`ChannelAbout.tsx:147-177`) | none | **missing** | **high** (admin) |
| Reindex channel / reindex channel videos | `queueReindex([id],'channel')` (`ChannelAbout.tsx:180-207`) | none | **missing** | high |
| Channel overwrites: download format, autodelete days, index playlists, sponsorblock integrate (+ reset to inherit) | inline editable settings, POST `/api/channel/<id>/` `{channel_overwrites:{k:v}}` (`ChannelAbout.tsx:245-388`, `updateChannelOverwrite.ts`) | none | **missing** | **high** |
| Page-size overrides: videos/shorts/live (`subscriptions_*_channel_size`, 0 disables) | `ChannelAbout.tsx:337-386` | none | **missing** | med |
| Subscribe/unsubscribe (about/videos/playlist contexts) | `ChannelOverview.tsx:45-70` | see index row — same absence | **missing** | high |

### Playlists index (`pages/Playlists.tsx`, `components/PlaylistList.tsx`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Playlist list with thumbnail, channel link, name, last refreshed | `PlaylistList.tsx:29-84` | v2 table with title/channel/videos/downloaded/refreshed (`playlists/index.html:23-52`) — no thumbnails; name-sort covered (`playlists.py:102-105`) | covered (minus thumbnails) | high |
| Subscribe/unsubscribe playlist (per row) | POST `/api/playlist/<id>/` `{playlist_subscribed}` (`PlaylistList.tsx:53-80`) | none — v2 deliberately read-only (`views_playlists.py:1-12`, rail note `index.html:68-70`) | **missing** | **high** |
| Bulk subscribe playlists from IDs/URLs | textarea → POST `/api/playlist/` `{data:[...]}` (`Playlists.tsx:88-113`) | none | **missing** | high |
| Filter subscribed-only / all (`show_subed_only_playlists`) | `Playlists.tsx:156-178`, `loadPlaylistList.ts` `?subscribed=` | none — v2 index has no filter (`playlists.py:89-139` unfiltered by design, docstring line 94-96) | **missing** | high |
| Type filter `?type=regular|custom` | supported by loader (`loadPlaylistList.ts:12,28`) though UI never passes it | none | missing | low |
| Create custom playlist | name textarea → POST `/api/playlist/custom/` (`Playlists.tsx:115-137`, `createCustomPlaylist.ts`) | none | **missing** | high |
| View style grid/list (`view_style_playlist`) | `Playlists.tsx:184-201` | none (table only) | missing | low |
| Pagination | pager with page state | covered (`playlists/index.html:54-58`, `test_playlists.py:185-211`) | covered | high |

### Playlist page (`pages/Playlist.tsx`)

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Playlist videos in stored order, paginated | `loadVideoListByFilter({playlist})` — actually a video query | stored-entries slice, order never re-sorted (`playlists.py:142-196`, `playlists/page.html:21-73`) | covered | high |
| Entry metadata: position #, title, uploader, downloaded flag | `PlaylistEntryType` (`loadPlaylistById.ts:4-11`) | position/title/uploader/downloaded (`playlists/page.html:33-70`) | covered | high |
| Video thumbnail/grid cards per entry | grid view of VideoList | none — text table rows | missing | low |
| Link downloaded entries to video page | SPA video links | covered (`playlists/page.html:42-43`, `test_playlists.py:234-245`) | covered | high |
| Playlist description (linkified, expandable) | `Playlist.tsx:333-348` | covered — `listing.description` fetched (`playlists.py:187`) but template never prints it; **template gap** | partial (data present, not rendered) | med |
| Last refreshed | `Playlist.tsx:154` | covered (`playlists/page.html:17`) | covered | med |
| Subscribe/unsubscribe playlist | `Playlist.tsx:155-188` | none (read-only) | **missing** | high |
| YouTube active/deactivated + outbound link | `Playlist.tsx:189-201` | none | missing | low |
| Delete playlist — metadata only / delete all (with videos) | two-button confirm → DELETE `/api/playlist/<id>/?delete_videos=` (`Playlist.tsx:205-236`) | none | **missing** | **high** |
| Reindex playlist / reindex playlist videos | `queueReindex(id,'playlist')` (`Playlist.tsx:277-301`) | none | **missing** | high |
| Switch playlist sort order top/bottom | POST `{playlist_sort_order}` (`Playlist.tsx:302-328`, `updatePlaylistSortOrder.ts`) | none | **missing** | med |
| Total archived count "x/y in playlist" | computed from entries (`Playlist.tsx:74-75,241-245`) | index page has count+downloaded columns; playlist *page* header shows total videos only (`playlists/page.html:16`) | partial (x/y on page absent) | med |
| Mark all playlist videos watched/unwatched | `updateWatchedState({id: playlistId})` (`Playlist.tsx:246-273`) | none | **missing** | high |
| Filterbar on playlist videos: hide watched (`hide_watched_playlist`), vid type, height | `Playlist.tsx:351-358` | none — playlist page is unfiltered | **missing** | med |
| Embeddable player deep-link (`?videoId=`) | `Playlist.tsx:360` | none (video page instead) | missing | low |
| Custom playlist: reorder menu (top/up/down/bottom/remove) | `MoveVideoMenu.tsx` → POST `/api/playlist/custom/<id>/` `{action,video_id}` | none | **missing** | high |
| Custom playlist awareness | SPA branches on `playlist_type === 'custom'` (hide channel, hide reindex, show reorder) | none — v2 doesn't read `playlist_type`; custom playlists appear as regular rows with "channel unknown" | missing | med |

### Adding a video to a playlist

| Element / behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Add/remove current video to custom playlist from video page | `Video.tsx:447-449` → `updateCustomPlaylist('create'/'remove', ...)` | none — no v2 write path for playlists at all | **missing** | **high** |
| Playlist navigation in player (prev/next, autoplay through playlist) | `Video.tsx:110-156` playlistAutoplay + nav | none | missing | med |

## 2. MUST PORT

One-line specs:

1. **Channel subscribe toggle** — one checkbox/POST on the channel index row (and channel page) writing `channel_subscribed`; the badge today is a lie-by-inaction if you can't act on it.
2. **Subscribed-only / unsubscribed filter on the channels index** — `?filter=subscribed|unsubscribed` query param, carried through the pager.
3. **Subscribed-only filter on the playlists index** — same shape, `?subscribed=`, plus the existing name sort.
4. **Playlist subscribe/unsubscribe** — POST toggle on playlist rows and the playlist page.
5. **Bulk subscribe form (channels and playlists)** — admin textarea accepting one ID/URL per line, mapped to the existing API bulk POST; errors named line-by-line.
6. **Channel about data** — description (expandable), tags, subscriber count, last refreshed, YouTube-active state on a channel detail surface (extend `catalog.channel_facts` to read `ta_channel`).
7. **Channel delete with confirm** — DELETE channel + all its videos, guarded by a named confirm step.
8. **Channel reindex / reindex-videos** — queue reindex for a channel, with the "scheduled" acknowledgement.
9. **Channel overwrites editor** — download format, autodelete days, index-playlists, sponsorblock, and the three page-size overrides; values POST as partial overwrites, empty = inherit.
10. **Mark all channel videos watched/unwatched** — one action per channel.
11. **Mark all playlist videos watched/unwatched** — one action per playlist.
12. **Playlist delete (metadata-only vs delete-all-with-videos)** — two explicitly distinct destructive options.
13. **Playlist reindex / reindex-videos**.
14. **Custom playlist create** — from the playlists index; custom type visible as such (no phantom "channel unknown").
15. **Custom playlist reorder** — move top/up/down/bottom/remove on the playlist page entries.
16. **Add/remove a video to a custom playlist from the video page** — without this, custom playlists are unusable.
17. **Streams/Shorts tabs (or a vid_type filter) on the channel page** — `ta_video` has `vid_type`; without a filter they are buried in "All".
18. **Channel video sort options** — at minimum published/date and downloaded-date asc/desc; v2 hard-codes one order.
19. **Hide-watched filter on channel and playlist video lists.**
20. **Channel total playback duration + total disk size** — extend channel facts with the two sums the SPA's aggs endpoint returns.
21. **Render playlist description on the playlist page** — trivial: the field is already fetched in `playlists.py:187`, just not printed.
22. **Archive-state on playlist page: "archived x of y"** in the header.

## 3. DELIBERATELY DROP

- **Grid/list/table view styles and items-per-row for channels, playlists, and videos** — a per-user CSS preference; the v2 shell's single dense table is the deliberate presentation, and JS-free pages can't persist per-user view state without a settings round-trip.
- **Channel banner / channel icon images on index and list rows** — decoration; the archive's value here is the table. (Keep drop even though it looks like an oversight: no image asset path exists anywhere in `ui/static` for channel art.)
- **CoverageBadge (sponsorblock coverage %)** — sponsorblock integration is out of the shell's scope; would require an API round trip per channel for one badge.
- **Inline `?videoId=` embed player over channel/playlist lists** — v2 routes playback to the per-video page; duplicating the player inline would mean a second player surface to keep in sync (script-free shell).
- **Playlist-autoplay / next-in-playlist controls in the player** — belongs to the video page package, not channels/playlists; also a localStorage+JS behaviour foreign to the shell.
- **SPA empty-list nudge copy ("Try going to the downloads page") duplicated for playlists** — v2 already has its own sentences; the exact wording need not port.

## Notes on v2's own blind spots found during the audit

- `ui/src/playlists.py:187` returns `description` but `playlists/page.html` never renders it — data ready, UI missing.
- `ui/src/channels.py` never fetches `channel_description`, `channel_tags`, or `channel_banner_url`/`channel_thumb_url` — any about-page port needs `CHANNEL_FIELDS` extended (`channels.py:61-68`).
- The v2 playlists index deliberately shows *all* playlists, including unsubscribed and custom ones; if subscribe-state filtering is ported, the docstring's "inventory, not a subscriber's shelf" stance (`playlists.py:94-96`) and the rail note (`index.html:68-70`) must be revised together.
- `test_channel.py:126-137` holds the absence of any channel-level batch action as a pinned decision; porting "mark all watched" will need that test updated, not just new code.
