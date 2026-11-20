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
| `ops/phy6-egress-check.sh` | `/root/` | every 15 min | the archive must never egress from the home IP |
| `ops/gitea-egress-block.sh` | `/root/` | every minute | Docker flushes `DOCKER-USER` on network changes |
| `ops/phy6-wg-rule.php` | firewall `/tmp` | — | adds the UDP 51820 rule, with a config backup |
| `ops/swap-wg-key.py` | — | — | atomic WireGuard key swap in `.env`, prints only a sha prefix |
| `ops/get-ta-password.sh` | — | — | reads the **bootstrap** password; after first boot it is not the login |
| `ops/redeploy.sh` | not installed | — | the change → build → recreate → verify loop; runs from the workstation, pipes itself over ssh |

Run `sudo ./ops/install-ops.sh <home-public-ip>` on the NAS after a rebuild.

## Where the full documentation lives

Vault: `(private ops notes)\`

- `00 — Agent Briefing` — read first; invariants and the "I want to…" index
- `01 — Architecture` — why one shared namespace, data/index layout
- `02 — Access, Credentials & Secrets` — hosts, SSH, rotation
- `03 — Operations Playbook` — start/stop/restart, deploy, logs, disk pressure
- `04 — Debugging & Weak Points` — diagnostic kit and failure modes
- `05 — Rebuild From Scratch` — this folder's contents, explained step by step
- `06 — Backup, Restore & Disaster Recovery`

## Secrets

**Never in this repository.** They live in `$SECRETS_DIR\` (outside all git repos) and on the NAS at
`/srv/archive/.env` (mode `600 root:root`).

`compose-v060-vpn.yaml` reads them from `.env` via `${VAR}` interpolation — `docker inspect` would
otherwise expose them.

## Non-negotiables when editing this file

1. `HTTP_CONTROL_SERVER_ADDRESS=127.0.0.1:8001` on gluetun — `:8000` collides with TA's UI inside the
   shared namespace and the container crash-loops.
2. Every archive container keeps `network_mode: "service:vpn"` and talks over `127.0.0.1`.
3. Every dependent keeps `depends_on: vpn: condition: service_healthy` — no tunnel, no stack.
4. Ports are published **only** on the `vpn` service.
5. Redis keeps `REDIS_ARGS=--stop-writes-on-bgsave-error no --maxmemory-policy noeviction`.

## Deploy

The stack file changes rarely; **the app changes often**. Those are two different jobs.

### Code change → live, in seconds

```sh
cd .
git commit -am "..." && bash deploy/ops/redeploy.sh --push
```

That builds the image **on the NAS** from `app-v060` (a clone of Gitea), recreates **only** `ta`, waits for
healthy, then proves the app still works. Measured on ARK2, 2026-11-20:

| Change | Build | Recreate → healthy | Total |
|---|---|---|---|
| none (idempotent re-run) | 1–2s | 12s | **13s** |
| backend only | 5s | 12s | **17s** |
| frontend (`npm run build:deploy`) | 14s | 12s | **26s** |

ES, redis and the VPN namespace are **not** restarted (`--no-deps`), so index and tunnel state survive and
downtime stays at ~12s. Building on the NAS is what makes this fast: the BuildKit layer cache is already
there and no registry is in the path.

### Why the script is paranoid

Every gate exists because a specific failure was observed:

1. **Dirty `app-v060`** → refuses. Hand-edits on the NAS are not in git and `reset --hard` would eat them.
2. **Backend syntax check** (`ast.parse`, no imports, no `__pycache__`) → refuses. `collectstatic` does not
   import the whole app, so a syntax error **builds clean** and only dies at boot; verified by pushing
   `def broken_probe(:` — the image built, the container crash-looped. The parse gate now catches it in ~1s
   with zero downtime.
3. **Build must succeed before anything is recreated** → a broken commit cannot stop the archive.
4. **Unhealthy after recreate → automatic rollback** to the previous image id, then re-verify.
5. **Post-deploy proof** — `/api/health/` 200, egress IP ≠ `/root/.phy6-home-ip` (a leak fails the deploy),
   POT provider 200 on `:4416`, celery worker answering.

It never prunes and never deletes an image; the previous build stays on disk for rollback:

```sh
docker tag <prev-sha> phy6-archive:0.6.0-phy6
docker compose -f compose-v060-vpn.yaml up -d --force-recreate --no-deps ta
```

### Stack file change

```sh
scp deploy/compose-v060-vpn.yaml nas:/tmp/
ssh nas 'sudo cp /tmp/compose-v060-vpn.yaml /srv/archive/ && \
  cd /srv/archive && \
  sudo docker compose -f compose-v060-vpn.yaml up -d'
```
