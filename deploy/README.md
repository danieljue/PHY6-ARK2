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

```sh
scp deploy/compose-v060-vpn.yaml nas:/tmp/
ssh nas 'sudo cp /tmp/compose-v060-vpn.yaml /srv/archive/ && \
  cd /srv/archive && \
  sudo docker compose -f compose-v060-vpn.yaml up -d'
```
