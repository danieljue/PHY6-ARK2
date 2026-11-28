# deploy/ — PHY6 ARK2 runtime definition

Canonical, versioned copies of the **deployment** for the TubeArchivist archive. The application source
lives in the rest of this repository; this folder is how it is actually run.

| File | Role |
|---|---|
| `compose-v060-vpn.yaml` | **the running stack** — gluetun owns a network namespace, ES/Redis/TA/POT live inside it |
| `compose-v060.yaml` | fallback: same stack **without** the VPN, for a leak-free maintenance window |
| `ops/` | host-side guards, their idempotent installer, the firewall rule script, the key-rotation helper |

## ops/ — the parts that are not in the container

| Script | Installed to | Cron | Why |
|---|---|---|---|
| `ops/install-ops.sh` | — | — | installs the three below to `/root` and creates their TrueNAS cron jobs (idempotent) |
| `ops/ta-watchdog.sh` | `/root/` | every 5 min | the celery worker can wedge while `/api/health/` stays green |
| `ops/phy6-egress-check.sh` | `/root/` | every 15 min | the archive must never egress from the home IP; a tier is stopped only after 3 confirmed runs, and started again by this script when the check is clean |
| `ops/gitea-egress-block.sh` | `/root/` | every minute | Docker flushes `DOCKER-USER` on network changes |
| `ops/phy6-wg-rule.php` | firewall `/tmp` | — | adds the UDP 51820 rule, with a config backup |
| `ops/swap-wg-key.py` | — | — | atomic WireGuard key swap in `.env`, prints only a sha prefix |
| `ops/get-ta-password.sh` | — | — | reads the **bootstrap** password; after first boot it is not the login |
| `ops/redeploy.sh` | not installed | — | the change → build → recreate → verify loop; runs from the workstation, pipes itself over ssh |

Run `sudo ./ops/install-ops.sh <home-public-ip>` on the NAS after a rebuild.

## Where the full documentation lives

The operator's own notes (outside this repository) cover, in order:

- `00 — Agent Briefing` — read first; invariants and the "I want to…" index
- `01 — Architecture` — why one shared namespace, data/index layout
- `02 — Access, Credentials & Secrets` — hosts, SSH, rotation
- `03 — Operations Playbook` — start/stop/restart, deploy, logs, disk pressure
- `04 — Debugging & Weak Points` — diagnostic kit and failure modes
- `05 — Rebuild From Scratch` — this folder's contents, explained step by step
- `06 — Backup, Restore & Disaster Recovery`

## Leaving through a VPN

The `vpn` service is gluetun, and the stack is built around it: every other container shares
its network namespace, so there is no route to the internet that bypasses the tunnel, and
nothing starts until the tunnel is healthy (`depends_on: condition: service_healthy`).

**Which provider is deliberately not in this repository.** Four values come from the
environment, so a fork names nobody's VPN and carries no key material:

| variable | what it is |
| --- | --- |
| `VPN_SERVICE_PROVIDER` | the provider slug gluetun knows (`mullvad`, `protonvpn`, `windscribe`, …) |
| `VPN_TYPE` | `wireguard` (what this stack has been run with) or `openvpn` |
| `VPN_SERVER_COUNTRIES` | narrows the exit; empty means any country |
| `WIREGUARD_PRIVATE_KEY` | from the provider's WireGuard config |

Two commands do the whole thing:

```bash
deploy/ops/setup-vpn.sh      # asks once, writes .env (mode 600), validates, optionally starts
deploy/ops/vpn-check.sh      # where does traffic actually leave from?
```

`setup-vpn.sh` refuses to write into a file git tracks, checks that the key has the shape of
a WireGuard key (44 base64 characters ending `=`), keeps the file at mode 600, and runs
`docker compose config` before anything is started. `vpn-check.sh` compares the exit address
inside the tunnel with the host's own address and fails if they match; with
`--killswitch --yes --compose compose-v060-vpn.yaml` it stops gluetun, proves the app has no
route to the internet without it, and then **recreates** the stack (the compose file is
required in that mode, because a restart would leave the members in a dead namespace — see
non-negotiable 6).

Both are fail-closed on purpose. An unset `VPN_SERVICE_PROVIDER` aborts the stack with the
variable named rather than starting a tunnel to nowhere, and a dead tunnel takes the archive
down rather than falling back to the host's address. To run without a VPN, use the plain
stack: `docker compose -f compose-v060.yaml up -d`.

One caveat, stated plainly: the key reaches the container as an environment variable, so
anyone who can talk to the Docker daemon can read it with `docker inspect`. Restrict host
access, or mount a WireGuard config file and point gluetun at it (confirm the exact variable
name in your gluetun release).

## Secrets

**Never in this repository.** They live in a secrets directory outside every git repository and on the NAS at
the stack's `.env` next to the compose file (mode `600 root:root`).

`compose-v060-vpn.yaml` reads them from `.env` via `${VAR}` interpolation — `docker inspect` would
otherwise expose them.

## Non-negotiables when editing this file

1. `HTTP_CONTROL_SERVER_ADDRESS=127.0.0.1:8001` on gluetun — `:8000` collides with TA's UI inside the
   shared namespace and the container crash-loops.
2. Every archive container keeps `network_mode: "service:vpn"` and talks over `127.0.0.1`.
3. Every dependent keeps `depends_on: vpn: condition: service_healthy` — no tunnel, no stack.
4. Ports are published **only** on the `vpn` service.
5. Redis keeps `REDIS_ARGS=--stop-writes-on-bgsave-error no --maxmemory-policy noeviction`.
6. **Never `docker restart` / `docker start` / `docker stop` the `vpn` service on its own.**
   The other containers share its network namespace; a restart gives them a new sandbox and
   leaves the old one referenced, so they answer on their own `localhost` (healthcheck
   green) while the published port points at a namespace nothing listens in — the archive is
   unreachable from outside and every container says "healthy". Bring it back with
   `docker compose up -d --force-recreate`, which recreates the members so they rejoin.

## Deploy

The stack file changes rarely; **the app changes often**; and the **frontend changes constantly**. Those are
three different jobs, and only one of them may interrupt anything.

### Frontend / CSS / copy → live in ~5s, touching nothing

```sh
cd ./frontend && npm run build     # or: npx vite build
cd .. && bash deploy/ops/frontend-deploy.sh
```

It builds the bundle, copies the hashed assets into `$STACK_DIR/frontend` (bind-mounted at `/app/static`), and
swaps `index.html` **last** so a half-copied deploy can never be served. No container is recreated, no Python is
restarted, **a download in progress does not notice**. If the bind mount is not there yet it falls back to
`docker cp` into the container — same ordering, still no restart.

That is the answer to "I can't ship a UI fix because a video is downloading": you don't have to.

### Backend code → live in ~20s, without stopping downloads

```sh
cd .
git commit -am "..." && bash deploy/ops/redeploy.sh --push
```

That pushes, builds the image **on the NAS** from `app-v060` (a clone of Gitea), and recreates **only** `ta` —
the web/API tier. `ta-worker` owns celery + beat in its own container, so a deploy that recreates `ta` leaves a
running download alone. Measured on ARK2, 2026-11-20:

| Change | Build | Recreate → healthy | Total |
|---|---|---|---|
| none (idempotent re-run) | 1–2s | 12s | **13s** |
| backend only | 5s | 12s | **17s** |
| frontend (`npm run build:deploy`) | 14s | 12s | **26s** |

ES, redis and the VPN namespace are **not** restarted (`--no-deps`), so index and tunnel state survive and
downtime stays at ~12s. Building on the NAS is what makes this fast: the BuildKit layer cache is already
there and no registry is in the path.

### The two tiers

| Container | Owns | Rolling it costs |
|---|---|---|
| `ta-v060` (service `ta`) | uvicorn, `/api/*`, the SPA | ~12s of web downtime, **no downloads lost** |
| `ta-v060-worker` (service `ta-worker`) | celery worker + beat | nothing, if the queue is idle; **a download, if it is not** |

Same image, same VPN namespace, same mounts — it is the workload upstream ran as a child process, just with an
independent lifecycle. Gate 9 rolls the worker only when the queue is empty; if it is busy the deploy says so and
leaves it a version behind, which is fine because worker code is stable while the API churns. Catch it up later:

```sh
bash deploy/ops/redeploy.sh --worker     # refuses while the queue is busy (--allow-busy to override)
```

### Why the script is paranoid

Every gate exists because a specific failure was observed:

1. **Dirty `app-v060`** → refuses. Hand-edits on the NAS are not in git and `reset --hard` would eat them.
2. **Compose is installed, not hand-copied** (gate 1b) → the tracked `deploy/compose-v060-vpn.yaml` is compared
   with the live file, backed up under a dated name (never pruned), installed, and must pass `compose config -q`
   before a container is touched. This exists because a bind mount sat in git for hours while the live stack had
   no mount at all: the file lives **outside** the checkout, so "merge it" was never enough.
3. **Backend syntax check** (`ast.parse`, no imports, no `__pycache__`) → refuses. `collectstatic` does not
   import the whole app, so a syntax error **builds clean** and only dies at boot; verified by pushing
   `def broken_probe(:` — the image built, the container crash-looped. The parse gate now catches it in ~1s
   with zero downtime.
4. **Build must succeed before anything is recreated** → a broken commit cannot stop the archive.
5. **Unhealthy after recreate → automatic rollback** to the previous image id, then re-verify.
6. **Post-deploy proof** — `/api/health/` 200, egress IP ≠ `/root/.phy6-home-ip` (a leak fails the deploy),
   POT provider 200 on `:4416`, celery worker answering.

It never prunes and never deletes an image; the previous build stays on disk for rollback:

```sh
docker tag <prev-sha> phy6-archive:0.6.0-phy6
docker compose -f compose-v060-vpn.yaml up -d --force-recreate --no-deps ta
```

### One-time migration to the split

`deploy/ops/cutover-tiers.sh` moves a stack that still runs celery inside `ta` onto the split layout. It waits for N
consecutive idle polls (default 3 × 30s — a real quiet period, not one gap between videos) and then hands over
to `redeploy.sh`, because the first cutover must recreate the container that *currently* holds celery. A worker
that does not answer is **not** counted as idle: the wait continues, and if the last answer before handover is
not a number the cutover is refused with nothing touched.

```sh
sudo sh cutover-tiers.sh --dry-run     # what is in flight right now, touch nothing
sudo sh cutover-tiers.sh               # wait for idle, then migrate
sudo sh cutover-tiers.sh --now         # force it, killing an in-flight task
```

### Stack file change

Nothing to do by hand any more — commit it and run a deploy; gate 1b installs it and proves it parses. If you
must install it without a deploy:

```sh
scp deploy/compose-v060-vpn.yaml "$HOST":/tmp/
ssh "$HOST" 'sudo cp -a "$STACK"/compose-v060-vpn.yaml{,.bak-manual} && \
  sudo cp /tmp/compose-v060-vpn.yaml "$STACK"/ && \
  sudo docker compose -f "$STACK"/compose-v060-vpn.yaml config -q'
```
