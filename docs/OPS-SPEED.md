# Where the time goes: build, test, deploy, run

Measured on ARK2, 2026-11-29, on the current tree. Numbers first, then what is still
expensive and why. Nothing here is an estimate that has not been checked.

## Summary

| Stage | Before | After | Change |
|---|---|---|---|
| Build context | 8.42 MB | **57 kB** | `frontend/dist` no longer shipped |
| Warm build (code change) | 4.5 s | 1–2 s | cached; nothing above it is busted now |
| Cold build (`--no-cache`) | 237 s | 209 s | npm stage 65.7 s → 12.9 s (`npm ci` + cache mount) |
| Test gate (full, 1623 tests) | 353 s | **42 s** | pytest-xdist `-n auto` |
| Deploy (end to end) | 62 s | **45 s** | phases printed; 2 fewer one-off containers; parallel probes |
| Page render (warm) | 5 ms | 5 ms | already fast; not touched |
| Page render (cold) | 29–32 ms | 29–32 ms | — |

## Build

The single biggest item was not a slow step but a wrong cache key: `frontend/dist` was in
the build context, and `dist` is what the SPA stage *produces*. Any checkout whose local
`dist` differed from the daemon's cache busted `COPY ./frontend` and forced a full vite
rebuild — that is the 4.5 s → 17 s variance seen on "no-change" builds.

The SPA stages remain, behind `ARG BUILD_SPA=1`. Cutover sets `--build-arg BUILD_SPA=0`;
the skip path still creates an empty `node_modules` and a stub `dist`, because the `COPY
--from` lines are unconditional.

pip got a cache mount and **no measurable gain** (70.2 s → 71.9 s). The install is gcc
compile time, not download time. The mount is kept; it is not a win and should not be
counted as one unless wheels are pinned.

## Test

`--durations=25` showed no slow test (slowest 1.65 s) and no slow file: the top 25 sum to
28 s of 353. It was uniform per-test overhead — Django fixture setup, ~0.8 s each — which is
exactly what process parallelism removes.

| mode | wall | result |
|---|---|---|
| serial | 353 s | 1623 passed |
| `-n 4` | 111 s | 1623 passed |
| `-n auto` (72 cores) | 32 s | 1623 passed |
| full gate incl. lint | **42 s** | black 0, flake8 0, isort 0 |

No test needed a skip or a mark to run in parallel. The trade: peak load is ~72 workers for
32 s instead of 1 for 353 s, on the host that also serves the archive. Same work,
compressed — worth watching if the stack ever feels slow during a gate run.

The gate also could not fail before this: pytest/black/flake8 were piped into `tail` and the
block ended on an `echo`, so the ssh exit status was always 0. All four tools now keep their
exit codes and the gate exits 1 with `gate: FAIL (pytest=N black=N flake8=N isort=N)`.

isort was in the publish hooks but not in the gate, so import order could pass the gate and
fail publish. It is checked here now, with the hook's own args.

## Deploy

62 s → 45 s script-side. Per phase, from the script's own new `phases:` line:

    mirror=0s preflight=4s snapshot=1s recreate=1s health=28s verify=2s worker=2s | total 44s

**Correction to an earlier claim.** I expected shortening the compose healthcheck interval
(`ta` 30s → 5s, `ta-worker` 60s → 15s) to remove 20–40 s. It removed **2–4 s**. Docker runs
the first probe one interval after start, but the container was not answering yet: the app
takes ~26 s to become healthy, so probe cadence was never the binding constraint. The
interval change is still correct and cheap — a sick container is just as protected, since
`retries` and `start_period` are untouched — but it is not the win that was claimed for it.

Where the 26 s actually goes, from container timestamps:

| t | step |
|---|---|
| +0.0 s | container start |
| +1.6 s | `ta_envcheck` |
| +3.2 s | `migrate` |
| +4.8 s | superuser check |
| +6.3 s | `ta_connection` → "waiting for ES [0/24]" |
| +20.4 s | ES-dependent step completes (14 s in one attempt) |
| ~+26 s | uvicorn listening, first probe passes |

That 14 s ES wait did **not** recur when measured directly: `python manage.py ta_connection`
against the live stack is 1.6 s warm. It was a one-off retry backoff, not a routine cost.
It is still the largest single variable in a deploy, and the retry loop is worth a hard look
— the first attempt uses `timeout=1` and then sleeps 5 s, so a slow-but-alive ES costs two
sleeps before it is noticed.

Redis was stopped and started again mid-deploy (`StartedAt` 16:45:03, `RestartCount` 0,
next to a `ta` recreate at 16:44:31). Redeploy uses `--force-recreate --no-deps ta` and does
not touch redis, so this was not the deploy command; RDB saves through that window are
clean ("DB saved on disk"). Worth knowing: the task queue lives in redis, so any restart of
it is worth explaining, and this one is not yet explained.

## Run

Nothing to do. Five requests per page against the live stack: `/v2/` 5 ms, `/v2/queue/`
5 ms, `/v2/find/` 5 ms, `/v2/video/<id>/` 5 ms, `/api/health/` 5 ms; 29–32 ms on a cold
first hit. An agent spent on this would have been spent manufacturing milliseconds.

## Still slow, deliberately

- **Publish** takes ~6 min, almost all of it the node/eslint hooks. It leaves with the SPA
  at cutover; speeding it up before then means tuning the toolchain being retired.
- **Cold builds** at 209 s. Most of the remainder is gcc building wheels. The honest fix is
  pinned wheels, which is a `requirements.txt` change with its own compatibility risk.
- **The 14 s ES retry** above — the one clear remaining target inside a deploy.
