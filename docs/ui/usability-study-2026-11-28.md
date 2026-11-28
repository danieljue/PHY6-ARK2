# Usability study — PHY6 ARK2, 2026-11-28

Scope: the browser UI of this fork (the SPA under `frontend/`), as it is deployed on the
archive today. Not the API, not the MCP server, not the TV/cast path.

Method and evidence class are stated up front because they bound every claim below.

---

## 1. How this was measured

**Evidence used**

| Kind | What it is | Trust |
|---|---|---|
| Component source | Every page and component read directly, 205 files / 15,714 lines | primary |
| Build output | `frontend/dist` measured after a real build | primary |
| Request behaviour | The loader/action call graph per page, from the imports | primary |
| Markup defects | Counted by pattern across `frontend/src` (`<img onClick`, `htmlFor=""`, `setInterval`) | primary |
| **Screenshots** | **None.** The app sits behind a login and this study did not have a session | — |

The last row matters. A usability study usually shows what is wrong in a picture; this one
cannot, so it rests on what the code and the build provably do — sizes, counts, timings,
and the DOM the components emit. Nothing here is a guess about how something *looks*.
Where a finding needs eyes (spacing, contrast, whether the rail is pleasant), it is flagged
**needs-eyes** rather than asserted.

**What is out of scope on purpose:** visual taste. "I don't like it" is the operator's call,
not a finding. Everything below is either a defect with a mechanism, or a cost with a number.

---

## 2. The measured baseline

| Fact | Value | Why it matters |
|---|---|---|
| JS shipped, single chunk | **540,165 B** (`.map` 2.5 MB alongside) | one parse of everything, for every cold load |
| CSS shipped | 25,245 B + 2,195 lines across 5 theme files | fine; not the problem |
| Images under `public/img` | 1,007 KB | more bytes than the CSS, mostly icons |
| Routes | 21 | small surface; the weight is per-page plumbing |
| Frontend files / lines | 205 / 15,714 | ~75 lines per file, much of it store and loader glue |
| Backend endpoints | 88 | the API is not the bottleneck |
| Loader/action imports per heavy page | Download 8, Playlist 8, Video 7, SettingsApplication **12** | mount-time request fan-out |
| Notification poll | **1,000 ms**, repeating while a task runs | 3,600 requests/hour **per open tab** |
| LogPane poll | 3,000 ms while open | acceptable |
| Pagination cap | displays `10,000+` above 10k | queue is 240k+; the number stops being information |

Sizes are from a real `vite build` on the tree at commit `91e92f72`, not from a release: they
are the numbers this study measured, and they move with every commit. Counts (`<img>`, labels,
routes, files) are `grep` over `frontend/src` at the same commit and are reproducible by
anyone with the tree.

Two of those deserve a sentence each.

**The 1 Hz poll is the single most expensive habit in the app.** `Notifications` is mounted
on pages that are meant to be left open (Downloads, Home). While any task is running it
re-asks `/api/tasks/` every second, per tab. A download run is exactly when someone is
watching, so the app is at its most chatty when it is at its busiest, and every answer is a
full task list that usually has not changed.

**540 KB is a cold-start tax, not a page cost.** Once loaded, route changes are instant —
the SPA is genuinely fast in use. The cost is paid on every first visit, every hard reload,
every phone on the LAN, and by every deploy that invalidates the hash.

---

## 3. The concern classes (MECE)

Findings are partitioned into six classes. **Mutually exclusive**: each finding is assigned
to the one class that names its mechanism, never two. **Collectively exhaustive**: every
defect found falls in one of these; if a new one doesn't, the taxonomy is wrong and gets
fixed rather than given a seventh bucket.

| # | Class | The question it answers |
|---|---|---|
| C1 | **Stability** | Does the page move while I am using it? |
| C2 | **Speed** | What does the browser pay to show me this? |
| C3 | **Feedback honesty** | Does the screen tell me what actually happened? |
| C4 | **Reach** | Can I operate this without a mouse and a working pair of eyes? |
| C5 | **Density and hierarchy** | Is the important thing the biggest thing? |
| C6 | **Consistency** | Do the same words and gestures mean the same thing everywhere? |

---

## 4. Findings by class

### C1 — Stability (2 findings, 1 fixed today)

**C1-1 · Status blocks moved the page under the cursor — FIXED 2026-11-28.**
`Notifications` and `QueueStats` rendered in normal flow above the list on Downloads.
A task starting, a run finishing, a scan beginning each inserted a block between the
heading and the rows, so the rows shifted down while being read or clicked. On a queue this
deep, the list *is* the work. Replaced with a sticky rail (`page-with-rail`); the main
column no longer moves because something happened elsewhere.

**C1-2 · The same defect is still live on every other page.** `Notifications` is mounted in
flow on Home, Channel, Video, Playlists and Settings. Any task notification shoves content
down there identically. The fix exists now (`.page-rail`); it is applied to one page.

### C2 — Speed (4 findings)

**C2-1 · 540 KB parsed before anything renders.** No code splitting: the settings screens,
the player, the cast receiver and the queue all arrive in one chunk. A cold load on a LAN
tablet pays for all of it to read one page.

**C2-2 · Mount-time request fan-out.** Pages fire their independent fetches in parallel
rather than in sequence, which is correct, but the number is high — `SettingsApplication`
pulls 12 modules and renders one long form. On a homelab box with a single worker, twelve
simultaneous requests is a queue of its own. **Needs measuring**: actual p50 with a cold
cache, not asserted here.

**C2-3 · 1 Hz notifications poll.** Above. The honest fix is not a slower timer but a
cheaper question: ask "is anything running, and what changed" once, or push it.

**C2-4 · Rebuild-and-copy is the deploy path for any CSS change.** The SPA must be built
(`vite build`), the hashed asset copied into the served directory, and `index.html` swapped.
A colour tweak costs a build. That is not a browser cost, but it is a cost the operator
pays every time they want to change a margin, and it shapes what gets fixed.

### C3 — Feedback honesty (3 findings)

**C3-1 · A failed panel renders nothing.** Components return `null` on a failed fetch —
deliberate, so one broken panel does not put an error bar over a working page. The cost is
that "no data" and "request failed" look identical. On the queue, an unreachable index and
an empty queue both show an empty list.

**C3-2 · A recorded request is not a result.** The queue's action buttons report what was
sent. `QueueStats` was already fixed to read depth from the index instead of a hard-coded
number; the general pattern (poll the side that owns the truth) is applied per component,
not by the shell, so each new button can get it wrong again.

**C3-3 · Pagination stops being information above 10,000.** `downloadCount == 10000` renders
`+`. For a queue of 240,000 the number reads as "a lot" — which is what `QueueStats` exists
to correct. Two sources of truth for "how much is waiting", one of them capped by design.

### C4 — Reach (3 findings, all mechanical)

**C4-1 · 65 `<img>` tags are the buttons.** An icon with `onClick` is not a button: it has no
tab stop, no `role`, no keyboard activation, and its accessible name is whatever `alt` says
(`alt="rescan-icon"`, `alt="download-icon"`). Rescan, Start download, grid/list toggle, the
stop control and the settings toggles are all operated this way. A keyboard user cannot run
this archive.

**C4-2 · 14 labels point at nothing.** `htmlFor=""` means clicking the word beside a toggle
does nothing, and a screen reader announces an unlabelled checkbox. It also makes the
control smaller than it looks.

**C4-3 · Colour carries state.** On/off toggles are distinguished by which of two labels
(`onbtn` / `ofbtn`) is printed beside them. That is text, so it survives greyscale — but the
*switch* itself is a checkbox with no visible focus ring, so tab-to-tab navigation is
invisible even where it works. **Needs-eyes** on the four themes, since each theme sets its
own accent.

### C5 — Density and hierarchy (2 findings)

**C5-1 · Everything is the same size.** Every page is a stack of `.boxed-content` blocks with
an `h1`, an `info-box`, and then a list. The queue page carried four separate blocks of
equal visual weight — stats, controls, search, results — before today's change. The one
thing the operator came for (the list) was the last and the least marked.

**C5-2 · Long prose explanations sit inside controls.** `QueueStats` renders five full
sentences of operational explanation above the queue ("… so they sit behind everything that
has. Downloads are working — they are simply this far back."). The sentences are *correct and
were written to stop a specific misreading* — but they are permanent fixtures above the
work, and they get read once. They belong behind a disclosure, or in a rail, which is where
they are now.

### C6 — Consistency (3 findings)

**C6-1 · Three different page widths.** `.boxed-content` is 80% wide with a 1000px cap;
`.boxed-4` is 80%/1200; `.boxed-5,6,7` are 85% uncapped. A page made of several blocks can
have several gutters, so nothing lines up between the top of the page and the bottom.

**C6-2 · Two vocabularies for the same thing.** "Download" / "Downloads" / "queue" /
"pending" / "videos in queue" all appear on one screen. "Ignore" vs "ignored", "promoted"
vs "priority". The API is consistent; the labels are not.

**C6-3 · Settings are one screen and one save.** Twelve loaders, every group on one page,
each field saving on change. There is no "what did I just change" trail and no per-section
scope. (Contrast: the queue's bulk actions are scoped by an explicit filter panel.)

---

## 5. Route coverage (a second, independent partition)

Findings above are partitioned by **mechanism**. Coverage is a different question, so it gets
its own partition by **screen**, and every one of the 21 routes appears exactly once. No route
is unexamined; none is counted twice.

| Screen group | Routes | Components read |
|---|---|---|
| Session + shell | `/login`, `*` (404), `/about`, `Base` (nav, footer) | Login, NotFound, About, Base, Navigation |
| Home | `/` | Home, OverviewStats, ApplicationStats, BiggestChannelsStats |
| **Queue** | `/downloads` | Download, QueueStats, QueueSearchPanel, QueueBulkActions, DownloadListItem |
| Library | `/channels`, `/channel/:id` + `/video` `/streams` `/shorts` `/playlist` `/about`, `/playlists`, `/playlist/:id` | Channels, ChannelBase + 6 tabs, ChannelList, Playlists, Playlist |
| Watch | `/video/:id` | Video, VideoPlayer, TranscriptPanel, TranscriptMatches, CommentBox |
| Find | `/search` | Search, SearchExampleQueries, Filterbar |
| Settings | `/settings` + `/dashboard` `/actions` `/application` `/scheduling` `/user` | SettingsNavigation, SettingsDashboard, SettingsActions, SettingsApplication, SettingsScheduling, SettingsUser, InputConfig, ToggleConfig |

Counted: 1 + 1 + 1 + 9 + 1 + 1 + 7 = **21**. Only three of them — Queue, Watch, Settings — carry
the bulk of the interaction weight, which is why the spec builds Queue and Watch first and
leaves Settings for last.

---

## 6. Severity register

Severity is "what it costs the operator when it bites", not "how hard it is to fix".

| ID | Finding | Severity | Bites when |
|---|---|---|---|
| C1-2 | Notifications still shift every other page | **High** | any task runs while reading |
| C4-1 | 65 icon buttons are not keyboard-operable | **High** | keyboard-only use; also blocks automation |
| C2-1 | 540 KB single chunk | **Medium** | first load on a slow device |
| C2-3 | 1 Hz poll while working | **Medium** | long sessions during downloads |
| C3-1 | Failure looks like empty | **Medium** | index or worker unhappy |
| C1-1 | Downloads page shifting | ~~High~~ **fixed** | — |
| C4-2 | 14 dead labels | Low | every toggle, every time |
| C5-1 | Flat hierarchy | Low (cosmetic) | first minute of every session |
| C6-1/2/3 | Widths, vocabulary, settings scope | Low | daily, in small doses |

---

## 7. Is it critical enough for a redesign?

The threshold should be a mechanism, not a mood. Three tests:

1. **Do the defects share a cause?** Yes, five of the nine are "the page is one flat column
   rendered by components that each own their own fetch and their own layout". A rail fixed
   one page; the cause is in the shell, which does not exist.
2. **Does fixing them individually cost more than replacing the shell?** They are already
   each one small change — but each one touches a page component, its store, its loader and
   its CSS, and needs a build to see. That is the expensive loop (C2-4), paid per fix.
3. **Is the cost bounded?** The API is fine: 88 endpoints, stable shapes, already used by
   the MCP server. Only the presentation layer is in question, and it is 15.7k lines of
   which most is glue that a server-rendered shell deletes rather than ports.

**Verdict: yes — a new shell, not a new backend, and not a rewrite of the SPA.** The
recommendation, its architecture and its acceptance criteria are in
`docs/ui/redesign-spec.md`. The old UI stays in place and keeps working while the new one is
built page by page, because the archive is in daily use and the queue does not pause for a
redesign.
