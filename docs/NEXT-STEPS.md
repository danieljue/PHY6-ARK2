# What comes next

The long view lives in `docs/ARC.md` (seven MECE tracks, T1 READ … T7 SCALE). This page is the
short horizon: the next few packages, in the order their blast radius allows.

Written 2026-11-29, after five screens went live at `/v2/` (image `22df712a`). Every item below
carries the command that proves it is finished, because "done" that nobody can check is a
claim, not a state.

## The rule that outranks this list

**The archive is sacred: 238,425 videos, 11,000 channels with something kept, and the indices
that describe them.** A page is worth nothing if the thing it describes is gone. Three
invariants hold for every item here, and an item that cannot hold them does not ship:

1. **Nothing unlinks.** A removal is a rename into quarantine
   (`common.src.quarantine`, suffix `.deleted`) and then metadata removal — the shape
   `docs/DELETION.md` already describes and `YoutubeVideo.delete_media_file()` implements.
   New code calls that path or it does not remove anything.
2. **No new `_delete_by_query`.** Bulk metadata removal by filter is a single typo away from a
   six-figure loss, and the fix for a bad filter is not another filter. Batch work enumerates
   ids and acts on exactly those ids.
3. **Every write is read back.** A 200 from Elasticsearch is an acknowledgement, not a fact.
   Any item that writes verifies the document afterwards, and any probe that could write is
   read-only unless a flag says otherwise (`PROBE_EXECUTE=1` exists because a probe of mine
   ignored a real queue row by accident).

Snapshot before any migration, rollback line in every deploy report, and one deploy at a time.

## Shipped in wave 2 — four packages, one deploy (2026-11-29)

`sha256:b01efb44…` at commit `6c4fecde`. Four disjoint packages ran in parallel, all GET-only, so
nothing in this wave could write to the archive by construction rather than by care.

| item | commit | what the live archive says |
|---|---|---|
| P0 — `/v2/words/` | `c0020545` | `q=valve+lash` → 200, **phrase match**, 20 moments, 40 links all `/v2/video/<id>/?t=<sec>`, **0** SPA-shaped `/video/` links, first hit `oLO51jYvpUI @ 1632s`; coverage printed live: "Phrase search reaches 207,099 of 238,456 videos" |
| P3 — `/v2/status/` + seatbelt | `1fda9a1d` | 200, 0 scripts, health **yellow** with the sentence that explains yellow, beat intervals read from the beat's own rows ("every 20 minutes", "every 1 day"), read-only **off** |
| P9a — exact + sorts | `36706657` | `?exact=1` names "exact phrase"; `?sort=duration` names the order; `/v2/library/?sort=biggest` lists **1.8 TB, 1.3 TB, 1.0 TB** — the largest channel is 1.8 TB of a 2.6 TB free budget |
| P5 — budgets as tests | `b5e4c60d` | six pages, 16,355 gzip bytes total against an 18,000 budget; **the queue makes 3 Elasticsearch reads**, the third reading the whole `ta_config` document to render one switch |

**The seatbelt, proved in the running container** rather than asserted: one POST, one real
confirmation token, two runs differing only by `TA_UI_READ_ONLY`. Flag off → 302 and
`effects_called=1` (the effect was a sentinel, so reaching it is proof the path was live and
nothing was written). Flag on → **503** "This archive is in read-only mode (TA_UI_READ_ONLY); the
action was not performed." and `effects_called=0`, with one audit line naming the flag and the
user. After both: `ta_video` 238,456, `ta_download` 249,155, and the probed row still
`pending` / `auto_start: True`.

Backend suite: **1201 passed**, black and flake8 clean. That is 196 new tests in one wave, and
the count is the only claim here that a stranger can re-run without the archive.

**What wave 2 found about us, in order of what it costs:**

1. The queue page reads the entire `ta_config` document to render one switch. Every queue
   refresh pays for the whole settings document.
2. `find` has no pagination beyond the ES 10,000-hit window and says so, but `?sort=duration` on
   a broad query can still hit that ceiling before the interesting rows.
3. Coverage is a whole-archive fact, so a channel-scoped word search prints a coverage sentence
   it must disclaim.

## Shipped in wave 3 — eight packages, one deploy (2026-11-29)

Two fan-outs, disjoint files each, one integration pass. Commits `f72dfd09` (ops) and
`c68ff596` (UI), deployed as **`sha256:f15e3b8f…`**, health 200, migrations unchanged (45 → 45).

| package | deliverable | verified how |
|---|---|---|
| queue actions | `POST /v2/queue/dl/<id>/` — one grab, auto switch OFF | live: `auto_download_enabled()=False`, POST → 302, dispatch recorded `{'force': True}`, GET → 405, read-only → 503 with `effects=[]` |
| chips | filter `select`+Apply → one-click links; Apply left only on the text field | live queue page: 0 `<select>`, `aria-current` present |
| player | 72% centred 16:9, capped at 62vh, dense `<dl class="facts">` under it | 15 tests; CSS invariants pinned by `test_stylesheet` |
| transcripts | per-video "Transcribe now" on channel rows; library "Needs a transcript" column | 14 tests; library still **1** ES read |
| asr settings | `/v2/asr/settings/` — three knobs the code actually reads, everything else read-only | live page names all three keys + `sleep_subtitles` + "next restart" |
| integrity | `/v2/integrity/` — counts vs committed baseline, mapping drift, shard/alias health | live 200; page carries `238456`, `channel_views`, `dl_priority`, `yellow` |
| transcript export | `/v2/video/<id>/transcript.{vtt,srt,txt}` from the player's own parser | live: 75,429 B `text/vtt` starting `WEBVTT`; 78,517 B `application/x-subrip`; 50,591 B `text/plain` |
| exposure + deps | `verify-exposure.sh` (exit 1 on an open surface), `requirements.lock` (63 hashed pins) | real run on the host; lock reproduces `pip freeze` with an empty diff |

**Live page weights** (gzip, staff session, `js:0` throughout): queue 5,207 · find 1,896 ·
words 4,054 · library 4,872 · continue 4,068 · asr 2,235 · asr/settings 2,721 · status 2,468 ·
integrity 2,463.

### Three findings from this wave that change what we do next

1. **A video page is not 3.7 KB — it is 32 KB gzipped when the transcript is long.** The budget
   test's fixture has a handful of cues; the live `oLO51jYvpUI` page carries its whole transcript
   and gzips to **31,972 B**. The per-page ceiling does not describe the worst case, and any
   "kilobytes" claim should say "kilobytes, plus the transcript". A windowed or paged transcript
   is a T1 item, not a budget tweak.
2. **Redis answers `PING` with credentials off.** Internal-only, so one container hop, not an open
   door — but it is the Celery broker and anything reaching it can enqueue any registered task.
   `verify-exposure.sh` now fails on it; the fix is a broker password (T5b).
3. **`downloads.sleep_subtitles` is persisted but inert.** `yt_dlp_base.py` hardcodes 3 and never
   reads the stored value. The settings page shows it as inert rather than offering a control
   that does nothing. Either make it read or delete the key — deciding is cheap, guessing is not.

### What this wave cost, honestly

Two test-suite regressions caused by the integration itself, both fixed in the same commit:
`test_stylesheet` still pinned the old sticky two-column player, and `test_asr_settings` mounted a
hand-written URLconf that went stale the moment a nav link was added (it now mounts the real
`ui/urls.py`). Queue and library ceilings were raised with the measured number and the reason in
the comment: 2,337→2,900 and 2,378→3,050.

## Shipped in wave 4a — three packages, one integrator (2026-11-29)

The first arc from `.handover/HANDOFF-NEXT-ARC.md` §7, split by **file ownership** rather than by
feature so no two packages could collide at import time.

| package | deliverable | verified how |
|---|---|---|
| W4.1 transcript window | `?from=&size=` on the player (default 60, clamp 20–300); statline `cues 121-180 of 1,214`; earlier/later are plain links, absent at the ends; `?t=` still wins and says which window it chose | 1,200-cue fixture **2,520 B** gzipped; **live 31,972 → 4,420 B**; 19 tests incl. a walk from window 1 that reaches all 1,200 cues |
| W4.2 numbers and links | `catalog.thousands()`; every count on `/v2/integrity/` grouped; drift and health rows link to the screen that uses that field | 12 tests; the href test parses every link out of the page and GETs it |
| W4.5 `sleep_subtitles` live | the real options dict reads the configured value (clamp 0–30, default 3, coercion reported); the settings row is an input, not an inert note | 76 tests; `test_the_pause_changes_nothing_else_in_the_options` diffs the whole obs dict |

### Three corrections made during integration (all mine, all in the integrator's files)

1. **The nav links carried `?t=`.** Since `?t=` outranks `?from=`, the "later" link on a page
   reached from a word citation returned to the window it came from — a control that looks live and
   does nothing. Paging is navigation; the citation second is not carried. A regression test now
   follows the link from a deep-linked page and asserts the window actually moves.
2. **`subtitle_line` drift linked to `?q=subtitle_line`.** The words screen searches what was
   *said*; a field name is not a phrase, so that search returns nothing and reads as "this archive
   has no captions". The row is unlinked, with the reason in the code.
3. **A multi-line `{# … #}` printed itself onto the page.** Django's `{# #}` is single-line only;
   the "no template comment leaks onto the page" budget test caught it before it shipped, which is
   the whole point of that test.

## Shipped in wave 4b — two findings closed with config, not code (2026-11-29)

Both changes are in the stack's `.env` and compose file on the host, not in this tree, because
they are deployment facts. Nothing in `backend/` changed; the image is untouched.

| finding | what changed | proof |
|---|---|---|
| the broker answered `PING` with no password | `--requirepass ${REDIS_PASSWORD}` on `REDIS_ARGS`, `REDIS_PASSWORD` in the redis service, `REDIS_CON=redis://:${REDIS_PASSWORD}@127.0.0.1:6379` on both app tiers, and the healthcheck authenticates | `redis-cli ping` → **NOAUTH**; the app's own connection → `True`; `celery inspect ping` → **pong, 1 node online**; a dispatched task → consumed by the worker (`skipped: automatic downloads are off`) |
| `TA_SECRET_KEY` unset, so sessions were signed with a key derived from the admin password | `TA_SECRET_KEY` generated on the host, added to `.env` and to both app tiers | a session minted under the **old** password-derived key → **302** (`SuspiciousSession`); one minted under the new key → **200**; `verify-exposure.sh` now says `ok TA_SECRET_KEY: set` |

`verify-exposure.sh` exits **2** afterwards: no exposure, one known gap left (both app containers
still run as root, which is blocked on deciding the ownership of a 47 TB media tree).

**The one that would have bitten:** with `requirepass` set, the redis healthcheck's bare
`redis-cli ping` answers `NOAUTH` and the container is *unhealthy forever* — a broker password
implemented that way takes the stack down instead of hardening it. The healthcheck authenticates
from the container's own environment (`$$REDIS_PASSWORD`, `--no-auth-warning`), and the compose
file says why in a comment.

**Rollback:** `cp .env.bak-20261129T110524Z .env && cp compose-v060-vpn.yaml.bak-20261129T110524Z
compose-v060-vpn.yaml && docker compose -f compose-v060-vpn.yaml up -d redis9 ta ta-worker`.
Rolling the session key back re-invalidates sessions a second time; roll the broker back only.

**Everyone was logged out of the archive by the key rotation** — that is the intended effect, not
a side effect, and it is the one time it is cheap.

## P0 — Wire the caption search that already exists into the shell

**Done in wave 2** (`c0020545`) — live at `/v2/words/`, 207,099 of 238,456 videos reachable,
the rest have no caption track and the page says so. What remains of P0 is not code: deciding
whether `deepsearch.player_link` should keep emitting the SPA's URL space, or stop emitting a
link at all now that two UIs exist. Both UIs build their own today, so the field is dead weight
that a third consumer would copy by mistake.

`GET /v2/words/?q=…` — search the captions themselves, archive-wide, and print results as
**(video, second, the line that was said)**. This is the product thesis, and it is not a new
feature: the backend has had it all along and no page has ever shown it.

**Measured 2026-11-29 on the live cluster:**

- `GET /api/said/?q=valve+lash` answers with `query`, `relaxation`, `count`,
  `total_fragments`, `hits`; each hit carries `youtube_id`, `title`, `channel`, `channel_id`,
  `start_seconds`, `start` (`0:27:13`), `end_seconds`, `lang`, `source` (`auto` / `asr`),
  `text`, `score`, `precision` (`cue` / `chunk`), `excerpt`, and `link`.
- The relaxation ladder is explicit and ordered — `phrase`, then all the words, then some —
  and the response says which rung answered, so a loose result never looks like a strict one.
- Params already supported: `q`, `lang`, `video`, `channel`, `limit` (1–100), `relax`.
- Corpus behind it: `ta_subtitle`, **10,978,793** cue documents, `subtitle_line` as `text` and
  `cue_starts` as `long`. No new index, no new mapping, no write.

What to build is therefore thin, and the thinness is the point:

- `views_words.py` calls `common.src.deepsearch` in-process — not over HTTP to our own API —
  and renders `hits` with the rung named ("phrase match", "all words", "some words").
- **Fix the `link` the API hands back.** It is `/video/<id>/?t=<sec>`, which is the SPA's URL
  space; with two interfaces that is a defect, not a convenience (the same class as a tool that
  queries Elasticsearch behind the endpoint's back). Emit a neutral payload — `youtube_id` and
  `start_seconds` — and let each UI build its own link. The shell's is
  `/v2/video/<id>/?t=<sec>`.
- Show coverage next to the result count, from `GET /api/coverage/`: a phrase search cannot
  reach the 31,615 videos with no caption track, and a page that does not say so implies a
  completeness it does not have.
- `?channel=` and `?video=` are in the URL so a search can be scoped and linked.

**Proof.** `?q=valve+lash` returns the same count as `/api/said/` for the same query; the rung
named on the page matches `relaxation` in the API response; the first hit's link opens
`/v2/video/<id>/?t=<sec>` with that cue marked; a nonsense phrase returns the empty-state
wording with a zero count; the coverage line names the captionless figure; the page issues zero
extra Elasticsearch requests beyond the one search and one coverage read; zero `<script>` tags;
under 20 KB gzip.

**Data risk.** Reads only.

## P1 — Resume, and the part of it the shell cannot do by itself

`/v2/continue/` can only say "not marked watched" because `player` holds no position field. A
position does exist, but not where a page can read it passively, and not where I assumed:

- `POST /api/video/<video_id>/progress/` writes Redis key `f"{user_id}:progress:{video_id}"`
  through `RedisArchivist.set_message`, TTL **60 s** once `watched` is true and **30 days**
  otherwise, and only for `position > 5`. `GET` on the same route returns it.
- **Measured 2026-11-29: `*:progress:*` matches 0 keys.** Nothing has been watched through the
  SPA lately, so a page that only reads them would show an empty block and call it a feature.

So this is two halves, and the second is the interesting one:

1. **Read** the key shape above, tolerant of a missing redis: a page that cannot read progress
   says so and keeps the unmarked list — it does not 500 and does not vanish.
2. **Write, without JavaScript.** The shell's player is a native `<video>` with media fragments,
   so it cannot report playback by itself. The honest JS-free form is an explicit action on the
   watch page — "remember this second" — which posts the `?t=` the page already carries (or a
   typed clock value) to an **additive** route that writes the same key the SPA writes. Two UIs,
   one key, no second source of truth.

**Proof.** `POST` a position through the shell's route → `GET /api/video/<id>/progress/` returns
it (the SPA's own reader agrees) → the video leads `/v2/continue/` with that timestamp → the
link opens at that second → expire the key by hand and the row returns to the unmarked list
without error → with redis unreachable both pages still render and name the failed read.

**Data risk.** One expiring Redis key per user, the same key the SPA already owns. No index
write, no metadata write, nothing that can outlive its TTL.

## P2 — Batch curation behind one enumerated preview

The gate does one row at a time. Curation is bulk work: "these 40 pending rows are on a channel
I do not want". Batch it, but make the preview the contract.

- `GET /v2/act/ignore/?filter=…&preview/` resolves the filter **once**, stores the id set, and
  lists every id and the count on the page.
- The token is bound to a hash of **the set**, not to the filter. A row that appears between
  preview and confirmation is not swept in, because the effect applies the frozen set.
- The effect reports how many of the set it changed and refuses if the count differs.

**Proof.** A filter that matches 3 ids → preview lists exactly those 3 → confirm → exactly 3
`ta_download` docs changed (before/after snapshot by id, all other ids byte-identical) → add a
4th matching row between preview and confirm and prove it is **not** touched → a token minted
for a different set is refused with the gate's own sentence.

**Data risk.** The largest in this list, so it is also the most constrained: frozen set, count
check, per-id audit, no filter ever reaching a delete. `ALLOWED_NON_SAFE` stays at two entries;
this route goes in `GATED_NON_SAFE`.

## P2a — Deleting a video has to also ignore it

Upstream's top-reacted open ask (#286, 13 reactions) and its closed frontend item (#891) say the
same thing from two directions: **a video you deleted comes back** on the next channel refresh,
and the recipe they wrote down is two calls — `DELETE /api/video/<id>/` then
`POST /api/download/<id>/ {"status": "ignore-force"}`. Our gate does each half separately, which
means an operator who deletes a video today gets it re-downloaded tomorrow.

- One gated action, `delete-and-ignore`: the same preview page, stating both effects in one
  sentence ("the file is quarantined and the video is marked never to be downloaded again").
- The ignore row is written with `ignore-force` so it exists even when no queue row does — a
  plain `ignore` is a status update on a document that may not be there.
- One token, one audit line per effect, and if the second effect fails the first is reported as
  done rather than silently rolled back: a quarantined file with no ignore row is recoverable, a
  deleted file is not.

**Proof.** Delete-and-ignore a test video → the media path ends in `.deleted`, `ta_video` has no
document for that id, `ta_download/_doc/<id>` has `status: ignore-force`, and a channel refresh
does not re-queue it; a preview lists both effects; the ignore failing is reported as a partial
success naming which half worked; no test can reach the effect (spies, as with the existing
gate tests).

**Data risk.** The delete half is a quarantine rename and `assert_within` runs first. This is
the item that stops the archive growing back.

## P3 — A read-only seatbelt

**Done in wave 2** (`1fda9a1d`) — `/v2/status/` and `TA_UI_READ_ONLY`, proved in the running
container: flag off reaches the effect, flag on answers 503 and never enters it, counts unmoved.
The one thing P3 asked for and does not have is the **worker's** last heartbeat — the console
reads task results and their ages, not the Celery worker's own liveness. That matters the day the
worker dies while the beat keeps scheduling, so it stays open here.

`TA_UI_READ_ONLY=1` in the environment: every route in `GATED_NON_SAFE` refuses with a 503 that
names the flag, the shell still renders everything, and each refusal writes an audit line. Plus
`GET /v2/status/` — ES health, the three index counts, the queue depth, the worker's last
heartbeat, whether read-only is on, and — from `GET /api/task/by-name/`, which upstream's own
tracker asks to be shown somewhere (#857) — the last outcome of each scheduled task with its age.

That last line is what makes a silent scheduler visible (#967, 12 reactions: "scheduler is not
scheduling pending tasks anymore"). A beat that has not produced a `download_pending` result in
longer than its own interval is the single most useful number on the page, and it costs one
read.

**Proof.** Set the flag, restart the web tier, then: the four gated routes answer 503 with the
flag's name; `ta_download/_count` and `ta_video/_count` are unchanged across 20 attempts; every
page still answers 200; the audit shows one `refused` line per attempt with the operator's name.
Unset the flag and the preview answers 200 again.

**Data risk.** It exists to remove risk. The failure mode to avoid is a flag that silently does
nothing — so the proof is an attempted write, not a rendered banner.

## P4 — A backup whose completeness can be proved

**Partly done 2026-11-29** — a named anchor now exists at every layer, and the restore was drilled
rather than assumed: `ta_channel` restored into a scratch index held 11,038 docs, identical to
live, and the scratch index was removed afterwards. `docs/RECOVERY.md` is the generic procedure;
what remains is the half that matters for a failure rather than a mistake — **the snapshot
repository is on the same pool as the data**, so an off-pool or off-site repository and a restore
from it is the open item.

**And the rotation is narrower than it looked.** Comparing index lists rather than trusting
`state: SUCCESS`: the newest `ta_daily_*` snapshot covers **8** indices, while the archive has
**15** — it omits `phy6_embed` (486,974 documents of embeddings, ~2 GB, and the only copy that
costs model inference to rebuild) and `phy6_queue_rule`. Restoring from the daily rotation would
silently cost the semantic index and every queue rule. Fixing the SLM policy is small and belongs
with the off-pool repository, not after it.

The handover lists this as open: the backup writes nd-json parts and nothing records what a
complete pack looks like, so a truncated pack still "validates".

- A manifest per backup: every part's byte count and sha256, written in the same pass and
  verified at write time.
- `deploy/ops/verify-restore.sh` reads the manifest, checks every part, and restores **one**
  video document into a scratch index for a field-by-field comparison.

**Proof.** Truncate one part by 64 bytes → the check fails and names the part; restore a single
document and diff every field against the live one; a pack with a part missing from the manifest
fails rather than passing quietly.

**Data risk.** Restores into a scratch index only. The drill must never write to `ta_video`.

## P5 — Budgets as tests

**Done in wave 2** (`b5e4c60d`) — six pages, 16,355 gzip bytes against an 18,000 budget, zero
scripts, exact Elasticsearch read counts pinned per page. Its first finding is filed above: the
queue pays for the whole `ta_config` document to render one switch.

The speed promise is currently a measurement, not a gate. Make it a test file:
`ui/tests/test_src/test_budgets.py`.

- Per page: gzip bytes under a ceiling, exactly one Elasticsearch request (spy), zero
  `<script>` tags, no template comment leaked.
- A ceiling that is raised in a commit is visible in the diff — which is the point: the budget
  can move, but only on purpose.

**Proof.** The file passes; adding a second query to `find` or doubling a page's bytes fails
with the page's name and both numbers; the numbers in the failure match what `curl | gzip -c |
wc -c` says about production.

**Data risk.** None.

## P6 — Collections, for the library this archive actually is

ARK2 is a curated offline reference library (PHY6 ops and homeschooling), not a YouTube mirror.
The shell has no concept of a course.

- A collection is a small file in the vault, not an index: `collections/<slug>.yaml` with an
  ordered list of video ids and a line of intent per entry.
- `GET /v2/collection/<slug>/` renders it as a syllabus: title, per-video duration and
  transcript availability, cue-linked outline, and a print stylesheet that produces something a
  person can work from on paper.

**Proof.** A five-video collection renders in the stated order with total runtime; a missing
video id is named as missing rather than skipped silently; print CSS produces one page per video
with the outline; the page issues one request per video's cues at most (no N+1 across the set —
batch the cue reads).

**Data risk.** None. It reads ids the operator chose; it may not import or download anything.

## P7 — One control plane, including the agents

Every shell route should be reachable from the companion MCP: a `routes.py` entry pointing at
the same HTTP path, one tool per read, and no tool that queries Elasticsearch directly. The rule
is already in the skill; the shell's new routes have not been added yet.

**Proof.** One tool call per route returns the same numbers as the equivalent `curl`; a tool
whose path 404s fails the smoke test; `grep -r "ElasticWrap" mcp/tools/` returns nothing.

**Data risk.** None, if the tools are reads. Any gated route exposed over MCP inherits the gate
and must still need a human-minted token.

## P8 — Make the shell the front door

`/` currently serves the 540 KB SPA and `/v2/` serves the shell. Invert it: `/` → shell,
`/classic/` → SPA, and measure what that buys on the same connection.

**Proof.** `/` returns the shell with 0 script tags and under 7 KB gzip; `/classic/` still
returns the SPA and its bundle; both switching links agree; a rollback is one route change and
is rehearsed.

**Data risk.** None.

## P9 — Upstream's own tracker, scored against us

Read 2026-11-29 from `tubearchivist/tubearchivist` (8,629 stars, 437 forks, 17 open issues and
PRs) with the GitHub API: every open item, the 100 most-reacted closed issues, the 100 most-
commented, the three open PRs, and title searches for `search`, `subtitle` and `transcript`.

This is a standing practice, not a one-off: re-read the tracker when a release lands, and add a
competitor sweep (Pinchflat, TubeSync, ytdl-sub and similar) the same way — their feature
requests are free requirements research, and the ones that need a second downloader are not
worth having.

Context, factually: #763 ("Project Freeze", 10 reactions, closed 2025-03-09) says the project is
on hold while the frontend is rewritten "however long it takes", and several asks are years old
(#189 and #265 opened in 2021, #590 in 2022). The gap is a rewrite that ate the maintainers'
attention, not indifference.

### Already answered by what we shipped

| upstream | the ask | where we stand |
|---|---|---|
| #423 (closed, 25 comments) | can't seek forward or back | ranged `/media/stream/` verified: `Range: bytes=0-1023` → **206**, `Content-Range: 0-1023/533253330`, plus `#t=` media fragments so a citation seeks with no script |
| #891 (closed 2025-03-27, 7 reactions) | add delete + ignore in the migrated UI | the gate previews, mints a 10-minute token, and audits each attempt — verified live: four attempts, four audit lines (`refused`, `refused`, `confirmed`, `done`) now naming the operator |
| #167 (closed) | when there are no videos, say so | every screen has an empty state with its own wording; `find` prints "Nothing in the archive matched" |
| #1058 (closed) | search results render in a font that works | the shell defines `--shell-font` explicitly after finding `--main-font` is a *colour*; a stylesheet test pins it. **Not** answered: #1012 (subtitle language codes mixed up in search examples) — that one is ours to check on `said`'s `?lang=` |
| #898 (closed) | keyboard controls broke | nothing to break: the shell ships zero `<script>` tags on every page measured |

### Answerable in an afternoon, and worth an afternoon

| upstream | the ask | what we do |
|---|---|---|
| #559 (closed 2023, 4 reactions) | sort by duration and filesize | both fields exist on `ta_video` (`player.duration`, `media_size`); add `sort=duration|size` to `library` and `find`, with the value shown — no new query shape |
| #658 (open, 5 comments) | exact searches | `said` already prefers a `phrase` rung and reports which rung answered; expose `?exact=1` in `find` and name the rung on `words` |
| #857 (open) | show scheduled task results | folded into P3: `/api/task/by-name/` rendered with each task's last outcome and age |
| #1096 (closed) | channel-scoped subtitle search | `said` already takes `?channel=`; surface it and link it from the channel page |
| #1224 (open) | corrupt or missing channel data | a robustness pass over the pages: every row renders with a fallback name, and a missing channel is named as missing rather than dropped (the library page already counts 38 channels with nothing kept) |

### Needs the batch gate first (P2), then it is small

| upstream | the ask | why it waits |
|---|---|---|
| #286 (13 reactions) / #1219 (open PR) | deleted videos must not come back; delete + delete-and-ignore on multi-select | P2a does the single-video version; the multi-select half is P2 applied to a frozen set |
| #743 (closed) | select videos from search results and apply an action | same mechanism, different entry point |
| #630 (7 reactions) | delete all channels with zero videos | destructive on `ta_channel`; measured today: 11,038 channels, 11,000 with at least one video — 38 candidates. Only after P3 exists |

### Maybe — outside the lane this fork is in

| upstream | the ask | why not now |
|---|---|---|
| #623 (13 comments) | audio mode and podcast RSS per channel | a download/encode feature plus a feed format; nothing to do with reading the archive |
| #306, #265 | quality presets; recheck for better quality later | download pipeline and yt-dlp scheduling; we would be maintaining a second downloader |
| #189 (8 reactions) | limits on how much of a channel to fetch | subscription UX in the SPA's lane, and it changes what gets downloaded — a data-growth decision, not a UI one |
| #1165, #1205/#864 | channel redirect IDs; 403 on download | yt-dlp behaviour and upstream extraction; we would be patching the tool's own bugs |
| #941 (36 comments) | Elasticsearch corrupted index | the durable answer is P4 (a backup whose completeness can be proven), not a UI page |
| #1223 (open PR) | swap the native player for VideoJS 10 | **deliberate divergence**: they add 200 KB of player to work around browser differences, we removed the dependency and kept media fragments. Both are defensible; ours is what makes 6.5 KB pages possible |
| #549 (27 comments) | make CSRF optional | no. A 27-comment convenience request is still a security regression |

## Order, size and why

| # | item | new code | why now | state |
|---|------|----------|---------|-------|
| P0 | wire the caption search | 1 view, 1 template, one `link` fix in the API | the thesis, and it is thin: `/api/said/` already answers with seconds | **shipped** `c0020545`; only the `player_link` decision left |
| P1 | resume, both halves | small + one additive route | turns the biggest list in the archive (238,327) into something usable, and it is the only item that needs a JS-free write |
| P2a | delete means delete-and-ignore | one action, two effects | stops the archive growing back; upstream's most-wanted open ask |
| P3 | read-only seatbelt + status | small | cheap insurance before the first batch writes anything, and it makes a silent scheduler visible | **shipped** `1fda9a1d`; worker heartbeat still open |
| P2 | batch curation | medium, highest risk | only after P3 exists |
| P9a | the afternoon wins | a `sort=` param, an `exact=` flag, a robustness pass | each one is a years-old upstream request that costs hours here | **shipped** `36706657` with P0's wave |
| P5 | budgets as tests | small | locks in the speed that made this UI worth building | **shipped** `b5e4c60d` |
| P4 | provable backup | medium | the archive's real safety net; independent of the UI |
| P6 | collections | medium | the reason the archive exists |
| P7 | MCP parity | mechanical | after the routes settle |
| P8 | shell as front door | one route | last, and only after P5 says it is fast |

## Not on the list, on purpose

- **Unlink deletes, ever.** Quarantine is the only removal.
- **Bulk delete by query.** Enumeration or nothing.
- **A JavaScript-driven screen in the shell.** The shell is the place that works when the bundle
  does not; a page that needs 540 KB to say what it means belongs in the SPA.
- **Infinite scroll and autoplay.** Both hide how much is left, which is the one thing an
  archive should never hide.
- **A rate or an ETA the system does not measure.** "Unknown" stays unknown.
