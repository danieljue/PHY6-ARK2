# Installing PHY6-ARK2 — guidance for the agent doing the install

You are an agent. A human has pointed you at this repository and a machine, and asked you to get
this archive running. There is **no installer script and no wizard**: you run commands, read what
they return, and make the decisions with the human. This document is the knowledge you need to do
that without inventing a deployment — the decisions, the commands that answer them, the permission
model that decides whether ingest works, and the verification that separates "the containers are
up" from "the archive works".

Read it all before the first command. It is written so a wrong step is caught on the page rather
than three days later in a log nobody reads.

---

## 1. What you are installing

Four or five containers on one Docker host:

| container | role | state it owns |
|---|---|---|
| `ta` (web) | Django + DRF: the API, the SPA at `/`, the server-rendered shell at `/v2/` | none (stateless) |
| `ta-worker` | Celery: downloads, indexing, transcripts | the media tree |
| `es9` | Elasticsearch: every video, channel, cue and queue row | the index |
| `redis9` | Celery broker, locks, progress | nothing durable |
| `pot-provider` (optional) | yt-dlp PO-token helper | nothing |

The **media tree is the asset**. The index can be rebuilt from it, slowly; the media cannot be
rebuilt from the index. Everything below treats the media tree as immutable and the index as
disposable.

Two facts decide most of the install:

1. **The app must run as the user that owns the media tree.** A container that cannot write
   `/youtube` does not error — it fails to save each download, logs it on the *worker*, and the web
   UI shows a queue that never drains.
2. **The index is large and slow to lose.** 238k videos and 11M caption cues is ~13 GB of index on
   the reference deployment, and Elasticsearch wants it on a real local filesystem — not a network
   share, not a fuse mount, not a compressed dataset.

## 2. Before you touch anything: discovery

Run these five on the target host and record the answers. Every later decision refers back to them.

```bash
# 1. what kind of host, and is Docker there
uname -s; uname -m; docker --version; docker compose version 2>/dev/null || docker-compose --version

# 2. where the media will live, how big it is, and who owns it   <-- the most important line
MEDIA=/srv/archive/media            # your proposed path
stat -c '%u:%g %U:%G %a' "$MEDIA" 2>/dev/null || echo "does not exist yet"
df -h "$MEDIA" 2>/dev/null || df -h "$(dirname "$MEDIA")"

# 3. Elasticsearch's memory-map limit (Linux only)
sysctl -n vm.max_map_count

# 4. is the app port free, and is something already answering there
ss -ltn 2>/dev/null | grep ':8000 ' || echo "port 8000 free"

# 5. is there already a deployment here (an env file marks one)
ls -la <stack-dir>/.env <stack-dir>/ops.env 2>/dev/null || echo "no existing stack"
```

How to read the answers:

- **`stat` on the media directory.** Absent means you are creating a new archive and you choose the
  owner (§4). Present with `.mp4` files means you are **adopting** a tree: its owner is not
  negotiable, the container runs as that uid, and you must not change it.
- **`vm.max_map_count` below 262144** is Elasticsearch's documented requirement. On the reference
  deployment it reads **65530 and the 15-index cluster is healthy**, so do not "fix" a working host
  to satisfy a checklist — report the number, and act only if ES fails to start with
  `max virtual memory areas ... too low`.
- **Port 8000 busy** means either an existing install (find its env file) or an unrelated service.
  Never bind a second copy to the same port "to see what happens".
- **An existing env file** means a deployment is already there. Installing over it is the one
  mistake in this document that cannot be undone from the app. Stop and ask.

## 3. The decisions, in the order you need them

Ten choices. For each: the default, when you can infer it instead of asking, and why it matters.
Ask only what the machine cannot tell you — a human answering ten questions they could have been
spared is how installs get abandoned.

| # | decision | default | infer instead of asking when | why it matters |
|---|---|---|---|---|
| 1 | media root | `/srv/archive/media` | an existing tree of `.mp4`/`.info.json` exists, or a dataset is named for video | it is the archive |
| 2 | data root (index, cache, snapshots) | `/srv/archive/data` | the media volume has room and is local | ES on a network mount is a support case, not an install |
| 3 | uid:gid the app runs as | the owner of (1) | always — you already ran `stat` | wrong here = silent ingest failure |
| 4 | host name(s) in the browser | **ask** | never | drives `ALLOWED_HOSTS` and CSRF: wrong is a 400 on every page, health included |
| 5 | TLS or plain HTTP | plain HTTP on :8000 | a reverse proxy already listens on 443 | wrong in the TLS direction marks cookies `Secure` over plain HTTP and nobody can log in |
| 6 | VPN for downloads | no | the human already keeps a WireGuard config | a second compose file routes only the downloader; the index stays local |
| 7 | auth mode | local accounts | an SSO proxy is running in front of the host | changes the middleware list and the login path |
| 8 | admin user + password | **ask** | never | secrets: generated or supplied, never printed |
| 9 | transcript worker on this host | one | no GPU here, and another host drains the ASR queue | the worker is what turns a nomination into cues |
| 10 | free-space floor | 1.0 TB / 3% | the volume is small: use 10% of it | the guard pauses downloads; too low fills the disk, too high stops ingest early |

Always asked: 4 and 8. Everything else has a defensible default — state the default you chose and
let the human override it rather than interrogating them.

**Secrets.** Generate with `openssl rand -hex 32` (signing key) and `openssl rand -hex 24`
(Elasticsearch password), write them straight into the env file at mode 0600, and never print them,
never pass them in `argv`, never paste them into a chat or a log line. If you must show a human
that a value exists, show `TA_SECRET_KEY=<set, 64 hex chars>` and nothing more.

## 4. Ownership and directories

The permission plan, in one table. This section decides whether the install works.

| path | owner | mode | reason |
|---|---|---|---|
| media (`TA_MEDIA`, `/youtube` in the container) | the media owner | dirs 0755 | the worker writes downloads here, the web tier reads |
| cache (`TA_CACHE`, `/cache`) | **the same** owner | 0755 | partial downloads; a different owner means the same file is fetched twice |
| static (`TA_STATIC`, `/app/static`) | the same owner | 0755 | the SPA bundle is copied here at deploy time |
| ES data (`TA_ES_DATA`) | root or the image's own uid — **not** the media owner | 0700 | Elasticsearch refuses a data dir owned by an unrelated user |
| ES snapshot repo (`TA_ES_SNAPSHOT`) | as above | 0700 | mounted read-only in the reference compose |
| env file (`.env` in the stack dir) | the installing user | **0600** | it holds the admin password and the signing key |

Creating a **new** archive:

```bash
install -d -o <uid> -g <gid> -m 755 "$MEDIA" "$CACHE" "$STATIC"
install -d -o root -g root -m 700 "$ES_DATA" "$ES_SNAPSHOT"
install -d -m 700 "$STACK_DIR"          # the env file goes here
```

Adopting an **existing** tree: create nothing inside it, and **never** `chown -R` it. If the
container's uid cannot write it, the correct fixes are, in order: run the container as the tree's
owner (the normal case); add the container's user to a group that owns the tree; move the tree. A
recursive chown of a multi-terabyte archive to satisfy an installer is the mistake that earns a
post-mortem.

If you run the app as a non-root uid — recommended, and what the reference deployment should move
to — set `user: "<uid>:<gid>"` on **both** `ta` and `ta-worker`, or the worker writes files the web
tier cannot read.

## 5. Rendering the environment

The compose files read their configuration from an env file kept beside them. Every variable, and
what it does:

| variable | example | notes |
|---|---|---|
| `TA_MEDIA` | `/srv/archive/media` | mounted at `/youtube` |
| `TA_CACHE` | `/srv/archive/cache` | mounted at `/cache` |
| `TA_STATIC` | `/srv/archive/static` | mounted at `/app/static` |
| `TA_ES_DATA` | `/srv/archive/data/es9` | Elasticsearch data directory |
| `TA_ES_SNAPSHOT` | `/srv/archive/data/snapshot` | mounted **read-only** at `/snaprepo` |
| `TA_HOST` | `archive.example.lan` | space- or comma-separated host names; drives `ALLOWED_HOSTS` + CSRF origins |
| `TA_USERNAME` | `admin` | created on first start |
| `TA_PASSWORD` | *(generated or supplied)* | secret |
| `TA_SECRET_KEY` | `openssl rand -hex 32` | **set it.** Unset means sessions are signed with a key derived from the admin password, which turns a password guess into a session-forgery primitive |
| `ELASTIC_PASSWORD` | `openssl rand -hex 24` | the `elastic` account, used by the app and by every probe |
| `PHY6_MIN_FREE_TB`, `PHY6_MIN_FREE_PCT`, `PHY6_WARN_TB` | `1.0`, `3.0`, `2.0` | the disk guard: below the floor, downloads pause rather than fill the disk |
| `TA_MIG_SKIP` | `true` | skips the migrations this stack deliberately skips; **the variable name carries the version** (`TA_MIG_SKIP_V1.0.0`), so a version bump must update the compose file in the same change |
| `TZ` | `Etc/UTC` | timestamps in logs and in the queue |
| `VPN_*` | provider, private key, countries | only with the VPN compose file |

Write the file 0600, generate the secrets as you write it, and keep it out of the repository
(git-ignore it; the repo ships no `.env`).

## 6. Bringing it up

```bash
cd <stack-dir>
docker compose --env-file .env -f <repo>/deploy/compose-v060.yaml up -d
docker compose --env-file .env -f <repo>/deploy/compose-v060.yaml ps
docker compose --env-file .env -f <repo>/deploy/compose-v060.yaml logs -f ta    # watch first start
```

A healthy first start: `es9` becomes `healthy`, `redis9` is up, `ta` runs its migrations, and
`/api/health/` answers 200 within about a minute. On the reference deployment `up -d` to healthy is
**~23 s** with a warm image, and the image build is ~5 s.

Not healthy, and what it means:

- `ta` restarting in a loop → almost always Elasticsearch not ready yet, or a missing env var. Read
  `logs ta | head -50` for the **first** exception, not the last.
- `es9` exiting immediately → `vm.max_map_count` too low, or the data dir is not writable by the ES
  user. The log says which.
- `ta` healthy, every page 400 with a ~143-byte body → the `Host` header is not in `ALLOWED_HOSTS`.
  That is `DisallowedHost`, and it looks exactly like a broken deployment.

## 7. Verification — the ladder

Container status is not health, and one 200 is not a working archive. Run these in order, record
the real output; each has an expected answer and a meaning when it differs.

| # | check | expected | if it differs |
|---|---|---|---|
| 1 | `curl -sS -H "Host: $TA_HOST" http://127.0.0.1:8000/api/health/` | `{"health": true, ...}`, 200 | app up, dependencies unresolved — check ES and redis |
| 2 | `curl -s -o /dev/null -w '%{http_code}' -H "Host: $TA_HOST" http://127.0.0.1:8000/v2/queue/` | `302` (to `/login`) | `400` = `TA_HOST` wrong; `500` = a template or a missing static file |
| 3 | `curl -s -u elastic:$ELASTIC_PASSWORD http://127.0.0.1:9200/ta_video/_count` | `{"count": N}` | index absent = fresh install; report `N=0` as **correct**, not broken |
| 4 | `curl -s -u elastic:$ELASTIC_PASSWORD http://127.0.0.1:9200/_cluster/health` | `green`, or `yellow` with a stated reason | `red` = a primary shard unassigned; nothing will index |
| 5 | log in at `/login` as the admin created from the environment | the shell renders at `/v2/` | cannot log in = wrong `TA_HOST`/CSRF origin, or a password the env file mangled (quotes, `$`, `#`) |
| 6 | open `/v2/queue/` then `/v2/find/` | 200, **zero `<script>` tags**, a few KB gzipped | a page over ~10 KB gzipped on an empty archive is a bug, not a baseline |
| 7 | if adopting a tree: `/v2/library/` and one `/v2/video/<id>/` | rows, and a playable video | documents but no media = `TA_MEDIA` points elsewhere; media but no documents = the index was never imported |

**"Empty" and "broken" must be distinguishable in your report.** On a new install `ta_video` is 0
and that is the right answer. Saying "verified" without saying which of the two you saw is how a
failed install gets signed off.

## 8. Host-specific notes

**Linux + Docker Engine.** The straightforward case. `vm.max_map_count` matters only if ES
complains. Behind a firewall, open only the app port (8000, or 443 at a proxy).

**Windows + Docker Desktop (WSL2).** Keep the media tree off `/mnt/c`: bind-mount I/O through the
Windows filesystem is slow enough to look like a hung download. Put media under the WSL filesystem
(e.g. `/srv/archive` inside the distro) or on a dedicated drive. Docker Desktop runs containers as
root inside its VM, so the media owner you care about is the owner *inside* WSL — check it from
inside (`wsl -d <distro> stat -c %u:%g /srv/archive/media`), not from PowerShell.

**TrueNAS SCALE (or any NAS with Docker).** Datasets, not share roots: media on a dataset of its
own, the index on another, and ACLs that map to the uid the container runs as. The reference
deployment keeps media on one pool and the stack files (compose + `.env`) on another — fine, but it
means "the stack directory" is a decision rather than something derived from the data path.
Snapshotting the media dataset before an import is cheap insurance; snapshotting it *during* an
import produces a moving target.

**TrueNAS CORE / any Docker-less NAS.** Not supported: it means running a Linux VM first. Say so
rather than improvising.

## 9. Adopting an existing tree

If the media tree holds videos and the index is empty, the install is not finished at "healthy" —
the index has to be built from the tree. That is `ta_import_metadata`, it is slow, and it is
resumable. Before you start:

- snapshot the media dataset, or confirm a backup exists;
- confirm `TA_MEDIA` points at the tree you think it does (a wrong path imports nothing and reports
  success);
- run it on the worker, watch the count climb, and stop it if the count is not climbing.

If the index **and** the media both exist, you are not installing — you are adopting a deployment
whose `.env` you should be reading, not writing.

## 10. The moment it works

1. **Name a known-good state** — a `known-good/<date>` git tag, a named image tag, and an
   Elasticsearch snapshot, with a restore drilled into a scratch index. `docs/RECOVERY.md` is the
   procedure and the reasoning; do not skip it because the archive is empty today.
2. **Prove the deployment is not exposed** — `deploy/ops/verify-exposure.sh`, or its checklist in
   `deploy/ops/README-exposure.md`: published ports, privileged containers, broker authentication.
3. **Write down what you chose** — the uid, the paths, the host name, the snapshot repository name.
   The next agent needs facts, not a paragraph saying it went fine.

## 11. Worked example: the reference deployment

Real values from the host this document was written on, so you can compare your discovery output
against something known:

- `linux-docker`, `x86_64`, media on a ZFS dataset, **media owner `0:0`** — the archive is
  root-owned, which is *why* the containers run as root. Moving to a non-root container is a
  planned ownership migration, not a compose edit.
- `vm.max_map_count = 65530`, below the documented 262144, and a healthy 15-index cluster: the
  number alone is not a defect.
- Media 47 TB used of 49 TB; index ~13 GB; snapshots ~26 GB **on the same pool as the data** —
  which is why that backup protects against mistakes and not against a disk failure.
- `TA_SECRET_KEY` **unset**, so sessions are signed with a key derived from the admin password.
- Only port 8000 is published, through a VPN container; ES and redis are internal-only.
- Redis has **no password**. It is not published, so this is one container-hop away rather than an
  open door — known, and on the list.

## 12. Things this document refuses, and why

- **`chown -R` over an existing media tree.** The fastest way to make an installer "work", the
  slowest way to recover an archive whose ownership you did not understand.
- **`rm` anything under media or cache.** Partial downloads and `.info.json` sidecars are
  reconstructible in principle and irreplaceable in practice.
- **`_delete_by_query`, or a restore over a live index name.** Enumerate ids; restore into a scratch
  index and rename.
- **A second copy on another port "to see if it works".** It writes to the same media tree under a
  different uid.
- **Retrying a failed start with different settings without saying the first one failed.** The
  second attempt's logs no longer describe the first failure, and that failure is the diagnosis.
- **Reporting success because `docker ps` says `Up`.** §7 is the bar.

---

If you are reading this to *change* the app rather than install it, `AGENTS.md` is the entry point
for development, and `docs/ARC.md` explains where the product is going and why.
