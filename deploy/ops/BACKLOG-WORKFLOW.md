# PHY6 Archivist Workflow v2 — deliberate acquisition

Status: **design / not implemented**
Supersedes the implicit flow documented in `download-flow.html`.

---

## 0. Findings that force the redesign (all verified against this tree)

| # | finding | evidence |
|---|---|---|
| F1 | The backlog is its own ES index, `ta_download` — not `ta_video` | `download/views.py:33` |
| F2 | Keyword search exists, but **title-only prefix**: `match_phrase_prefix` | `download/views.py:76-78` |
| F3 | Bulk actions are **filter-scoped only** — status/channel/vid_type/error. There is no id list, and `q` is never applied | `download/views.py:146-171`, `download/src/queue_interact.py:32-54` |
| F4 | ⇒ **The search box does not scope the bulk buttons.** Search "turbo", press "download now", and you nominate the *entire* pending set | F2 + F3 |
| F5 | Nomination already exists as an operation: `status: priority` → `status=pending, auto_start=true, message=null` | `queue_interact.py:56-61` |
| F6 | …and immediately fires `download_pending.delay(auto_only=True)` | `views.py:168-169` |
| F7 | `auto_only=True` ⇒ ES `must: auto_start == true`, so a sweep can only see nominations | `download/src/strategies/duration.py` `RareStrategy.get_next` (+6 more strategies) |
| F8 | Downloading one video **writes a channel document** and may fetch channel metadata | `video/src/index.py:285-289` (`build_json(upload=True)`) |
| F9 | No RSS/feed code exists anywhere in the backend | `grep -rn 'videos.xml\|feedparser'` → 0 |
| F10 | Post-process sweeps playlists + touched channels after every run, unconditionally | `yt_dlp_handler.py:157, 418-493` |

F4 is a live footgun, not a design gap: the UI implies scope it does not have. P0 removes it.

---

## 1. Doctrine

> **Prospect quietly → Curate offline → Nominate explicitly → Acquire once → Verify.**

One hard rule: *no stage may issue a network request that the stage before it did not authorize.*
Every request is either (a) triggered by a person, or (b) inside a declared budget.

The archivist's asset is not the video — it's the **manifest**. What you chose, when, and why.

---

## 2. Stage 0 — Quiet prospect (new capability)

The backlog can only be curated if it exists without crawling channels. Sources, cheapest first:

| source | request cost | what it writes |
|---|---|---|
| RSS `feeds/videos.xml?channel_id=<id>` | **1** request, ~15 recent items | candidate doc only |
| manual URL pasted | 1 `yt-dlp -J` | candidate doc |
| playlist URL, flat | 1 per results page | candidate docs |
| YouTube search page | opt-in, 1 | candidate docs |

**Never writes** `ta_channel`, `ta_playlist`, `ta_video`. A channel is a *label* on a candidate, not a resident entity.

Storage: new index `ta_candidate` (keeps `ta_download`'s meaning intact), fields:

```
youtube_id, title, channel_id, channel_name, published, duration_s?, views?,
source (rss|url|playlist|search), discovered_at, status (new|nominated|ignored|acquired),
nominated_at, nominated_by, batch_id, reason, priority_rank
```

Cost control: `prospect.max_requests_per_hour`, jitter 30–180 s, no beat row. Manual, or a windowed schedule you opt into.

---

## 3. Stage 1 — Curate (the Backlog page)

- **Search**: `multi_match` over `title^3, channel_name^2, description, tags`, `operator=and`, `fuzziness=AUTO`; `q_mode=phrase|query_string` for exact/boolean.
- **Facets**: channel, duration bucket, published age, source, status, has-captions.
- **Saved searches**: named ES clause, one click to re-run. ("turbo diesel", "machine learning lecture", …)
- **Selection**: row checkboxes + *select all N matching the current query* (not just the visible page).
- **Every bulk action carries either an explicit `ids` list or an explicit `q`.** Never an implicit "everything". The confirm dialog states the count and the scope in words.

---

## 4. Stage 2 — Nominate (the manifest)

```http
PATCH /api/download/
{"status": "priority", "ids": ["abc123", "def456"], "batch_id": "2026-11-turbo", "reason": "engine research"}
```

Persisted per doc: `nominated_at`, `nominated_by`, `batch_id`, `reason`, `priority_rank`.
The nomination is the audit ledger — *why* you grabbed something survives forever, which is the whole point of an archive.

**No auto-fire.** `download_pending` is started explicitly (or by a scheduled acquisition window) and only ever sees `auto_start=true` docs (F7).

---

## 5. Stage 3 — Acquire (gated)

- concurrency **1**; per-item network budget; jitter between items.
- `index_channel: false` (default) — the video doc keeps `{channel_id, channel_name}` but **no channel document is built or uploaded** (fixes F8).
- comments **off**, embed_metadata **off** by default (both are network/CPU per video).
- post-process reduced to: move file → sidecar → ES video doc. **No playlist refresh, no channel scan** (fixes F10).
- **Never-touch list**: channel ids no sweep may ever contact — enforced in `update_subscribed` and in post-process.

---

## 6. Stage 4 — Verify

Reconcile the manifest against reality: every nominated id ends in `ta_video` or in a failure report with a reason. Counts must match exactly. A nomination that silently evaporates is a bug, not a rounding error.

---

## 7. Kill switches ("fly under the radar")

| switch | default | effect |
|---|---|---|
| `subscriptions.scan_mode` | `off` | `off \| rss \| full` — full requires explicit invocation |
| beat rows for `update_subscribed` / `download_pending` | none (already true) | nothing scans on a timer |
| `downloads.postprocess.refresh_playlists` | `false` | no sweep after a run |
| `downloads.postprocess.comments` / `.embed_metadata` | `false` | no per-video extras |
| `downloads.index_channel` | `false` | no channel writes |
| `prospect.max_requests_per_hour` + jitter | set | bounded request rate |
| never-touch list | — | hard skip, all paths |

---

## 8. Phased build

| phase | scope | effort | risk |
|---|---|---|---|
| **P0** | `ids` + `q` for PATCH/DELETE; frontend confirm showing count/scope | 0.5 d | none — pure widening of an existing filter |
| **P1** | `multi_match` search, facets, select-all-N, saved searches | 1 d | low |
| **P2** | RSS prospector + `ta_candidate` + dedupe vs `ta_video`/`ta_download` | 1.5 d | low, new code path |
| **P3** | acquisition gate: budget, jitter, `index_channel=false`, post-process trim, never-touch | 1 d | medium — touches the download path |
| **P4** | manifest reconcile report | 0.5 d | none |

---

## 9. Acceptance tests

1. Search `turbo` → nominate 7 of 40 results → **exactly those 7** download; `ta_video` grows by 7; no other pending doc changes status.
2. `update_subscribed` never runs unprompted; access log shows no channel-tab requests outside the declared budget.
3. One nominated video creates **zero** `ta_channel` documents.
4. Stopping mid-acquisition leaves the archive intact and the manifest resumable; no post-process sweep runs.
5. `ta_download` count after a full curate cycle = discovered − acquired − ignored, exactly.
