# What comes next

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

## P0 — Search inside the words

`GET /v2/words/?q=…` — search the captions themselves, archive-wide, and print results as
**(video, second, the line that was said)**. This is the product thesis; today the shell can
search one transcript it has already opened, which is the difference between a library and a
list.

**The corpus already exists, so this needs no new indexing and no write to the archive.**
Measured 2026-11-29 on the live cluster:

- index `ta_subtitle`: **10,978,793** cue documents;
- per cue: `subtitle_line` (`text` — the words), `subtitle_start` / `subtitle_end` (`text`
  clocks), `cue_starts` / `cue_offsets` (`long`), `youtube_id` (`keyword`), `subtitle_lang`,
  `subtitle_source`, `subtitle_channel`, `subtitle_index`;
- `ta_video` does **not** hold cue text (`captions_cue_mapped` records only that a mapping pass
  ran: `at`, `chunks`, `skipped`, `state`), which is why search has to ask `ta_subtitle`.

What to build:

- `ui/src/words.py`: one query builder — `multi_match` over `subtitle_line` with
  `operator: and`, exactly like `find` and never `query_string`; collate to `youtube_id`
  client-side or with a `terms` agg on the id field; page size fixed, 10k window stated.
- One follow-up read against `ta_video` for the titles and channel names of the ids returned —
  **one** request for the whole page, never one per hit.
- Results link to `/v2/video/<id>/?t=<second>` so a hit becomes a citation in one click.
- The page says which languages it searched, and that a video with no captions cannot appear —
  the honest boundary of any word search in this archive (31,615 videos without a track).

**Proof.** A phrase with a known single source returns exactly that video and its second, and
the count equals a direct `_count` on the same query; the linked page opens at that second with
the cue marked; a nonsense phrase returns the empty-state wording with a zero count rather than
a blank table; the page issues exactly two Elasticsearch requests (subtitle search + the video
lookup for the ids on that page) and stays under 20 KB gzip; zero `<script>` tags.

**Data risk.** Reads only. It may not create an index, a pipeline or a mapping — a search that
needs a write is a search that will one day need a reindex.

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

## P3 — A read-only seatbelt

`TA_UI_READ_ONLY=1` in the environment: every route in `GATED_NON_SAFE` refuses with a 503 that
names the flag, the shell still renders everything, and each refusal writes an audit line. Plus
`GET /v2/status/` — ES health, the three index counts, the queue depth, the worker's last
heartbeat, and whether read-only is on.

**Proof.** Set the flag, restart the web tier, then: the four gated routes answer 503 with the
flag's name; `ta_download/_count` and `ta_video/_count` are unchanged across 20 attempts; every
page still answers 200; the audit shows one `refused` line per attempt with the operator's name.
Unset the flag and the preview answers 200 again.

**Data risk.** It exists to remove risk. The failure mode to avoid is a flag that silently does
nothing — so the proof is an attempted write, not a rendered banner.

## P4 — A backup whose completeness can be proved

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

## Order, size and why

| # | item | new code | why now |
|---|------|----------|---------|
| P0 | search the words | ~1 module, 1 view, 1 template | the thesis, and it makes every other screen a place you arrive from a quotation |
| P1 | resume, both halves | small + one additive route | turns the biggest list in the archive (238,327) into something usable, and it is the only item that needs a JS-free write |
| P3 | read-only seatbelt | small | cheap insurance before the first batch writes anything |
| P2 | batch curation | medium, highest risk | only after P3 exists |
| P5 | budgets as tests | small | locks in the speed that made this UI worth building |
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
