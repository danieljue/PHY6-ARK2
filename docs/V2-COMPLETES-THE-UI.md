# Making /v2/ the only UI

**Thesis.** The React SPA can be retired — not because it is bad, but because almost nothing in it
needs a browser-side runtime. The requirement is parity: every screen, every action, on the same
devices, at least as fast. This document says what is missing, what it costs either way, and the
order to close the gap.

Everything below comes from reading this tree (`frontend/src`, `backend/ui`, `backend/config`),
not from memory of how this project "usually" behaves.

---

## 1. Measured starting point

| | legacy SPA | `/v2/` shell |
|---|---|---|
| shipped JS | `index.js` **527 KB raw / 154 KB gz** | **0 JS files** (`find backend/ui/static -name '*.js'`), no `<script>` in any template |
| shipped CSS | `index.css` **24 KB / 5 KB gz** | `ui/ui.css` **14.5 KB** + a 563 B theme file that is served **from the SPA's `dist`** (`/css/dark.css`) |
| deploy payload | `dist/` **4.0 MB raw**, including a **2.5 MB source map** that is published | templates, tens of KB |
| page weight | 159 KB gz of JS+CSS before first paint | **2.0–4.9 KB gz per page**, six pages total 21,075 B |
| runtime deps | node, npm, Vite, 205 `.ts/.tsx` files | 325 Python files |
| data fetching | hand-rolled fetch wrappers, **no react-query/tanstack** | server-side per request |
| live updates | **no WebSocket, no EventSource** — `setInterval` polling (log pane 3 s, notifications, transcribe, auto-download toggle) | meta-refresh / polling, to be built per screen |
| client-side widgets | **no drag-drop, no charts library, no code editor** | n/a |

That third row is the argument in one line: the SPA's interactivity is forms and timers. There is no
canvas, no drag-and-drop, no real-time socket, nothing that semantically requires a client runtime.
The one thing it does win on is that a click never costs a round trip.

---

## 2. Functional inventory

Old SPA: 22 page modules. `/v2/`: 24 view classes across 15 templates (`asr, channel, continue,
curate, error, find, gate, integrity, library, posture, queue, status, video, words` + home).

| legacy screen | what it is for | `/v2/` today | verdict |
|---|---|---|---|
| `Home` | continue-watching cards | `/v2/continue/` | **covered** |
| `Video` | player, metadata, transcript, actions | `/v2/video/<id>/` + `…/transcribe/` | **covered** (v2 exceeds: cue-level citation) |
| `ChannelVideo` | a channel's videos | `/v2/channel/<id>/` | **covered** |
| `ChannelBase`, `ChannelAbout` | channel tabs, about panel | `/v2/channel/<id>/` | **partial** — about fields not shown |
| `ChannelPlaylist` | playlists belonging to a channel | — | **missing** |
| `Channels` | browse/search all subscribed channels | — | **missing** (detail exists, index does not) |
| `Search` | search videos | `/v2/find/` | **covered** |
| `Download` | download/queue list, per-item actions | `/v2/queue/` + `queue/auto/` | **covered** |
| `Playlists` | list of playlists | — | **missing** |
| `Playlist` | one playlist, view styles | — | **missing** |
| `SettingsDashboard` | stats: watch progress, download history, biggest channels | — | **missing** |
| `SettingsApplication` | app config (cookies, download settings) | — | **missing** |
| `SettingsScheduling` | apprise notifications, test send | — | **missing** |
| `SettingsUser` | display prefs: colours, view style, file size units | — | **missing** |
| `SettingsActions` | bulk maintenance: delete ignored/pending, process imports, re-sync metadata, backup | `/v2/curate/` + `/v2/act/gate/` cover *part* | **partial** — imports/re-sync/backup have no screen |
| `Login` | sign in | — | **missing — blocker** |
| `About` | what this build is | — | **missing** (trivial; the text already exists) |
| `ErrorPage`, `NotFound` | error surfaces | `error.html` | **partial** — no 404-specific page |
| `Base` | nav shell, logout, notifications | `base.html` | **partial** — no logout control, no notifications |

### The blocker, precisely

`config/settings.py` sets `LOGIN_URL = "/login/"`, and there is **no `/login/` route**. That path
falls through to the catch-all at the bottom of `config/urls.py`, which serves the SPA's
`index.html`, which renders `Login.tsx`, which POSTs to `/api/user/login/`. Remove the SPA and
`/login/` becomes a redirect loop: anonymous request → redirect to `/login/` → catch-all → nothing
that can authenticate. `/v2/` checks `request.user.is_authenticated` per view; it never learned how
to ask anyone to sign in.

So the order is not negotiable: **auth ships before the catch-all changes.**

There is a second, smaller tether of the same kind: `base.html` links `/css/dark.css`, which is
not a `/v2/` static file at all — it lives in `frontend/public/css/`, is copied into `dist/`, and
is served by the SPA's asset route. Deleting the SPA without moving those 563 bytes first leaves
every `/v2/` page unstyled.

---

## 3. Cross-cutting requirements for "meet or exceed"

1. **Authentication** — login, logout, "remember me", and the four configured modes
   (`single`, `local`, `ldap`, `forwardauth`). CSRF on every mutating form. Staff-gating for
   privileged screens (`is_staff` is already enforced in six places).
2. **Navigation and state** — filters live in the querystring (already the pattern), back/forward
   restores them, pagination is a URL not a scroll position.
3. **Bulk actions** — select-all-matching-filter must act on the *filter*, not on the visible page.
   The `curate` preview→token→apply design already does this and is the template for the rest.
4. **Live-ish updates** — the SPA polls; `/v2/` may poll too. A 3-second log pane is a meta refresh
   away. No screen may depend on a socket we do not have.
5. **Long operations** — downloads, imports, transcription must show progress without a page that
   never returns: status pages exist (`/v2/status/`), extend rather than invent.
6. **File delivery** — VTT/TXT transcript download exists; keep it a plain route, never a blob API.
7. **Display on other devices** — phone at 360 px, tablet portrait, e-ink/text browsers, print,
   keyboard-only, screen readers. Server HTML is the *advantage* here; it must not be thrown away
   by fixed-width tables.
8. **Errors** — 404 vs 500 vs "index down" are different sentences, not one error page.

### The player: what native controls cover, and the two exceptions

The video page is `<video controls preload="metadata">` with a native `<track>`, and resume is the
media fragment `#t=<second>` against the ranged `/media/stream/` URL. That means play/pause, seek,
volume, fullscreen, caption toggling, keyboard (space, arrows, `f`, `m`) and PiP are the browser's
job — no script is involved, and none is needed.

Two things are genuinely client-side today:

- **Watch-progress write-back.** The SPA POSTs `/api/video/<id>/progress/` on `timeupdate`. The
  server never observes playback, so retiring the SPA without a replacement silently freezes
  continue-watching. Budget: ~15 lines — throttled `timeupdate` → `fetch` every ~10 s, plus
  `navigator.sendBeacon` on `pagehide`. The endpoint already exists; this is not new backend work.
- **SponsorBlock segments.** Present in this fork. Either server-render the segments as `#t=` links
  (zero JS, and closer to this archive's thesis than an overlay), or keep a small marker script.

Nice-to-haves that are lost and not worth a script: playback-speed menu (native in Chrome/Edge,
missing in Safari), autoplay-next, mini-player, theatre mode, hotkeys beyond the native set.

#### How more JS would be added, if it ever is

`backend/ui/static/ui/enhance.js` is the working example, and its constraints are the contract
for anything that follows it: **no build step** (a plain ES module loaded as written — no npm, no
bundler, no lockfile, so there is no version to drift), **no client state and no rendering**
(every URL and token comes from the DOM the server rendered; the script only reports facts), and
**inert unless invited** (it returns immediately unless the page carries the data attributes).
Measured: 3,038 bytes raw, 1,524 gzipped, against 154 KB of SPA JavaScript.

The guard against it becoming a framework is `test_enhance.py`, not discipline: a second template
gaining a `<script>` fails the build, as does the file passing 6 KB raw / 2 KB gzipped, importing
anything, or touching `innerHTML` or web storage.

Verified against the live stack rather than in principle: the page renders one script and a CSRF
token, the static file answers 200 as `text/javascript`, a POST **without** the token is refused
with 403, and the same POST **with** the token the page rendered records the position.


---

## 4. Pros / cons matrix

| dimension | keep SPA | complete `/v2/` | note / mitigation |
|---|---|---|---|
| **first paint** | 159 KB gz JS+CSS, then a fetch per screen | 2–5 KB gz HTML, one document | v2 wins by ~30×; on a phone over LTE this is the difference between instant and "loading" |
| **interaction latency** | instant for cached data, client routing | **one round trip per click** | honest cost. Mitigate: keep pages tiny, `prefetch` on hover, HTTP caching, no giant lists |
| **deploy size** | `dist/` 4.0 MB (2.5 MB of it a source map) | templates, ~100 KB | and the map should not ship either way |
| **runtimes** | Python + node + npm + Vite | Python only | removes a whole supply chain from the release path |
| **release friction** | pre-commit runs eslint/prettier over 205 TS files; it has repeatedly blocked publishes (last cause: flat-config `ignores: ['dist']` rewrote build output) | hooks are black/flake8/isort only | measurable: the two publish failures this week were both node-side |
| **maintenance surface** | 205 TS files + Django | Django only, but ~20 more templates | net simplification, not a free lunch |
| **live update** | polling | polling | parity, no loss |
| **video player** | custom player + sponsorblock overlay, 154 KB of JS shipped to show it | native `<video controls>` + `#t=` fragment, no script | **one exception:** watch-progress needs ~15 lines; sponsorblock is either a `#t=` list or a small script |
| **rich widgets** | none used (no dnd/charts/editor) | n/a | nothing to lose — verified by grep |
| **mobile** | responsive React | must be designed: CSS grid/container queries, 360 px baseline | real work; test suite must include a narrow viewport |
| **text/e-ink/old browsers** | needs JS, breaks without it | **works with no JS at all** | v2 wins outright |
| **print** | poor | good | v2 wins |
| **accessibility** | ARIA bolted on | semantic HTML by default | v2 wins, if we keep forms labelled |
| **offline / PWA** | possible, not implemented | not implemented | no change |
| **client-side filtering** | instant type-ahead | needs a submit, or ~10 lines of JS | decide per screen; a `<form>` is enough for most |
| **security surface** | same API, plus a JS supply chain | same API, no JS supply chain | fewer moving parts |
| **test style** | component tests (2 files) | Django test client + byte budgets (1400+ tests, 21 KB total budget) | v2's test story is already the stronger one |
| **sunk cost** | already written | already 60% written | the remaining 40% is listed in §2 |

**What would actually be lost:** instant client-side list filtering, client-side routing without a
reload, view-style toggles (grid/list) that persist locally, and the handful of nicer transitions.
Nothing else — there is no socket, no canvas, no drag-and-drop.

---

## 5. Risks and mitigations

| risk | why it bites | mitigation |
|---|---|---|
| Login loop on cutover | `LOGIN_URL` points at a path only the SPA serves | P0 builds `/v2/login/` and repoints `LOGIN_URL` **before** the catch-all changes; test: anonymous → login → back to the page asked for |
| Silent feature loss | 8 screens are missing and nobody notices until they need one | §2 is the acceptance checklist; each row becomes a test that asserts the URL answers 200 with its key content |
| Destructive actions on a 47 TB archive | bulk delete/ignore is one form away | reuse the `curate` pattern: preview → count-bound HMAC token → apply; quarantine, never unlink |
| Mobile looks fine on a desktop | tables overflow at 360 px | a viewport-constrained render in the test run + a byte budget per page |
| Polling storms | many tabs × 3 s | stop polling when the tab is hidden; cap interval; prefer `meta refresh` only where it is safe |
| Two UIs drift during the transition | the old one keeps getting fixes | freeze feature work in `frontend/` at P0; the SPA is read-only until it is deleted |
| `/v2/` depends on the SPA's `dist` | the theme stylesheet is served from `frontend/public/css/` | move the theme into `backend/ui/static/ui/` in P0 and assert it with a 200 on the URL |
| Removing node hides a regression | eslint caught real mistakes | black/flake8 already cover Python; the JS that remains (if any) gets a no-build, lint-free rule: inline, no framework |

---

## 6. Plan

Phases are MECE by screen ownership — no two phases edit the same template or view.

### P0 — Foundations (unblocks everything)
- `/v2/login/`, `/v2/logout/` (GET-safe confirmation, POST to act), "remember me", mode-aware
  (single/local/ldap/forwardauth), CSRF; repoint `LOGIN_URL` and `LOGOUT_REDIRECT_URL`.
- Nav shell: every section present, current-section marked, logout control, notifications slot.
- Error surfaces: 404 page, 500 page, index-down page — three sentences, not one.
- Responsive baseline: 360 px, no horizontal scroll, tables become stacked rows.
- Move the theme stylesheet out of `frontend/public/css/` into `backend/ui/static/ui/`, so the
  shell stops borrowing from the build it is replacing.
- A "no-JS contract" test: every screen answers 200 and contains its primary control.

**Done when:** anonymous visit to any `/v2/` page → login → returns to that page; 360 px render of
every screen has no overflow; the contract test covers all screens.

### P1 — Read parity
Channels index, playlists index + detail, channel about panel, about page, settings dashboard (stats).
**Done when:** every row in §2 marked *missing* on the read side answers 200 with real data from the
live index, and each has a byte ceiling.

### P2 — Write parity
Settings: application, scheduling (apprise + test send), user prefs (colours, view style, size
units). Settings actions: process imports, re-sync metadata, backup/restore — the last two behind the
token pattern. Logout from every page.
**Done when:** each action is exercised against the live stack once, audited, and refuses with a
sentence when the stack is in read-only mode.

### P3 — Live and polish
**Playback telemetry:** the ~15-line progress heartbeat (throttled `timeupdate` → POST,
`sendBeacon` on `pagehide`) so continue-watching survives the SPA. Decide sponsorblock: `#t=`
list or marker script. Then: polling policy per screen (queue, status, transcribe, logs),
bulk-action progress, keyboard shortcuts where they earn their keep, print stylesheet for the
video page.
**Done when:** a download triggered from the UI is visible progressing on `/v2/queue/` without a
manual reload, and the page cost stays inside budget.

### P4 — Cutover
`/` → redirect to `/v2/`; old paths redirect (`/channel/<id>` → `/v2/channel/<id>`, etc.). SPA stays
at `/legacy/` behind a one-release flag. Stop publishing `dist/`; drop the static swap.
**Done when:** no route reaches `frontend_index` except `/legacy/`, and the exposure audit is unchanged.

### P5 — Retire
Delete `frontend/`, the eslint/prettier hooks, the frontend deploy script, and the `dist` mount.
`docker build` no longer needs node; `publish.sh` no longer needs npm.
**Done when:** `git grep -i node` finds nothing in the release path, CI is green, and the image is
built without a node stage.

---

## 7. Definition of done for "meet or exceed"

- Every legacy page has a `/v2/` URL, listed in a table that a test reads.
- A crawl test: each URL answers 200, contains its primary control, and stays under its gzip ceiling.
- Actions that change data are POST, token-gated, audited, and reversible (quarantine, not delete).
- Two viewports pass: 360 px and desktop; one pass with JS disabled.
- Auth modes tested per deployment mode; anonymous users never see a data page.
- The SPA directory is gone, and no build step needs npm.

---

## 8. Decisions that are yours, not mine

1. **Auth modes** — which must work on day one: `single`, `local`, `ldap`, `forwardauth`?
2. **Playlists** — read-only (browse a playlist, play it) or full manage (create, reorder, delete)?
3. **Backup / restore in the UI** — or keep it CLI-only and document it?
4. **A `/legacy/` release** — one release of overlap, or cut and delete in one go?
5. **Apprise notifications** — still wanted, or is that screen obsolete for this deployment?
6. **Grid/list view styles** — do you actually use them, or is one layout enough?
