# The arc: what this archive becomes next

Written 2026-11-29, after wave 2 shipped (`6c4fecde`, 1201 tests) and the known-good anchor was
named at every layer. This is the long view: seven tracks, **MECE** — no package appears in two
tracks, and between them they cover what a reading archive needs. Each package carries a proof
(a stranger can check it) and a blast radius (what it can break).

The one-line thesis does not change: **"what was said, and in which second"**, served in
kilobytes, without JavaScript.

---

## Track map

| track | question it answers | can it write to the archive? |
|---|---|---|
| **T1 READ** | can I find and hold what was said? | no |
| **T2 CURATE** | can I remove or reorganise it, safely and reversibly? | **yes**, behind the gate |
| **T3 TRUST** | is what the archive claims still true, and can I get it back? | no |
| **T4 OPERATE** | is the interface worth using every day? | one additive write (resume) |
| **T5 HARDEN** | what happens when someone gets in? | no (it changes the shape, not the data) |
| **T6 BUILD** | can we keep shipping it without regressions? | no |
| **T7 SCALE** | does it still answer in a second at 250,000 videos? | no |

Why this partition: **READ** is the product, **CURATE** is the only track that destroys anything
and therefore the only one that needs its own gate, **TRUST** is what makes the archive credible
enough to curate, **OPERATE** is the daily surface, and HARDEN/BUILD/SCALE are the three ways it
stops working (attacked, drifting, or too slow). Anything that does not fit one of those seven is
not a project, it is an errand.

---

## T1 — READ: getting to the words

| pkg | what | proof | risk |
|---|---|---|---|
| **T1a** | within-video search: `/v2/video/<id>/?q=…` highlights and jumps to matching cues, reusing the cue map the words page already reads | a phrase present in 5 cues of one video returns 5 anchored jumps; the page stays under its budget in `test_budgets.py` | none, read-only |
| **T1b** | hybrid ranking: phrase hits re-ordered by `phy6_embed` similarity, with the rung still named | a fixed 20-query set where hybrid puts the human-chosen answer in the top 3 more often than the current order does; the number is recorded in the test | none; quality change |
| **T1c** | saved searches: a query is stored and its result count is checked on a schedule; "the archive learned a new thing that says X" | saving a phrase then simulating a new video's cues changes the stored count from N to N+1, and only then does the notice appear | additive write to sqlite; gated |
| **T1d** | transcript export: VTT / SRT / TXT / print, per video and per collection | the exported VTT re-parses through `docs/captions` rules and carries every cue the page showed — same count, same timings | none |
| **T1e** | collections: ordered sets with total runtime, print CSS one video per page, missing ids named not dropped | a 5-video collection prints 5 pages with correct timings; deleting one of the ids leaves 4 rows and one named gap | additive; ordering is a write |
| **T1f** | feed out: Atom per channel and archive-wide ("what's new here"), which is TubeSync's #73 read in reverse | a reader app fetches `/v2/feed/<channel>.xml`, validates against the Atom schema, and the newest entry's timestamp equals the newest `date_downloaded` | none |

**Order inside the track:** T1a → T1d → T1f → T1e → T1c → T1b. The first three are pure reading of
things already indexed; collections introduce the only new data model; hybrid ranking is last
because it needs a labelled query set to be honest about.

## T2 — CURATE: the only track that destroys

Nothing here starts until `TA_UI_READ_ONLY` (shipped) and the **undo journal** exist.

| pkg | what | proof | risk |
|---|---|---|---|
| **T2e** | undo journal: every sanctioned write records what it changed and how to reverse it, in one append-only file the operator can read | a delete writes a line naming path, id, previous queue status; replaying the line restores both; a dry-run replay reports the same N | new file; the journal must never be the only copy of a fact |
| **T2a** | delete means delete-and-ignore (TA #286 13▲, #891, #1219): one action does both, so a channel refresh does not resurrect it | media ends `.deleted`, doc gone, `ta_download` row `ignore-force`, next channel refresh re-queues nothing; partial success is named, not rolled back | **media + index**; the highest-risk package in the arc |
| **T2b** | batch curation over a frozen set: preview enumerates exactly the ids, confirm changes exactly those | preview lists N ids; after confirm exactly N changed and every other document is byte-identical; a row added between preview and confirm is untouched | **index**; requires T2e and the seatbelt |
| **T2c** | zero-video channels (TA #630): 38 candidates measured on 2026-11-29 | the preview names 38, the action removes 38 channel docs and touches no video doc | index only, no media |
| **T2d** | quarantine repair: restore a scarred file, verify by hash, and record the round trip | a scarred file restored from `…/quarantine` hashes equal to the pre-scar manifest entry | media; uses the existing rename, never `rm` |

## T3 — TRUST: is it still true, and can I get it back

| pkg | what | proof | risk |
|---|---|---|---|
| **T3a** | missing-media report: documents whose media file is not on disk (Pinchflat #805 read as a diagnosis rather than a download policy) | the count from the report equals a filesystem walk of the same ids; a deliberately moved file appears exactly once and is named | none; a full walk is I/O — bound it and say what was sampled |
| **T3b** | gone-from-source: videos a channel refresh can no longer see (TubeSync #431) | a refresh that loses 3 videos names 3, and does not mark them deleted | none; must never conflate "not seen" with "removed" |
| **T3c** | index integrity: counts vs the archive's own baseline, shard health, mapping drift against the template | `ta_video` count matches the last known-good anchor's count unless the difference is explained by a named import; a field removed from the template is reported, not silently dropped | none; read-only |
| **T3d** | backup that survives a disk (P4): an off-pool snapshot repository, an SLM policy naming all 15 indices, and the restore drill as a test | a snapshot lands on a different pool; a restore into a scratch index matches live counts; `phy6_embed` and `phy6_queue_rule` are in the snapshot's index list | disk space; the drill must never target `ta_video` |
| **T3e** | status extensions: worker heartbeat (not just task results), ES indexing lag, task duration trend | stopping the worker makes the console say so within one interval, with the intervention named | none |

## T4 — OPERATE: the daily surface

| pkg | what | proof | risk |
|---|---|---|---|
| **T4a** | resume, both halves (P1): the shell reads the stored position; a JS-free write records one | the shell's POST agrees with `/api/video/<id>/progress/`; the video leads `/v2/continue/`; the link lands on that second; an expired key returns the row without an error | additive write (redis); first JS-free mutation, so policy must name it |
| **T4b** | preferences: page size, default sort, theme — one cookie, no account, no JS | changing page size on `find` survives a navigation and is honoured by the server; a garbage cookie falls back to the default rather than erroring | none |
| **T4c** | keyboard & accessibility: skip link, visible focus, `aria-current` on nav, table captions, reduced-motion | axe-core reports zero violations on all seven screens; tab order reaches every control in reading order | none |
| **T4d** | front door (P8): `/` is the shell, `/classic/` the SPA, rollback rehearsed | `/` is under 7 KB with zero scripts; `/classic/` still serves the SPA; flipping back is one line and is written down | routing; the SPA must keep working for anyone mid-task |
| **T4e** | MCP parity (P7): one tool per route, no direct Elasticsearch in `mcp/` | each tool returns the same numbers as its curl; `grep ElasticWrap mcp/tools/` is empty | none |

## T5 — HARDEN: what happens when someone gets in

Measured on 2026-11-29, not assumed:

| fact | value | why it matters |
|---|---|---|
| Django / Python / DRF | **6.0.9 / 3.14.9 / 3.18.3** | already current majors — the versions are not the exposure |
| Elasticsearch / Redis / yt-dlp | **9.5.5 / redis-stack latest / 2026.11.23** | yt-dlp is six days old; nothing here is stale |
| React / Vite / TS | **19.2.4 / 8 / 6** | also current |
| process identity | `uid=0(root)` in web **and** worker | an RCE gets root, with `/youtube` mounted read-write |
| capabilities / security opts | `cap_drop=[]`, no `no-new-privileges`, no seccomp profile | the default container attack surface, unchanged |
| published ports | only `:8000` via the VPN container; ES and Redis are internal-only | the good news, and the thing to keep asserted |
| **Redis auth** | **none** (`AUTH called without any password configured`) | Redis is the Celery broker: whoever reaches it can enqueue any registered task. One container hop away, and a task is arbitrary Python |
| Celery serialization | defaults (JSON), not stated in code | the classic broker RCE is a pickle-enabled queue; make the "no" explicit |
| `SECRET_KEY` | `TA_SECRET_KEY` or a hash of the admin password | predictable signing key = forged session = staff = destructive routes |

| pkg | what | proof | risk |
|---|---|---|---|
| **T5a** | non-root: `user: 1000:1000`, `cap_drop: [ALL]`, `no-new-privileges`, read-only rootfs with tmpfs for the few writable paths | `docker exec … id` is not root; the archive still ingests, plays and transcodes; a write to `/` fails | **ownership of `/youtube` and `/cache`** — this is the package most likely to need a permission migration, and it must be rehearsed on a copy |
| **T5b** | broker hardening: redis `requirepass`, `accept_content=["json"]`, `task_serializer="json"`, task-name allowlist, visibility timeout | an unauthenticated `redis-cli` is refused; a task not in the allowlist is refused by name; a malformed message is rejected, not executed | a deploy that touches the broker while downloads run |
| **T5c** | secrets: `TA_SECRET_KEY` mandatory (no password-derived fallback), rotation documented, sessions invalidated deliberately | starting without the variable refuses to boot with a sentence naming it; rotating it invalidates existing sessions once, on purpose | forces a change to every deployment; must ship with the docs |
| **T5d** | dependency discipline: lock the tree (`pip freeze` with hashes or a lock file), `npm ci` + `npm audit`, a scheduled audit job | a fresh install from the lock reproduces the exact versions in the image; an advisory with a fix fails the audit job | none; the lock is the boring kind of work |
| **T5e** | yt-dlp isolation: the extractor never runs in the web process, runs shell-free with a URL allowlist, and has wall-clock and size caps | a request naming a non-YouTube host is refused before `yt-dlp` starts; a hung extractor is killed at the cap and the queue row records why | download pipeline; test with a fake extractor, not a real one |
| **T5f** | exposure audit as a test: only `:8000` published, ES/Redis unreachable from the LAN, no container privileged | the test reads `docker ps`/`inspect` and fails when a port appears or a container gains a capability | none |

## T6 — BUILD: keeping it shippable

| pkg | what | proof | risk |
|---|---|---|---|
| **T6a** | upgrade discipline: pinned versions, one bump per window, changelog line per bump, CI matrix | a bump PR runs the full suite and names the versions before/after; nothing lands unpinned | none |
| **T6b** | test ratchet per track: each track names its minimum test count, and the total may not fall | `1201` today; the count is printed by the gate and reviewed like a diff | none |
| **T6c** | release process: `known-good/<date>-<wave>` tag, changelog, `TA_VERSION` bump with the `TA_MIG_SKIP_*` guard | the tag message carries the suite count and the live checks; the version bump is proven to keep the migration skip working | a version bump changes an identifier the migrations read |
| **T6d** | docs that are tests: each claim in `RECOVERY.md`/`NEXT-STEPS.md` is executed by a script or removed | `docs/check-docs.sh` fails when a documented route 404s or a documented file is gone | none |
| **T6e** | handover automation: generate the `.handover` state block from deploy history + suite output | regenerating the block twice produces identical text | none |

## T7 — SCALE: still one second at 250,000

| pkg | what | proof | risk |
|---|---|---|---|
| **T7a** | the queue's third read: `auto_download_enabled` constructs `AppConfig` and pulls the whole `ta_config` document to render one switch | `test_budgets.py` expects **2** reads on `/v2/queue/` instead of 3, and the page still shows the switch's true state | none; cache the flag in redis with a short TTL, fail open |
| **T7b** | deep pagination: `search_after`/PIT beyond the 10,000-hit window, and the reindex flow (TA #915) that makes a mapping change survivable | page 500 of a size-ordered list returns 50 rows and the same row as an independent PIT walk; a reindex of one index is reversible | index; PITs expire and must be closed |
| **T7c** | index lifecycle: ILM for the log indices, template-drift check, and a documented `_reindex` for each index | a mapping change proposed by the template is reported before it is applied | index; the `removed_fields` fence already covers the worst case |
| **T7d** | embeddings refresh: `phy6_embed` is 486,974 documents; a model change needs a plan, not a `_delete_by_query` | a re-embed of one channel changes only that channel's documents, and a query returns the same top hits before/after | compute time; never a bulk delete |
| **T7e** | measured latency: p50/p95 for `/v2/words/` and `/v2/find/` at the real index size, recorded per release | the numbers are in the release note; a regression beyond 20% fails the release | none |

## Measured leftovers, named honestly (2026-11-29)

Three old features measured this week. None of them is a new project; each is recorded so the
next reader does not have to re-derive it.

**The upstream `/api/video/<id>/similar/` endpoint is live and unused by the shell.** Its exact
query (`video/views.py`, `VideoSimilarView`): a `more_like_this` over `ta_video`, `size: 6`,
fields `["tags", "title"]`, `like: {"_id": video_id}`, `min_term_freq: 1`,
`max_query_terms: 25`. It is title/tags keyword relevance, not embedding similarity. The old SPA
still calls it (the old video page's "similar videos" grid); the `/v2/` shell does not — T1b's hybrid
ranking would be the replacement when it ships, but today nothing in the reading surface reads
this route.

**The word2vec download strategies are selectable and were not loadable.** The 25 topic
strategies (`download/src/strategies/keyword.py`, `topics.py`) need gensim plus the ~1.6 GB
`word2vec-google-news-300` vectors. Neither is in `requirements.txt` and no Dockerfile stage
bakes the model, so in the shipped image selecting one raised `ModuleNotFoundError` on the first
download. Fixed 2026-11-29 by a capability probe, not a deletion: `Strategy.available()`
returns `(ready, reason)` with no imports beyond a `gensim` try, the settings picker marks an
unavailable strategy `[unavailable] <desc>: <reason>`, and a stored `dl_order` naming one falls
back to upstream FIFO with the reason logged. The strategy stays in the tree for the day a
modern model is chosen; re-enabling is then an install + cache decision, not new code.

**`phy6_embed` holds 486,974 documents against 238,456 in `ta_video` — 2.04×.** Every embed
document is `kind="title"`, 1024 dims, cosine, HNSW+BBQ, ~2 GB. If the embedder had run once per
video the counts would match; the ratio may be harmless (shorts/streams embedded from a
different source document) or a duplicate-embedding bug (each title written twice). Nobody has
checked, so it stays an open question with a read-only answer path:
`deploy/ops/embed-coverage.sh` counts both indices and the distinct `youtube_id` cardinality
per `kind` without writing anything. Until that ratio is explained to 1.0×, **T7d's
"re-embed one channel" drill should assume the index over-counts and that a naive re-embed
doubles the surplus.**

---

## What the competitor sweep actually left us

Read 2026-11-29 across TubeSync, Pinchflat and ArchiveBox (open issues, most-reacted first), plus
the TubeArchivist tracker already scored in `docs/NEXT-STEPS.md`. Only the in-lane items survive.

| source | ask | verdict |
|---|---|---|
| TubeSync #431 (6▲) | **track deleted videos** upstream | **T3b** — our version is a diagnosis ("gone from source"), not a download policy |
| TubeSync #73 (4▲) | use RSS to find new media | **T1f** — inverted: we publish the feed, readers consume it |
| TubeSync #363 (16▲) | default options for new sources | **T4b** — preferences, cookie-based, no account |
| TubeSync #457 (4▲) | dark mode | **T4b** — a CSS variable set and a cookie, not a theme system |
| TubeSync #192, #44 | regex filenames, bulk add | out — downloader/layout work this fork does not do |
| Pinchflat #805 (12▲) | don't re-download when deleted externally | **T3a** — we report the missing file instead of re-fetching it |
| Pinchflat #732 (5▲) | reverse/custom ordering | **T1e** — collections carry an explicit order |
| Pinchflat #435 (9▲) | an API to interact with the service | **T4e** — parity already partly exists; the work is making every route reachable |
| Pinchflat #648 (17▲), #408, #139 | members-only filter, move files per template | out — growth policy and library layout |
| Pinchflat #790 (7▲) | external DB for metadata | **already answered** — that is what Elasticsearch is here |
| ArchiveBox #578 (6▲) | schedule archival from the UI | **partly** — the queue switch exists; a "refresh now" is T2-adjacent and gated |
| ArchiveBox #50, #160, #211, #249, #345, #1319, #1485 | P2P archiving, WARC import, ad-blocking, SOCKS, Twitter, alt-frontend rewrite, TLSNotary | out — a different product wearing similar words |
| TA #286/#891/#1219 | delete must also ignore | **T2a** |
| TA #630 | channels with zero videos | **T2c** |
| TA #915 | reindex flow | **T7b** |
| TA #678 | comments as paginated documents | **T1e**-adjacent; low value at 111,438 comment docs — kept as a maybe |
| TA #1224 | corrupt/missing channel data | **T3a/T3c** |
| TA #857/#967 | show scheduled task results | **done** (`/v2/status/`) |
| TA #658, #559 | exact search, sort by duration/size | **done** (wave 2) |
| TA #549 (27 comments) | make CSRF optional | **refused** — a 27-comment convenience request is still a security regression |
| TA #1223 | swap to VideoJS 10 | **refused** — that is 200 KB and a dependency we do not need; our pages are 6.5 KB |

**The pattern in the sweep:** every competitor is a *downloader* fighting about download policy
(members-only, re-download, file layout). None of them treats the archive as something to *read*.
That is why so little of their backlog transfers: the items that do are the ones about **what the
archive knows about itself** (missing media, gone from source, ordering, export), and those are T3
and T1.

---

## The framework question, answered with numbers

**We are already on current majors**: Django 6.0.9, Python 3.14.9, DRF 3.18.3, Celery 5.7,
redis-py 8.2, Elasticsearch 9.5.5, yt-dlp 2026.11.23 (six days old), React 19.2.4, Vite 8,
TypeScript 6. Upgrading further is not available — there is no newer Django 6 to move to.

So "upgrade for RCE" is the wrong lever, and the honest answer is: **the RCE risk here is
deployment shape, not library age.** Concretely, from the measurement above:

1. **Root in a container that mounts the archive read-write.** Any code execution — a bad
   template, a compromised dependency, a bug in the extractor — is root with write access to the
   files. `T5a` is the single highest-value security item in this entire arc, and it is
   configuration, not a rewrite.
2. **A passwordless Redis that is the Celery broker.** Internal-only today (no published port),
   which is why it is not urgent — but "one container away" is not a security boundary if the
   other container runs as root. `T5b`.
3. **A signing key derived from the admin password** when `TA_SECRET_KEY` is unset. Forged
   session → staff → the destructive routes. `T5c`.
4. **The extractor parses hostile data in the web process.** yt-dlp's job is to parse
   remote-controlled formats and filenames; running it inside the privileged process is where a
   parser bug becomes an app compromise. `T5e`.

What we deliberately do **not** do: chase a SPA framework rewrite, adopt a third-party player, or
add a WAF in front of an interface whose total payload is 16 KB. Those are expensive ways to feel
safer without changing the blast radius.

---

## The UI interaction pass (T4b/T4c and your list)

The shell has seven screens and they were built to a doctrine, not to taste — which means taste is
now the missing input. Bring the tweaks as a list and they go in as one package per screen:

> *screen* → what I do → what I expect → why it annoys me now

Two candidates I would put on the list myself, both from using the thing:

- **`/v2/words/` has no "next moment" affordance.** Twenty moments in one video means twenty
  page loads to read twenty citations. A per-video grouping with "3 moments in this video" would
  cut that to one.
- **`/v2/library/` rows do not carry the channel's own count into the words screen.** "Search
  this channel's words" is the single most useful link the archive could offer and it is not
  there.

`ui-usability-and-redesign` is the skill for this: measure the current screen first (DOM weight,
tab order, what the eye hits first), then rank the tweaks by what they cost versus what they fix,
then spec them. I will not redesign on vibes.

---

## Deferred on purpose: transcription in the browser (WASM / WebGPU)

Asked 2026-11-29, answered with arithmetic so it can be closed rather than re-argued.

**"No JavaScript" also means no WebAssembly**, and not as a style preference:
`WebAssembly.instantiate()` is a JavaScript API, so every WASM module is a `<script>` tag wearing
a hat. The shell's promise is zero script, and its budget test counts `<script` occurrences —
which means an inline handler or a WASM loader would break the rule *silently* and pass the gate.
Where WASM would be legitimate is a surface that is explicitly not the reading shell: an opt-in
"help transcribe" page, or the classic SPA.

**The idea:** farm ASR out to the viewer's WebGPU while they watch, and store the result.

What decides it is the backlog against the throughput. The archive is **31,357 videos with no
caption track**. Browser models that fit a download and a page (whisper tiny/base, tens to a few
hundred MB) run at roughly 2–5× realtime on a good discrete GPU and far worse on integrated or
CPU fallback — so a viewer *pays* time to do what the server pipeline does an order of magnitude
faster at higher quality. For one user at a keyboard the browser is strictly worse.

The objections that would block it even if it were fast:

1. **A client is an untrusted writer.** Cues arriving from a browser go into the index that the
   entire product cites. Every transcript would need provenance (`client:webgpu:<model>@<version>`)
   and a lower trust tier in search, or one hostile visitor can poison "the archive says X".
2. **Non-determinism.** Two devices, two models, two transcripts. "What was said, and in which
   second" stops being a fact about the archive and becomes a fact about the reader's hardware.
3. **WebGPU is the shakier half**, not WASM: Chrome/Edge shipped, Safari 26 shipped, Firefox
   partial, mobile falls back to CPU where the model is unusable.

**Verdict: back-burnered, with a trigger.** The trigger is capacity, not corpus: if the transcript
backlog outlives what the server can drain, an opt-in page that transcribes while you watch is
free compute that also keeps audio on-device — and it would ship as its own page with its own
provenance column, never inside this shell. Estimated 2–4 weeks for a version worth trusting.

## Sequence: blast radius first, then value

| horizon | packages | why this order |
|---|---|---|
| **H0 — read-only wins** (no gate, no risk) | T1a, T1d, T3a, T3b, T7a, T4b, T4c | each touches nothing that can be lost; they also produce the numbers the later tracks need |
| **H1 — make a compromise cheap** | T5a, T5b, T5c, T5f, T3d | hardening is cheap now and expensive after a `T2` mistake; the backup made off-pool is what makes H2 survivable |
| **H2 — the writes** | T2e → T2a → T2c → T2b, T4a | the journal and the seatbelt before the first destructive batch; resume is additive but belongs with the write machinery |
| **H3 — the long tail** | T1e, T1f, T1c, T1b, T4d, T4e, T7b, T7c, T7d, T7e | quality, reach and scale — worth doing, not worth doing first |

**Explicitly not sequenced:** nothing in T2 starts before T2e and T3d. A destructive action with no
undo journal and no off-pool backup is how an archive becomes a story about a backup.

---

## What this arc refuses

Stated so it cannot be smuggled in later:

- `_delete_by_query` (enumerate ids; every write names its targets)
- `unlink` of a media file (quarantine rename, then a documented removal)
- a JavaScript-driven screen in this shell, autoplay, infinite scroll
- any rate, ETA or percentage the system does not measure
- a second implementation of "ignore" or "delete" for a new UI
- enabling pickle on the broker, or CSRF-optional routes
- importing a third-party frontend framework to fix an interaction tweak
