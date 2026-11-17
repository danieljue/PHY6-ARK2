# FORK.md — what this fork changes, and why it must survive rebases

`phy6-archive` is a fork of TubeArchivist, tracking upstream **v0.6.0** on branch `upgrade/v0.6.0`.
Five behavioural changes exist on top of upstream. Each one was made for a measured reason and each one
**breaks silently** if a merge drops it — the archive keeps working, just worse, which is the dangerous
kind of regression.

Operational documentation (access, rebuild, debugging) lives in the vault at
`(private ops notes)\` — start with `00 — Agent Briefing`.

## 1. One YouTube extraction per video

**Files:** `backend/download/src/yt_dlp_base.py`, `backend/download/src/yt_dlp_handler.py`,
`backend/video/src/index.py`

`download()` returns `(ok, info)` where `info` is the result of `extract_info(url, download=True)`.
That info dict is handed to indexing as `build_json(..., from_download=True)` /
`index_new_video(..., youtube_meta=...)`, so the full player/channel metadata from the download call is
reused instead of being fetched a second time.

**Why:** upstream calls the player API again during indexing. On a 237k-video library that is a doubled
request rate for zero new data, and it is exactly the pattern that gets an IP rate-limited.

**Upstream's `youtube_meta_overwrite` is not equivalent** — it overwrites fields but still performs the
second fetch first.

**Regression signature:** two `get metadata from youtube` log lines per video (one before
`Downloading video`, one after). Correct signature: one before, and `get metadata from es` after.

**Safety net:** the reuse path is wrapped in `try/except` with a fallback to re-extraction, so a broken
info dict degrades to upstream behaviour rather than losing the video.

## 2. Escalating inter-download throttle (`Evader`)

**Files:** `backend/download/src/evasion.py`, wired in `yt_dlp_handler.py`

`Evader` starts at `base_sleep_time=10` and grows with consecutive failures
(`penalty_time()` → 13 s at zero failures, 26 s after four `recent_failure()` calls), decaying on
success. `VideoDownloader` holds both `evader` and `_evade`.

**Why:** uniform fixed sleeps are both too slow on a healthy run and too fast when YouTube starts
pushing back. The failure signal already exists in the download loop; this uses it.

**Regression signature:** back-to-back downloads with no gap, or a constant gap regardless of failures.

## 3. Schedule jitter for beat-dispatched tasks

**File:** `backend/task/tasks.py` — `BaseTask._jitter_start(default_window=1800)`

Returns 0 unless `self.request.get("periodic_task_name")` is set (django-celery-beat stamps it at
`schedulers.py:89`), otherwise sleeps `random.randint(0, window)` with the window from
`downloads.schedule_jitter_seconds`.

Applied to `update_subscribed`, `download_pending`, `check_reindex`, `thumbnail_check`.

**Why:** fixed clock edges make the archive's traffic trivially fingerprintable, and every sweep hits
YouTube at the same second every day.

**Contract that must not break:** manual and UI-triggered runs must stay instant (they carry no
`periodic_task_name`). Verified: periodic draws `[2,2,2,0,0,0]`, manual draws `[0,0,0,0,0,0]`.

## 4. Sidecars written at download time

**Files:** `backend/common/src/sidecar.py` (single serializer), hooked in `yt_dlp_handler.py` after
`move_to_archive()`

Writes `<video_id>.info.json` next to the media for every new download, using the same serializer as the
bulk exporter.

**Why:** a sidecar is the only durable record of what YouTube said at the moment of download; API
responses change and videos disappear. Deriving them later is guesswork.

## 5. Celery hardening

**File:** `backend/task/celery.py`

`visibility_timeout=50400` (14 h), `acks_late=True`, `reject_on_worker_lost=True`, `prefetch=1`,
soft/hard limits 11 h / 12 h, `result_expires=3600`; worker launched with
`--concurrency 4 --max-tasks-per-child 5 --max-memory-per-child 150000`.

**Why:** long downloads must not be re-delivered while running (hence the generous visibility timeout),
and must be requeued if a worker dies rather than lost (hence `acks_late`).

**Where it must live:** these settings belong in `celery.py`. `config_from_object()` applies the
`REDIS_NAME_SPACE` (`ta:`) prefix, so equivalent `CELERY_*` entries in Django settings are **silently
ignored** — a configuration that looks correct and does nothing.

## 6. Durable log file and in-UI log viewer

**Files:** `backend/common/logs.py` (handler, filter, tail, page), `backend/config/settings.py`
(LOGGING), `backend/task/celery.py` (`after_setup_logger` signal), `backend/common/views.py`
(`LogTailView`), `backend/common/urls.py` + `backend/config/urls.py` (routes).

Writes app and worker logs to `/cache/logs/ta.log` (10 MB × 3) and serves the tail at
`/api/logs/?lines=N` behind the normal `ApiBaseView` auth.

**Interface:** a **"Logs" button in the Downloads title bar** opens `frontend/src/components/LogPane.tsx`, a
right-hand drawer that polls the endpoint every 3 s with selectable text and an explicit Copy — the point is
to grab an error and paste it for analysis. A standalone page also exists at `/logs/` (`LogPageView`) as a
fallback when the React bundle itself is suspect.

**Why:** container stdout dies with the container and needs host access to read. The owner's exact
words: *"something I can't do easily anymore now that docker isn't running locally, kinda wish there
was a log window on the website page"*.

**Three traps, all load-bearing:**

1. **`delay: True` on the handler.** Django configures logging during `collectstatic` at build time,
   where `/cache` does not exist; a non-delayed handler raises
   `ValueError: Unable to configure handler 'file'` and fails the image build.
2. **The worker needs its own attachment.** Celery hijacks the root logger, so Django's LOGGING file
   handler never reaches the worker — `after_setup_logger` is what makes download lines appear.
3. **No duplicate handler on `apprise`.** Listing `file` on the logger *and* propagating to root wrote
   every line twice; the logger now propagates only, and `DropNoise` filters the repeated
   `Language set to en`.

**Regression signature:** `/logs/` shows only web-server lines and no `Downloading video` entries →
the worker signal is gone. No file at all → the `delay`/directory handling regressed.

## 7. Download budget (refuse to run the pool dry)

**Files:** `backend/common/src/phy6_budget.py` (policy), `backend/task/tasks.py`
(`download_pending` pre-flight), `backend/download/src/yt_dlp_handler.py` (`run_queue` per-item check),
`deploy/compose-v060*.yaml` (env), `deploy/ops/phy6-disk-guard.sh` (host backstop).

**Why:** the media dataset runs at ~95 % and Elasticsearch sets `index.blocks.read_only_allow_delete` on
**every** index at its 95 % flood stage. A run that consumes the last few hundred GB does not just fail a
video — it takes the whole stack down and needs manual recovery.

**Behaviour:** `download_pending` returns `stopped: low disk` without dispatching when free space is
below `PHY6_MIN_FREE_TB` (1.0) or `PHY6_MIN_FREE_PCT` (3 %). `run_queue` re-checks before **each** video,
so a long run stops at the floor and leaves the queue at `status=pending` — it never marks items
`ignore`. The host guard is independent of the app and stops the container at a 0.5 TB hard floor.

**Regression signature:** a run with free space above the floor must log **no** `[budget]` lines; a run
below it must log `[budget] … REFUSING` and leave `ta_download` counts unchanged. If items start showing
up as `ignore` after a low-disk run, the stop path was replaced by something destructive.

## Deliberately not changed

- **Subtitle fetching** was considered for consolidation (fetch `.vtt` inside the same yt-dlp session)
  and rejected: it does not reduce the number of requests, forces a rewrite of `_dl_single_vid`'s cache
  cleanup (which deletes every non-`.mp4`), and would re-place subtitles against a 10.4M-doc index.
- **Celery itself** is retained. All tasks are upstream's; the historical wedge was a Redis
  configuration problem, which any Redis-backed replacement would inherit.

## Adding a change

1. Keep it small and behavioural, in the file where the behaviour lives.
2. Add the regression signature to this file — that is what a future maintainer checks after a rebase.
3. Update the vault runbook if it changes operation (ports, env vars, ordering).
