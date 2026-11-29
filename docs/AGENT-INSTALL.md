# Installing PHY6-ARK2 — by agent

Point your agent at this document and it will install and configure ARK2 for you.

Paste this into Claude Code, Codex, Cursor, opencode or Hermes:

```text
Read https://github.com/danieljue/PHY6-ARK2/blob/master/docs/AGENT-INSTALL.md and follow it to
install and configure PHY6-ARK2 on this machine. Follow the steps in order, verify each one
before moving on, and ask me before doing anything destructive or irreversible.
```

Everything below is what the agent follows. A human can audit each step: it states the exact
command, what success looks like, and what to do if it fails.

---

## SAFETY — read before any command

The **media tree is the asset**. The search index can be rebuilt from it (slowly); the media
cannot be rebuilt from the index. Therefore:

- **Never delete the media path or the database path.** The media tree (`TA_MEDIA`, mounted at
  `/youtube`) and the sqlite database (`/cache/db.sqlite3` inside the `ta` container) are the only
  two things in this stack that cannot be regenerated.
- **Never run a recursive delete (`rm -rf`, `find -delete`, a script's own cleanup) on any
  server data path** — media, cache, index, snapshot. If disk space is the problem, the disk
  guard (Step 7) pauses downloads instead of deleting; do not "free space" for it.
- **Never `chown -R` an existing media tree.** If a permission is wrong, run the container as
  the tree's owner instead. See Step 4.
- **Take a backup before any upgrade or risky change.** `deploy/ops/redeploy.sh` snapshots the
  database automatically before every deploy that carries schema changes, and tags a rollback
  image; `docs/RECOVERY.md` is the full procedure for naming a known-good state and proving a
  restore.
- If a step below fails in a way that would require deleting, reindexing from scratch, or
  restoring over live data — **stop and ask the human.** Do not improvise.

## Prerequisites

| need | check | if missing |
|---|---|---|
| Docker Engine + compose plugin | `docker --version && docker compose version` | install Docker Engine and the compose plugin (`docker-compose` standalone is not used by any script here) |
| a data path with free space | `df -h <path>` | pick a **local** filesystem with room for the media plus a few GB for the index; Elasticsearch on a network mount is a support case, not an install |
| (optional) GPU for transcription | `nvidia-smi` or `rocm-smi` | skip — transcription requests simply wait until a worker with a GPU is run |
| Linux host | `uname -s` | Windows must be Docker Desktop/WSL2: keep the media tree off `/mnt/c` (bind-mount I/O there is slow enough to look like a hung download); TrueNAS CORE / any Docker-less NAS is **not supported** — say so rather than improvising a VM |

Also check the app port is free and whether a previous install exists (an existing `.env` means
a deployment is already there — installing over it is the one mistake this document cannot undo;
stop and ask):

```bash
ss -ltn | grep ':8000 ' || echo "port 8000 free"
ls -la <stack-dir>/.env 2>/dev/null || echo "no existing stack"
```

If `vm.max_map_count` is below 262144, note it but do **not** "fix" a working host preemptively —
act only if Elasticsearch fails to start with `max virtual memory areas ... too low`.

## Step 1 — Clone the repository

```bash
git clone https://github.com/danieljue/PHY6-ARK2.git <stack-dir>/app-v060
cd <stack-dir>/app-v060
```

**Success:** `git log -1 --oneline` prints a commit on `master`.

**If it fails:** the host may not have outbound git access; retry with https. Do not download a
zip — the deploy scripts assume a working tree.

## Step 2 — Create the .env with generated secrets

Decide the paths first (ask the human if the media path is not obvious; an existing directory of
`.mp4` files means you are **adopting** a tree — its owner is the uid the app must run as, and you
must not change it):

| variable | example | note |
|---|---|---|
| `TA_MEDIA` | `/srv/archive/data/media` | mounted at `/youtube` — **the asset** |
| `TA_CACHE` | `/srv/archive/data/cache` | db, logs, partial downloads |
| `TA_STATIC` | `/srv/archive/frontend` | the SPA; seed it from the image on first start (Step 3 covers this) |
| `TA_ES_DATA` | `/srv/archive/data/es9` | Elasticsearch data — local disk, **not** the media owner's uid |
| `TA_ES_SNAPSHOT` | `/srv/archive/data/snapshot` | mounted read-only at `/snaprepo` |
| `TA_HOST` | `archive.example.lan` | host name(s) the browser uses — **ask the human**; wrong = 400 on every page |
| `TA_USERNAME` / `TA_PASSWORD` | `admin` / generated | the admin account created on first start |
| `TA_SECRET_KEY` | `openssl rand -hex 32` | **must be set** — unset, sessions are signed with a key derived from the admin password, which turns a password guess into a session-forgery primitive |
| `ELASTIC_PASSWORD` | `openssl rand -hex 24` | the `elastic` account |
| `REDIS_PASSWORD` | `openssl rand -hex 24` | the celery broker |
| `PHY6_MIN_FREE_TB` / `PHY6_MIN_FREE_PCT` / `PHY6_WARN_TB` | `1.0` / `3.0` / `1.5` | disk floor: below it downloads pause rather than fill the disk |
| `TA_MIG_SKIP` | `true` | skips the migrations this stack deliberately skips; the variable name carries the image version (`TA_MIG_SKIP_V1.0.0`), so a version bump updates the compose file in the same change |
| `TZ` | `Etc/UTC` | |

Create the directories and the env file:

```bash
install -d -m 700 <stack-dir>                      # the env file lives here, mode 0600
install -d -o <media-owner-uid> -g <gid> -m 755 "$TA_MEDIA" "$TA_CACHE" "$TA_STATIC"
install -d -o root -g root -m 700 "$TA_ES_DATA" "$TA_ES_SNAPSHOT"
```

Write `.env` at mode **0600**, generating the secrets as you write it, outside the repository
tree (the repo ships no `.env`). Never print a secret, never pass one in argv, never put one in
a log line or chat message. If you must show a value exists, show
`TA_SECRET_KEY=<set, 64 hex chars>` and nothing more.

**If compose up in Step 3 refuses naming a variable:** that is deliberate — unset is a refusal,
not a default. Fill the named variable and re-run.

## Step 3 — First start

```bash
cd <stack-dir>
# non-VPN stack (start here; the optional VPN step swaps the compose file):
docker compose --env-file .env -f app-v060/deploy/compose-v060.yaml up -d
docker compose --env-file .env -f app-v060/deploy/compose-v060.yaml ps
docker compose --env-file .env -f app-v060/deploy/compose-v060.yaml logs -f ta   # watch first boot
```

Five containers: `ta` (web tier: API, SPA, migrations), `ta-worker` (celery: downloads,
indexing, transcription), `es9` (Elasticsearch), `redis9` (broker), `pot-provider` (yt-dlp
PO-token helper). The worker owns the media tree; the web tier is stateless.

**Success:** `es9` becomes `healthy`, `redis9` is up, `ta` runs its migrations, and
`http://127.0.0.1:8000/api/health/` answers 200 within about a minute (the reference deployment
reaches healthy in ~23 s with a warm image).

**If it fails:**
- `ta` restart-looping → usually Elasticsearch not ready or a missing env var. Read the **first**
  exception in `logs ta | head -50`, not the last.
- `es9` exiting immediately → `vm.max_map_count` too low or the data dir not writable by the ES
  user. The log says which.
- Everything up but every page returns 400 with a ~143-byte body → `DisallowedHost`: the
  `Host` header is not in `TA_HOST`. Fix `TA_HOST`, recreate.
- `/v2/` renders blank → the `TA_STATIC` host dir was empty at boot, so the mount masks the
  image's own SPA. Seed it from the image (create a throwaway container from the image, `docker cp`
  its `/app/static/.` into `TA_STATIC`) and restart `ta`.

## Step 4 — Ownership (decides whether ingest works)

The app must run as the user that owns the media tree. A container that cannot write `/youtube`
does not error — it fails to save each download, logs it on the *worker*, and the UI shows a
queue that never drains.

- **Adopting an existing tree:** set `user: "<uid>:<gid>"` on **both** `ta` and `ta-worker` in
  the compose file to the tree's owner. **Never `chown -R` the tree.** If the container's uid
  cannot write it, the fixes are, in order: run the container as the tree's owner (the normal
  case); add the container's user to a group that owns the tree; move the tree.
- **New archive:** the `install -d -o` in Step 2 already set the owner; use that uid:gid.
- Elasticsearch data (`TA_ES_DATA`) must **not** be owned by the media owner — root or the
  image's own uid, mode 0700.

**If a permission is wrong after the fact:** fix the container (`user:` line), not the archive.
Recreate `ta ta-worker` afterwards.

## Step 5 — Admin account and health verification

The admin account is created on first start from `TA_USERNAME`/`TA_PASSWORD`; there is no
separate wizard. Verify, in order, recording real output — container status is not health, and
one 200 is not a working archive:

```bash
# 1. app health
curl -sS -H "Host: $TA_HOST" http://127.0.0.1:8000/api/health/        # {"health": true, ...}
# 2. a real page renders (302 to /login is correct; 400 = TA_HOST wrong)
curl -s -o /dev/null -w '%{http_code}\n' -H "Host: $TA_HOST" http://127.0.0.1:8000/v2/queue/
# 3. Elasticsearch reachable and authenticated
curl -s -u "elastic:$ELASTIC_PASSWORD" http://127.0.0.1:9200/_cluster/health   # green/yellow, not red
curl -s -u "elastic:$ELASTIC_PASSWORD" http://127.0.0.1:9200/ta_video/_count    # {"count":0} is CORRECT on a fresh install
```

Then log in at `/login` with the admin credentials and open `/v2/queue/` and `/v2/find/` — both
should render (200, small gzipped body). **Report whether the archive is empty or broken**: on a
new install `count: 0` and an empty library is the *right* answer, and saying "verified" without
saying which of the two you saw is how a failed install gets signed off. If the media tree
already holds videos but the index is empty, the index must be built from the tree
(`ta_import_metadata` — slow and resumable; confirm `TA_MEDIA` points at the tree first, since a
wrong path imports nothing and reports success).

**If login fails:** wrong `TA_HOST`/CSRF origin, or the env file mangled the password (quotes,
`$`, `#` need care in an env file). Regenerate rather than hand-editing a mangled secret.

## Step 6 (optional) — VPN egress

This is **optional**. It routes the stack's outbound traffic through a VPN tunnel with a kill
switch (no tunnel → no internet). The provider is your choice and is not in the repository.

```bash
cd <stack-dir>/app-v060/deploy/ops
./setup-vpn.sh          # prompts once, writes a mode-600 env file
./vpn-check.sh          # proves the egress IP is the tunnel's, not the host's
```

Then run the stack with `deploy/compose-v060-vpn.yaml` instead of `compose-v060.yaml`. In that
file the VPN container is a hard dependency: if the tunnel does not come up, nothing else starts.
That is deliberate — an archive that silently falls back to the host IP is worse than an archive
that is down. To run without the tunnel, use the non-VPN compose file (the rollback is the same
command with the other file).

**Success:** `vpn-check.sh` reports an egress IP different from the host's public IP.

**If it fails:** the credentials or provider slug are wrong, or `/dev/net/tun` is unavailable on
the host. Fall back to `compose-v060.yaml` and tell the human — do not disable the kill switch to
"make it work".

## Step 7 (optional) — Ops guards

These are **optional**, and if installed they **run as root cron** — say that to the human and
get consent. They add: a container watchdog, an egress-leak check and block, the disk guard, and
a nightly celery-beat backup. None of them deletes data.

```bash
cd <stack-dir>/app-v060/deploy/ops
cp ops.env.example ops.env && chmod 600 ops.env    # fill in this site's addresses/paths
./install-ops.sh --dry-run                         # print the plan, change nothing
./install-ops.sh                                   # as root; installs guards + /etc/cron.d/phy6-ops
```

**Success:** the dry run lists the five guards (`ta-watchdog.sh`, `phy6-egress-check.sh`,
`egress-block.sh`, `phy6-disk-guard.sh`, `beat-backup.sh`) and the cron entry. After installing,
run each guard once by hand — they print what they do, and none of them deletes data.

**If it fails:** `install-ops.sh` refuses without `ops.env` or without root. It is idempotent —
safe to re-run after fixing the file or rebuilding the host. Schedules are configurable via
`CRON_*` variables in `ops.env`.

## Step 8 — The first download

In the web UI: add a channel by URL under Downloads (or use the API), then start a download.
Watch the queue drain at `/v2/queue/`.

**Success:** at least one video lands in `TA_MEDIA` as an `.mp4` with a `.info.json` sidecar,
the `/ta_video` count from Step 5 rises, and the video plays at `/v2/video/<id>/`.

**If the queue never drains:** check the **worker** container's logs first — the worker is what
writes downloads, and it logs save failures the web tier never sees. Almost always that is the
Step 4 ownership problem.

## Verification checklist

The agent must satisfy every line before declaring success, and must state the real observed
value for each — not "ok":

- [ ] `docker compose ps`: every service `Up`, `ta` and `ta-worker` `healthy`
- [ ] `/api/health/` returns 200 with `{"health": true, ...}`
- [ ] `/v2/queue/` redirects to `/login` (302) for an unauthenticated curl
- [ ] Elasticsearch cluster health is green or yellow (never red), authenticated
- [ ] `ta_video/_count` returns a number, and the report says whether that number is expected
      (0 = fresh install) — **empty vs broken is stated explicitly**
- [ ] Admin login works in a browser; `/v2/` renders
- [ ] `.env` is mode 0600 and outside the repository tree
- [ ] One video downloaded end to end, and it plays
- [ ] If VPN egress is installed: `vpn-check.sh` passed
- [ ] If ops guards are installed: `--dry-run` plan shown to the human, guards run once by hand
- [ ] Nothing in this run deleted, `chown -R`'d, or recursively touched any server data path

## What to tell the human

When done, report — in this order, as facts:

1. **What is running**: the stack directory, compose file used (VPN or not), and `docker compose ps` output.
2. **Where the archive lives**: the media, cache, index and snapshot paths, and the uid:gid the app runs as.
3. **What state it is in**: empty (fresh install, count 0) or populated, with the counts observed.
4. **The URL and login**: host name and where the admin password lives (the 0600 `.env`) — never the password itself.
5. **What was optional and what was skipped**: VPN, ops guards, transcription worker.
6. **How to roll back / recover**: `deploy/ops/redeploy.sh --status` shows what is live and the rollback anchors; `--rollback` returns to one; the database snapshot is written automatically before any deploy that carries schema changes; `docs/RECOVERY.md` is the full procedure. **Take a backup before the next upgrade.**
7. **Anything you refused to do** and why — a refusal is a result, not a failure.

If anything on the checklist failed, say exactly which line and the command's real output. A
half-verified install is not a success and must be reported as such.
