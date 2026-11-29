# Video / Playback feature audit — legacy SPA vs. v2 shell

SPA side: `frontend/src/pages/Video.tsx` (657 lines) and everything it renders:
`VideoPlayer.tsx`, `GoogleCast.tsx`, `TranscriptPanel.tsx`, `TranscribeButton.tsx`,
`Linkify.tsx`, `CommentBox.tsx`, `WatchedCheckBox.tsx`, `ChannelOverview.tsx`,
`ToggleConfig.tsx`, `ScrollToTop.tsx`, `VideoThumbail.tsx`, `useVideoPageData.ts`, and the
api wrappers under `frontend/src/api/`. `MoveVideoMenu`, `CoverageBadge` and any
comment-tab component **do not exist** in the SPA (name search returns nothing) — they were
named in the task but are not in this codebase.

v2 side: `backend/ui/templates/ui/video/page.html`, `backend/ui/views.py`
(`VideoView` L250, `VideoTranscribeView` L404), `backend/ui/urls.py`,
`backend/ui/urls_gate.py` + `views_gate.py`, `backend/ui/urls_transcript_file.py`,
`backend/ui/static/ui/enhance.js`, and tests
`backend/ui/tests/test_src/test_video.py / test_video_facts.py / test_video_layout.py /
test_video_transcript_window.py`.

## 1. Element-by-element table

### Player

| Element/behaviour | What it does for the user | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| `<video controls>` MP4 playback | Watch the archived file | `video/page.html:26-33`, plain `<video>` on `/media/stream/...` | covered | high |
| Resume at last position (`#t=` from `player.position`) | Opens where you left off | `page.html:30` (`{% if at %}#t={{ at }}`) — but only from a `?t=` URL, **not** from the stored `player.position` | **partial** | high |
| `?t=` URL parameter → seek | Deep link opens at a cited second | `views.py:325` + `page.html:30` | covered | high |
| Progress reporting every ~10s + on pause/ended (`/api/video/<id>/progress/`) | Archive remembers position, auto-marks watched | `enhance.js:26-65` + `data-progress-url` on `page.html:28` (`api-video-progress`) | covered | high |
| Subtitle `<track>`s in player (`VideoPlayer.tsx:40-57,430`) | Watch with burned-in caption overlay | none — v2 video tag has no `<track>` children | **missing** | med |
| Playback speed hotkeys `<` `>` `=`, persisted to localStorage | 0.25x–3x with on-screen speed feedback | none (native browser controls only) | **missing** | low |
| Volume/mute hotkey `m`, persisted volume | Keyboard mute | none | **missing** | low |
| Hotkeys: `p` pause/play, `f` fullscreen, `←`/`→` ±5s, `?` help dialog | Keyboard control | none — but `f`/arrows/mute exist natively in browser controls; only `p` and the help dialog are a real loss | **partial** | low |
| Theater mode `t` / Esc | Bigger player | none | missing | low |
| Subtitles toggle hotkey `c` | Cycle caption tracks | none | missing | low |
| SponsorBlock integration (skip segments, "skipped segment" notice, no-segments/unlocked hints) | Auto-skips sponsor/self-promo segments from SponsorBlock DB | none — no sponsorblock data is rendered anywhere in `backend/ui` | **missing** | low (config-gated `enable_cast`-style feature; only active when SponsorBlock is on) |
| Autoplay on video end → next in playlist (`Video.tsx:225-238`) | Playlist binge playback | none | **missing** | med |
| Google Cast button + casting (`GoogleCast.tsx`) | Cast the file (with subtitle tracks, thumbnail, resume shifted 3s back) to a Chromecast; progress is reported back to the archive while casting | none — no cast anywhere in `backend/ui` | **missing** | med (config-gated by `application.enable_cast`; real gap — see MUST PORT) |

### Metadata / facts

| Element/behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Video title | `Video.tsx:254` | `page.html:13` | covered | high |
| Channel box: thumb, name link, subscribers, subscribe/unsubscribe button (`ChannelOverview.tsx`) | Channel identity + one-click subscribe toggle | channel link + name, `page.html:9-11,50-55`; subscriber count not shown; subscribe toggle none (channels page only shows a "subscribed" badge, `ui/channels/page.html:66`) | **partial** | med |
| Published date, Last refreshed date | `Video.tsx:282-283` | Published `page.html:62-63`; last refreshed none | **partial** | low |
| Watched checkbox (mark watched/unwatched) | Manual watched toggle | none anywhere in v2 — only progress API auto-marks (see `ui/continue/page.html:128-131` comment) | **missing** | high |
| YouTube "Active / Deactivated" status + external link | Tells whether the source video still exists on YouTube | none | **missing** | low |
| Views / likes / dislikes counts | `Video.tsx:316-327` | Views, likes `page.html:80-86`; dislikes and star rating none | **partial** | low |
| Star rating (average_rating rendered as stars) | `Video.tsx:328-342` | none | missing | low |
| File size (human-readable, SI unit option) | `Video.tsx:477` | `page.html:69-79` — better: measured from disk, byte title, "not on disk"/"unknown" distinction (`views.py:270-312`) | covered | med |
| Per-stream codec/bitrate/resolution listing | `Video.tsx:479-492` | none | missing | low |
| Download file button | `Video.tsx:368-372` (direct download link) | fallback link inside `<video>` (`page.html:32`) + "Raw transcript"; no labelled download button | **partial** | med |
| Video tags as links → search | `Video.tsx:503-520` | doc.tags exists in context but is never rendered in `page.html` | **missing** | med |
| Description with Linkify (URLs clickable, `MM:SS`/`HH:MM:SS` timestamps jump the player), Show more/less | `Video.tsx:522-537` + `Linkify.tsx` | `page.html:224-229` `<details>` with `linebreaksbr` only — no URL linkify, no timestamp jump | **partial** | high (timestamp-jump from description/comments is a real gap) |
| Similar videos grid | `Video.tsx:617-627` via `loadSimilarVideosById` | none | **missing** | med |

### Actions (admin)

| Element/behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Reindex this video (`queueReindex` → `/api/refresh/`) | Re-fetch metadata from YouTube | none in ui | **missing** | low |
| Add-to-playlist popup: toggle video in/out of each custom playlist, create-playlist link (`Video.tsx:416-474`, `updateCustomPlaylist` → `/api/playlist/custom/<id>/`) | Curate custom playlists from the watch page | none on the watch page (playlists app exists at `ui:playlists` but no video add/remove from here) | **missing** | high |
| Delete video (confirm) + "Delete and Ignore" variant (`Video.tsx:374-414`) | Remove from archive; optionally also force-ignore the queue row | `ui:gate_delete_preview/gate_delete` (`urls_gate.py:27-32`) — full preview/token/audit/quarantine flow, admin-only. Routes exist, **but no template links to them** (search of `ui/templates` for `gate_delete` returns nothing). "Delete and Ignore" as one action: none | **partial** | high |
| Watched checkbox (also an admin-ish toggle) | — | as above, missing | missing | high |

### Transcript (the task's specific questions)

| Element/behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| Search **within** the transcript (client-side filter) | `TranscriptPanel.tsx:116-119` | server-side `?q=` on the video page with `<mark>` highlighting (`views.py:324,335,354`; `page.html:138-145`) | covered (better — shareable URL) | high |
| Jump to timestamp from a transcript line | `TranscriptPanel.tsx:175` link to `VideoAtTimestamp` | every cue stamp is `?t=<sec>` link + `#t=` media fragment, `page.html:186`, `views.py:325` | covered | high |
| Copy a citation for a line ("title @ stamp — url" to clipboard) | `TranscriptPanel.tsx:95-99,177-184` | none (the timestamp link *is* the citation, but no copy affordance) | **partial** | low |
| Download subtitle files: .vtt / .srt / .txt exports | `TranscriptPanel.tsx:103-104,144-152` (`/api/transcript/?export=`) | `ui:transcript_vtt/srt/txt` routes (`urls_transcript_file.py:19-38`) + raw track link `page.html:117-122` | covered | high |
| "Copy all" transcript text | `TranscriptPanel.tsx:153-161` | none | missing | low |
| Source label (transcribed here / YouTube auto / manual) | `TranscriptPanel.tsx:32-37` | facts strip says only "transcribed"; source not labelled | **partial** | low |
| On-demand lazy load, truncation notice for huge transcripts | `TranscriptPanel.tsx:58-83,166-170` | v2 renders a windowed cue page (`views.py:337-371`) — different mechanism, same goal | covered | med |
| Transcribe button for videos without captions (`TranscribeButton.tsx`) | POST `/api/transcribe/`, polls status every 15s until done/no-speech/claimed | `ui:video_transcribe` POST (`views.py:404-459`) + status rendering queued/claimed/no-speech (`page.html:203-217`, rail `page.html:249-264`); status is page-load, not live-polling | covered | high |
| Comments: list, replies expand/collapse, uploader highlight, likes/favourite, Linkify timestamps that jump the player (`CommentBox.tsx`) | `Video.tsx:629-648` | none — no comments rendered anywhere in v2 | **missing** | high |

### Misc

| Element/behaviour | What it does | v2 equivalent | Verdict | Value |
|---|---|---|---|---|
| ScrollToTop on navigation | UX nicety | n/a | covered (full page load) | low |
| Playlist navigation strip: current index, prev/next thumbnails+links, per-playlist autoplay toggle (persisted to localStorage) | `Video.tsx:539-615` | none | **missing** | high |
| Partial-failure banner + retry for decorations (similar/playlists/nav/comments) | `useVideoPageData.ts` | n/a (server render) | covered (n/a) | low |
| Loading/error states, retry button | `Video.tsx:160-196` | `_refused` error pages (`views.py:316-320`) | covered | low |
| Page title | `Video.tsx:213` | `page.html:4` | covered | low |

## 2. MUST PORT (high-value gaps)

1. **Comments on the watch page.** The SPA lists comments with replies, like counts,
   uploader highlight, and timestamp links. v2 has nothing, and comments are data the
   archive already stores (the SPA reads `/api/<videoId>/comment/`). Spec: render
   top-level comments + collapsible replies in `video/page.html` (a rail card or section),
   with each `MM:SS` timestamp in comment text linked as `?t=`. Server-side only, one
   catalog read. ~`catalog`, `video/page.html`, one partial template.
2. **Playlist navigation (prev/next) + autoplay.** When a video belongs to a playlist,
   show "Playlist [n]: name" with previous/next links. Autoplay-to-next can be the
   `<video>` `ended` event in `enhance.js` reading a server-rendered
   `data-next-url` attribute — no framework needed. Touches `VideoView`,
   `video/page.html`, `enhance.js`.
3. **Watched toggle.** A one-click way to mark a video watched/unwatched. Spec: a small
   POST form (the `data-confirm` pattern, or a plain form) on the watch page calling a new
   gated/un-gated route that sets `player.watched` (same endpoint shape as
   `/api/watched/`). Touches `ui/urls*.py`, `views.py` or a new module, `page.html` facts
   block.
4. **Add-to-playlist / remove-from-playlist from the watch page.** The playlists app
   exists; spec: a rail-card listing the user's custom playlists as POST toggle forms
   (checkbox semantics, in/out), reusing the custom-playlist endpoints the playlists
   module already has. Touches `ui/urls_playlists`, `video/page.html` rail.
5. **Timestamp links inside description (and comments).** Parse `MM:SS`/`HH:MM:SS`
   occurrences server-side (a template filter or in `VideoView`) into
   `?t=<seconds>` links. URLs can stay escaped text or get the same treatment. Touches a
   small `ui` templatetag, `page.html:224-229`.
6. **Delete/ignore actions surfaced on the watch page.** The gate routes exist
   (`views_gate.py`) but nothing links to them. Spec: a small admin-only "Elsewhere"
   entry on the rail: "Remove this video" → `ui:gate_delete_preview`. Touches
   `video/page.html` rail only.
7. **Google Cast.** Confirmed real gap: the SPA ships a full cast sender
   (`GoogleCast.tsx` — loads the cast framework, loads media with subtitle tracks,
   thumbnail, resume position, reports progress back to `/api/video/<id>/progress/` while
   casting). v2 has none. Spec (if kept): a cast button that loads the same
   `cast_sender.js` and constructs the same `MediaInfo` from data attributes the template
   already carries (`media_url`, thumb, title, subtitle URLs, stored position). This is
   the one SPA feature that genuinely needs a third-party sender script + custom element;
   decide explicitly whether the shell tolerates the external script. Touches
   `page.html`, an optional small cast.js module, settings gate on
   `application.enable_cast`.
8. **Resume from stored position.** v2 only seeks from `?t=`; the progress endpoint
   already records position. Spec: `VideoView` reads the stored position and appends
   `#t=` when it is > 0 (one line in `views.py:314-401` + template). High value, tiny.

## 3. DELIBERATELY DROP

- **Playback-speed / volume / theater / subtitle hotkeys and their dialogs.** Native
  browser controls already give speed, volume, fullscreen and seek; the shell refuses a
  client-side framework, and hotkey plumbing is framework territory. The `p` key and the
  help dialog are the only unique bits — not worth a script.
- **SponsorBlock skip integration.** Requires per-timeupdate JS segment logic and a
  SponsorBlock index; heavily framework-shaped, low value for this archive.
- **Star rating / dislike count / per-stream codec listing.** Cosmetic metadata the
  index often lacks; facts strip prints `unknown` honestly instead.
- **Similar videos grid.** Requires the similarity API and a video-list component; the
  rail's "More from this channel" covers the discovery need server-side.
- **Reindex button.** Operations belong on the ops screens, not on every watch page; the
  queue/status apps exist.
- **Live-polling transcribe status.** v2 shows the four honest states at load and the
  polling machinery (`enhance.js` polling) is available if ever needed; a static
  "queued/claimed" line with the existing `data-poll-*` mechanism suffices without
  per-button polling.
- **Client-side partial-failure banners / retry / loading spinners.** Whole-page server
  render makes them meaningless; errors are `_refused` pages.
- **YouTube "Active/Deactivated" link and "Last refreshed".** Low-traffic metadata;
  cheap to add to the facts list if missed, not a gap worth porting by default.
- **Theatre-mode and `console.log` playlist debug line** (`Video.tsx:207`) — SPA
  artifacts, not features.

## Notes / caveats

- `MoveVideoMenu`, `CoverageBadge`, `ScrollToTop` (only as a scroll-restore hook),
  `CommentTabs` do not exist as named; there are no comment *tabs* — comments are a flat
  list with nested replies.
- "Move a video between playlists": the SPA does **not** have a move/reorder UI on the
  video page — only add/remove via the Add To Playlist popup (plus reorder endpoints
  elsewhere in the playlist page). v2's gap is therefore add/remove, as listed.
- Edit metadata (title/description/tags): the SPA has **no** metadata editing on the
  video page, so there is no gap to port — both sides lack it.
- The v2 delete gate quarantines the file and is admin-only with a token; the SPA's
  delete hits `DELETE /api/video/<id>/` directly. The gate is strictly better; only the
  discoverability link is missing.
