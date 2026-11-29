# UI redesign spec — a second shell, built alongside the first

Status: proposal, 2026-11-28. Companion to `docs/ui/usability-study-2026-11-28.md`.
Nothing here is built yet except the two Downloads-page changes listed in §9.

---

## 1. The decision in one paragraph

Add a **server-rendered UI in Django templates + HTMX, mounted at `/v2/`**, and leave the
React SPA exactly where it is at `/`. Both run from the same Django process, read the same
Elasticsearch through the same `backend/*/src` modules, and share the same session login.
Build the new shell screen by screen while the archive keeps working; make it the default
only when it has parity on every screen someone actually uses. The API is untouched, so the
MCP server, the browser extension and every script keep working throughout.

---

## 2. Why this, and not the alternatives

Three candidates were considered. The criterion is the operator's own: **fast in the
browser, cheap on the box, and easy for an LLM to change.**

| | A. Keep fixing the SPA | **B. Django templates + HTMX at `/v2/`** | C. Rewrite in Svelte/Solid |
|---|---|---|---|
| Bytes before first screen | 540 KB JS | **~20–40 KB HTML + ~14 KB htmx** | ~120–180 KB JS |
| Build step to see a change | vite build + copy + index swap | **none — save template, refresh** | vite build |
| Toolchain | node + npm + tsc + vitest | **python only (already the gate)** | node + npm |
| Files to touch for one field | loader, store, page, component, CSS, type | **template + view** | component + store |
| Where lists are built | browser, from JSON | **server, one ES query** | browser |
| Risks | the loop that produced today's defects stays | two UIs to keep coherent | a new toolchain, same plumbing |

**Why not A.** It works, and it is why the Downloads page could be fixed today. But the
expensive part is not any single fix, it is the loop: change → `tsc` → `vitest` → `vite
build` → copy hashed asset → swap `index.html` → hard-reload. That loop is paid on every
margin. It is also why five of the nine findings in the study share a cause nobody is
incentivised to touch: the shell that would fix them all costs a build to iterate on.

**Why not C.** A lighter framework is still a framework: a node toolchain, a bundle, a
hydration boundary, and the same state plumbing that makes `SettingsApplication` import
twelve modules. It would buy the smallest share of the win for the largest share of the
churn.

**Why B is genuinely fast.** Django already owns the session, the ORM, the task records and
the Elasticsearch client. The new shell makes one query per screen and returns finished HTML.
There is no client-side render pass, no JSON→component→DOM round trip, no store hydration.
On a LAN the whole first paint is a single request that is smaller than the *source map* the
current build ships alongside its bundle.

**The honest cost of B.** Two UIs exist at once, and if the new one is allowed to invent its
own query logic, the archive gets two definitions of "pending". That is prevented by rule
R2 in §5, not by good intentions. Templates also make it easy to write presentation logic
that belongs in a module — rule R3.

---

## 3. Architecture

```
GET /                 → SPA (react-router, unchanged)
GET /v2/              → ui.views.home        → templates/ui/home.html
GET /v2/queue/        → ui.views.queue       → templates/ui/queue/page.html
GET /v2/queue/rows    → ui.views.queue_rows  → templates/ui/queue/_rows.html   (htmx fragment)
POST /v2/queue/auto   → ui.views.auto_switch → templates/ui/queue/_switch.html (htmx fragment)
...
GET /api/...          → unchanged; the SPA, the MCP server and scripts keep using it
```

- **New Django app** `backend/ui/` with `views.py`, `urls.py`, `templates/ui/`, `static/ui/`.
  `APP_DIRS` is already true, so app templates are found without touching `TEMPLATES`.
- **Views are thin and call the same modules the API calls.** A screen that needs the queue
  calls the same pure function `download/src/priority.py` or `common/src/` helper the API
  view calls. Views never build an Elasticsearch body inline.
- **HTMX is vendored**, not pulled from a CDN: `backend/ui/static/ui/htmx.min.js`, pinned by
  version and hash in the README. The archive is offline-first; a UI that breaks when the
  internet is down is not an archive UI.
- **CSS**: one file, `static/ui/ui.css`, using the theme variables the existing themes
  already define (`--main-bg`, `--highlight-bg`, `--accent-font-light`, `--accent-font-dark`,
  `--main-font`). Themes keep working because the variables do. My CSS is contained in
  roughly 120 lines today (`page-with-rail`, `auto-download`) and that is the target scale.
- **No client-side routing, no client-side store.** Navigation is links. State that must
  survive a reload lives in the URL (the SPA already learned this: every queue filter is a
  query parameter, and it is the best idea in the current queue page).

---

## 4. The shell

Every screen is the same three regions. This is what fixes C1 (stability), C5 (hierarchy)
and C6-1 (widths) at once, instead of nine times.

```
┌───────────────────────────────────────────────┬──────────────────┐
│ header: product, breadcrumb, search, session  │                  │
├───────────────────────────────────────────────┤   rail           │
│ main: ONE object — a list, a video, a form    │   (sticky)       │
│                                               │   • switches     │
│                                               │   • task status  │
│                                               │   • the numbers  │
└───────────────────────────────────────────────┴──────────────────┘
```

Rules:

- **The main column never moves** because something happened elsewhere. Anything that can
  appear on its own (a task starting, a run finishing, a scan) renders in the rail.
- **The rail is the only place that may change without being asked.** Everything in the main
  column changes only in response to the operator.
- **One `<h1>` per screen.** Sub-sections use `<h2>`; there are no competing titles.
- **A single content width**, defined once (`--content-max`), used by header, main and rail.
  No `.boxed-4`, `.boxed-5`, `.boxed-6`, `.boxed-7`.

---

## 5. Rules that make it LLM-developable

These are the actual answer to "easy for LLMs to develop" — not a framework choice, but a
shape that keeps a change local and verifiable.

| Rule | Statement | Why |
|---|---|---|
| **R1** | One screen = one view function (≤ 60 lines) + one page template (≤ 150 lines). Fragments live beside it as `_name.html`. | A change is one file, found by grep, reviewable in one diff. |
| **R2** | No query building in views or templates. Both call the module the API calls. | One definition of "pending", one place to fix it. |
| **R3** | Templates render; they do not compute. Anything with a condition on data gets a property on the object or a helper, not template `{% if %}` chains. | Template logic is the hardest thing to test and the easiest to duplicate. |
| **R4** | Every screen has a pytest that requests it and asserts visible text plus status code. Fragments get their own test. | The gate already runs pytest; the UI joins it instead of adding a second gate. |
| **R5** | A failed query renders a visible line ("the index did not answer"), never an empty list and never `null`. | C3-1: empty and broken must not look the same. |
| **R6** | Buttons are `<button>`; icons get `aria-label`; every toggle has a `<label for>`; `:focus-visible` is styled in every theme. | C4-1/C4-2, mechanical. |
| **R7** | Anything the operator can start reports three states: sent, working, done — read from the side that owns the truth (the index or the artifact), not from the POST. | The project's existing doctrine; the shell should make it the default rather than a per-component achievement. |
| **R8** | One list-wide interaction per page is a form POST that returns the fragment; no per-keystroke requests without `hx-trigger="keyup changed delay:350ms"`. | The 1 Hz poll is what happens when nobody writes this down. |
| **R9** | Every screen works with JS disabled, degraded: links navigate, forms submit, the rail is stale but present. | htmx is an enhancement layer, not a prerequisite. It also makes the screens testable without a browser. |

---

## 6. Performance budget (acceptance, not aspiration)

| Metric | Budget | How it is measured |
|---|---|---|
| HTML per screen, gzipped | ≤ 12 KB | `curl -s --compressed -w '%{size_download}'` |
| JS total | ≤ 20 KB raw (htmx ~14 KB) | file size in the image |
| Elasticsearch queries per screen | exactly 1 (+1 per fragment) | count in the view |
| TTFB, LAN | < 100 ms | `curl -w '%{time_starttransfer}'` |
| First contentful paint | < 250 ms | devtools, warm and cold |
| Layout shift when a task starts | **0** | rail-only rendering; nothing in main moves |
| Requests while idle | **0** | no polling except while a fragment explicitly asks |

The queue is the stress case: 240k+ rows, 3k+ channels. Server-side pagination means the
browser never holds more than one page, which is the property the SPA already has and must
keep.

---

## 7. Screens, in build order (MECE over the 21 routes)

| Phase | Screen | Routes covered | Ships when |
|---|---|---|---|
| P1 | Shell + login + **Queue** (read) | `/v2/`, `/v2/queue/` | list, filters, sort, pagination render server-side; switch in the rail |
| P2 | Queue actions | same route | per-row actions, bulk actions scoped by the same filter panel, Start/Stop, auto switch (done in SPA today) |
| P3 | **Watch** | `/v2/video/<id>` | player, transcript, in-transcript search, comments |
| P4 | Library + search | channels, channel tabs, playlists, playlist, search | lists + one detail each |
| P5 | Settings | dashboard, application, scheduling, actions, user | per-section form, one POST per section |
| P6 | Cut over | — | `/` → new shell, SPA moves to `/classic/` |

Order is deliberate: P1 and P2 cover the screen the operator uses most and the only one
where "state beside the work" matters daily. P5 is last because settings are read rarely and
are the easiest to leave in the SPA while everything else moves.

---

## 8. What stays true during the migration

- **The API is the contract.** `/api/*` keeps its shapes; the SPA and the MCP server are
  both consumers and neither is asked to change. If a screen needs data the API cannot
  provide, add the endpoint (HTTP-visible) rather than reaching into Elasticsearch from a
  template.
- **The SPA is frozen, not fixed.** Bugfixes only, no new features, no new pages. Two
  actively developed UIs is how a fork grows two vocabularies (C6-2) permanently.
- **No data migration.** Every screen reads what exists; nothing is rewritten.
- **Rollback is one line.** `/` either points at the SPA or at the shell; both stay deployed
  until the shell has run every screen for a week without an incident.

---

## 9. Already done, in the SPA (2026-11-28)

Kept in the old UI because the operator needed them now, and they are the prototype for the
shell's rules:

- `page-with-rail` — the sticky rail, applied to Downloads (`frontend/src/style.css`).
- `AutoDownloadToggle` — an optimistic switch with a 20 s true-up, writing one key through
  `/api/download/auto/` (`frontend/src/components/AutoDownloadToggle.tsx`), backed by a
  scheduler flag the download task actually consults (`backend/download/src/auto.py`).

Both map onto the shell unchanged: the switch is a rail component; the rail is the shell's
right column.

---

## 10. First task, if this is approved

`backend/ui/` — app skeleton, base template with the shell, `/v2/queue/` returning a
server-rendered first page of the queue (50 rows, filters from the URL, one ES query), the
switch in the rail as an htmx fragment, and four pytest cases per R4/R5. No changes to
`/api/*` and no changes to the SPA. That is a day's work and it answers the only question
that matters: whether the new shell is actually faster to iterate on than the old one.

---

## 11. P1 as built (2026-11-28), with numbers

Shipped and live at `/v2/queue/` beside the SPA. Built in the order above, with one
deliberate change from the plan: **no htmx either.** The first page is a plain `GET` that
returns finished HTML, and the switch is a `<form method="post">` with Django's CSRF token
and a redirect back. Measured against the live archive, signed in, on the real queue:

| Measure | Old UI (study) | Shell, measured |
|---|---|---|
| Bytes before first screen | 540 KB JS + 22 KB CSS | **4,530 B gzip** (27,715 B HTML) |
| Script tags on the page | the whole app | **0** |
| Requests to see 50 rows | bundle + `/api/download/` + notifications at 1 Hz | **1** |
| Rows rendered by the server | no | 50, `/video/<id>` links |
| Rail blocks that can push the list | 3 (in flow) | **0** (sticky, out of flow) |
| Requests per hour per idle tab | ~3,600 (1 Hz poll) | **0** |
| Lines of code shipped | 15.7k across 205 files | ~700 in `backend/ui/` |

Acceptance, all against the running container:

- anonymous `GET /v2/queue/` → `302 /login?next=/v2/queue/`; signed in → `200`
- `?sort=nonsense`, `?page=0`, `?size=500` → `400` each, with the reason on the page
- `GET /v2/queue/auto/` → `405`; `POST` without a CSRF token → `403`
- `POST enabled=off` → `302`, `/api/download/auto/` reads `{"enabled": false}`, and the
  redirected page reads **OFF**; `POST enabled=on` → the reverse; `POST enabled=maybe`
  changes nothing and says so
- `?filter=pending` returns 50 pending rows; page 2 is a different 50

Two defects were found by asking the live server rather than reading the code, and both
are now regression tests: a multi-line `{# ... #}` template comment was rendering as
visible text on the page, and five `docker exec "CT_WORKER"` calls in the deploy scripts
passed the literal string `CT_WORKER` as a container name — so every worker probe had been
failing since the tier split, and redeploy.sh recreated the worker while reporting that it
could not tell whether a download was in flight. That is the check that exists to avoid
killing a download mid-file; it had never once run.

### What P2 needs, in dependency order

1. Watch page (`/v2/video/<id>/`) — the screen that makes or breaks the shell: transcript
   with timestamps and cue links, one query per page, no player re-render per cue.
2. Channel page, then search — search must reuse `queue_query` the way the queue does, or
   the two will drift.
3. Delete/ignore with `ui.src.destructive` wired in: preview → token → act. The gate is
   written and tested; nothing calls it until P2.
4. Only then a decision about htmx, if the plain-form approach ever becomes a limit. So far
   it has not: every interaction on the queue page is one navigation.

---

## 12. P2 as built (2026-11-29): watching and curating

Built against `docs/ui/user-stories.md`, which is the document that decides what belongs on a
screen. Items 1 and 2 of the list above are done; item 3 (delete/ignore through the gate) and
`/v2/search/` are not.

### The watch page, measured on a real 15-minute video

`/v2/video/AWVMvnLgrSg/` (LS swap, 22m 49s), signed in:

| Measure | Value |
|---|---|
| Response | **200, 30,087 B raw / 6,513 B gzip** |
| `<script>` tags | **0** |
| Cues rendered | 109, each with a `?t=` link |
| Summary line | `109 cues · 1450 words · 15m 12s of speech` |
| `?q=right` | `11 of 109 cues match`, every hit wrapped in `<mark>` |
| `?t=120` | exactly **1** cue marked current |
| `?t=lunch` | **400**, naming the value |
| unknown id | **404**, naming the id |

### The channel page

`/v2/channel/UCOOxs8eWBHbih7Hxv-NmOQA/` → **191 in the archive, 182 with a transcript, 9
without**; `?needs=1` returns exactly **9 rows**. The two numbers agree because both come
from the index in the same request — the rail's promise from P1, kept on a second screen.

### Nomination, end to end

`POST /v2/video/GYae2ir1_Ks/transcribe/` → **302** back to the page, which then reads
**queued**, and the row is really there:

```
ta_asr_queue/GYae2ir1_Ks
  status: requested   requested_by: ui
  requested_at: 2026-11-29T00:11:49Z
  title: Supplemental Video: Sodium Acetate Demo   channel: MIT OpenCourseWare   duration: 131
```

That is the whole story A4 chain: no words → visible reason → one POST → a queue row the GPU
tool already knows how to drain → a page that says what happened rather than a toast that
says what was hoped.

### What P2 taught the design

- **"No transcript" is four states and the page must not merge them.** The state comes from
  `asrqueue.video_state`, which the API already had; the shell only had to stop pretending
  they were one thing.
- **The citation is the URL.** `?t=` both marks a cue and is what every cue links to, so
  there is no separate "copy link" control and no JavaScript to implement one.
- **A page that reads the index twice can contradict itself.** Channel counts and the
  filtered list are two reads, and they agree only because the filter is a term clause over
  the same documents — worth knowing if either ever moves to an aggregate.
- **The probe was wrong twice before the app was.** A 403 on the nomination was an empty
  CSRF cookie (the jar had been filled from a page with no form), and a "row not written" was
  a `POST` to a `_doc/` path used as if it were a `GET`. Both are in the runbook: fill the jar
  from the page that carries the form, and read Elasticsearch documents with `GET`.

---

## 13. The five-package partition (2026-11-29)

The remaining screens were built as five disjoint packages in parallel, because they have one
owner per file and therefore cannot collide. The partition is MECE over the shell's remaining
work: every route in this section belongs to exactly one package, and no file is written by
two.

| Package | Route | Answers | Owns |
|---|---|---|---|
| `find` | `/v2/find/` | B2 — "are there other videos on this subject?" | `views_find.py`, `src/find.py`, `urls_find.py`, `ui/find/`, `test_find.py` |
| `library` | `/v2/library/` | B1/B3 — which channels are here, and which eat the GPUs | `views_library.py`, `src/library.py`, `urls_library.py`, `ui/library/`, `test_library.py` |
| `asr` | `/v2/asr/` | C1/C3 — the 23:00 check on the transcription queue | `views_asr.py`, `src/asrstatus.py`, `urls_asr.py`, `ui/asr/`, `test_asr.py` |
| `continue` | `/v2/continue/` | A6 — the half-finished pile | `views_continue.py`, `src/watchstate.py`, `urls_continue.py`, `ui/continue/`, `test_continue.py` |
| `gate` | `/v2/act/…` | B5 — the first real removals, two-step and audited | `views_gate.py`, `src/gate.py`, `urls_gate.py`, `ui/gate/`, `test_gate.py`, **and `src/policy.py`** |

Two structural decisions made the partition possible, and both are load-bearing:

**One URL module per screen, included from `ui/urls.py`.** Before this, every route lived in
one file, so five packages would have fought over one list. `ui/urls.py` now includes five
modules that each start empty, and each package fills its own.

**The audit had to learn to see includes.** `policy.audit` walked `urlpatterns` and read
`pattern.callback`, which an `include()` does not have — so after the split it would have
crashed, and had it instead skipped what it could not read, it would have reported a clean
sheet for routes it never examined. That is strictly worse than no audit, because it is a
false assurance. `policy._routes` now recurses into resolvers, and the domain of the check is
the same as before the split.

**Shared files, deliberately single-owner:** `urls.py`, `views.py`, `base.html` and `ui.css`
belong to the integration step (this document's author), not to any package — which is why a
package that needed a new CSS class was told to write `static/ui/<pkg>.css` and have it
concatenated rather than edit the shared stylesheet.

Each package was also given the same four honesty rules, because they are the ones that have
already been violated once in this project: an unknown number reads "unknown" and never 0; a
broken index must never paint like an empty result; an ES total with relation `gte` reads "at
least N"; and no package may invent a capability it did not find — the `gate` package was told
in as many words that an honest refusal to delete is a better deliverable than a fabricated
delete path.
