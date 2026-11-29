# verify-exposure.sh — prove the deployment's exposure, as an audit that fails loudly

Read-only. Asserts, one output line each, and exits non-zero when unmet:

1. **Only the web port is published.** Exactly one `->` binding exists across the
   `ta-v060*` containers (older, non-stack containers are aged out by name) and
   it targets the app port (8000), via the VPN container — the netns owner.
2. **ES and redis publish nothing** (`ta-v060-es`, `ta-v060-redis`: no `->`).
3. **Nothing privileged, nothing on host network** — checked in `docker inspect`
   (`HostConfig.Privileged`, `HostConfig.NetworkMode`) AND grepped in the live
   compose files, so a container that is not running yet cannot slip through.
   `network_mode: "service:vpn"` (shared gluetun netns) is fine; `host` is not.
4. **The broker refuses an unauthenticated client.** `docker exec ta-v060-redis
   redis-cli PING` with no credentials must NOT answer PONG. If it does, that is
   a finding: the exact `--requirepass` line to add to `REDIS_ARGS` (plus the
   matching `REDIS_CON` change in both app tiers) is printed, and the run exits 1.
   *Holds since 2026-11-29:* the broker answers `NOAUTH Authentication required.`,
   the password lives in the stack `.env` as `REDIS_PASSWORD`, the healthcheck
   authenticates (a bare `redis-cli ping` would have left the container unhealthy
   forever), and a task dispatched from the web tier was consumed by the worker.
5. **Web and worker do not run as root** (`docker exec <ct> id -u`). Today they
   DO — that is reported as a *hardening gap* (known, tracked), not an exposure,
   and the run exits 2 rather than 1. This is the last open gap.
6. **App-tier hardening posture** (both `ta-v060` and `ta-v060-worker`):
   `NoNewPrivileges=true`, `CapDrop` containing `ALL`, and `ReadonlyRootfs=true`,
   read from `docker inspect`. A non-empty `CapAdd` is reported (not failed) —
   each capability added back must have a justifying comment in the compose
   file. Failure lands in the exit-2 class: the compose file carries these, so
   a missing one is deploy drift, not a reachable exposure.
7. **TA_SECRET_KEY is set** in the running web container (prints set/unset only,
   never the value). Unset means sessions are signed with a key derived from the
   admin password — a hardening gap, exit 2.
   *Holds since 2026-11-29:* set from the stack `.env`, and the rotation was proved
   rather than assumed — a session minted under the old password-derived key now
   answers 302, one minted under the new key answers 200.

Exit codes:

| code | meaning |
|------|---------|
| 0 | every assertion holds, no gaps |
| 1 | **EXPOSURE**: something reachable that should not be (extra published port, privileged / host-net container, open broker) |
| 2 | **HARDENING GAP only**: known, reported, not an exposure today (root uid, unset TA_SECRET_KEY) |
| 3 | could not audit (no ssh target, docker unreachable) |

Exposure wins over gap: a run with both an open broker and a root container
exits 1. Use the exit code to track the container-hardening change (`user:
"1000:1000"` on both app tiers, which needs the media tree's ownership decided
first) separately from anything else. The broker password and the session key
are both closed; the uid is what remains.

Also reported (never failed):

* yt-dlp version inside `ta-v060` vs the newest on PyPI (one curl; no network →
  "newest unknown", tolerated).
* Whether `ta-v060-pot` shares the web app's network namespace — it must, or the
  hard-coded `http://127.0.0.1:4416` pot-provider URL cannot reach it.

## The app tiers are capability-hardened with a read-only rootfs

`deploy/compose-v060-vpn.yaml` gives `ta` and `ta-worker` (and ONLY those two):
`security_opt: ["no-new-privileges:true"]`, `cap_drop: ["ALL"]`,
`read_only: true`, and a `/tmp` tmpfs. A compromised app process is now root
*without any kernel capability* — no re-mount, no device node, no setuid
escalation. **No ownership anywhere changed**: the media tree stays as it is;
these flags change process powers, never file metadata. The remaining known gap
is the uid itself (item 5), still tracked separately.

Every runtime write path was enumerated before `read_only` was enabled, and each
has a writable mount or tmpfs:

| path the app writes | what lands there | stays writable via |
|---|---|---|
| `/cache/*` | sqlite DB, logs, backup, import, yt-dlp cache, download staging, thumbnail scratch | `/cache` bind mount |
| `/youtube/*` | media files, subtitles/sidecars | `/youtube` bind mount |
| `/app/static` | frontend assets (swapped host-side) | `/app/static` bind mount |
| `/tmp` | ffmpeg / yt-dlp temp files, sockets | tmpfs (`size=256m`, mode 1777) |
| `__pycache__` | Python bytecode | `PYTHONDONTWRITEBYTECODE=1` |

No celery beat schedule file exists on the rootfs: the beat uses
`DatabaseScheduler`, so schedule state lives in redis/ES. If a missed path
shows up, the container crashes at boot with an OSError and the healthcheck
fails — loud, and the rollback is removing the `read_only` block and
`up -d ta ta-worker`.

## probe-hardening.sh — after-deploy hardening probe

Read-only, no sudo, no deletion. Run it on the NAS with whatever docker access
you have:

```sh
./probe-hardening.sh                        # defaults: ta-v060 ta-v060-worker
./probe-hardening.sh ta-v060 ta-v060-worker # or name containers explicitly
```

Per container it prints uid, CapDrop, CapAdd, SecurityOpt, ReadonlyRootfs, and
PASS (`ok`) / FAIL lines for each, plus `docker exec <ct> test -w` on `/cache`,
`/youtube` and `/tmp` — proving the mounts survived `read_only: true`. It exits
1 on any FAIL and 2 if it cannot probe at all (docker unreachable, container
absent). Caveat stated in the script itself: while the tiers run as uid 0,
`test -w` proves the mounts are present and read-write, not per-user rights;
the same probes become meaningful per-user the day the uid change lands.

## Running

```sh
./deploy/ops/verify-exposure.sh        # from the workstation: ssh's itself to the NAS under sudo
# or, as root on the NAS, from wherever this tree is checked out:
sh <stack-dir>/app-v060/deploy/ops/verify-exposure.sh
```

Needs `PHY6_SSH_HOST` (from `deploy/ops/ops.env`) or root on the NAS, like
`redeploy.sh`. Every docker call is read-only (`ps`/`inspect`/`exec` of answer-only
probes); nothing is restarted, created or deleted.

## Status today (2026-11-29 run)

* PASS: one published binding (`0.0.0.0:8000->8000/tcp`, via `ta-v060-vpn`);
  ES/redis publish nothing; no privileged / host-network container in live
  containers or compose text; yt-dlp at the newest PyPI version; pot-provider
  shares the web netns.
* **EXPOSURE**: the redis broker answers an unauthenticated PING (it is only
  network-isolated inside the gluetun namespace — one attacker with namespace
  reach is a full celery broker). Exit 1.
* **GAPS**: `ta-v060` and `ta-v060-worker` run as root; `TA_SECRET_KEY` unset.
  Exit 2 territory once the broker is closed.

Note on output order in a piped capture: `ok` lines go to stdout, `FAIL`/`WARN`
to stderr, so when the run is piped through a capture buffer the FAIL lines can
appear grouped under a later header. On a real terminal the sections line up.
`redeploy.sh` has the same characteristic.
