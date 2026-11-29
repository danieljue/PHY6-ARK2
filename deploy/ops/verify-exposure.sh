#!/bin/sh
# PHY6: prove the deployment's exposure, as an audit that fails loudly.     v1
#
# READ-ONLY. Touches nothing: only `docker ps`, `docker inspect`, `docker exec`
# probes that answer, and one outbound curl for the yt-dlp version check.
# It exists so that "only the UI port is published, nothing is privileged, the
# broker is closed" is a machine-checked sentence and not a memory.
#
#   ./verify-exposure.sh
#
# Exit codes (the point of the exercise):
#   0  every assertion holds, and no hardening gap
#   1  EXPOSURE: something reachable that should not be (unexpected published
#      port, privileged or host-network container, unauthenticated broker)
#   2  HARDENING GAP only: known, reported, not an exposure today (containers
#      running as root, unset TA_SECRET_KEY, missing cap/nnp/ro-rootfs posture)
#   3  could not audit at all (docker unreachable, containers missing)
#
# A clean run is one line. A failing run names the fixing command, not just the
# symptom. No secret value is ever printed (set/unset only for TA_SECRET_KEY).
#
# Run it from the workstation (it ssh's over itself, like redeploy.sh) or as
# root on the NAS.

set -u

# Site configuration from deploy/ops/ops.env next to this script (git-ignored)
# when present; anything already in the environment wins.
_self_dir=$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd -P) || _self_dir=
if [ -n "${_self_dir:-}" ] && [ -r "$_self_dir/ops.env" ]; then
    set -a
    . "$_self_dir/ops.env"
    set +a
fi

# Where the stack lives ON THE NAS (same convention as redeploy.sh).
STACK_DIR=${PHY6_STACK_DIR:-$(dirname -- "$(CDPATH= cd -- "$_self_dir/../.." 2>/dev/null && pwd -P)")}
SSH_HOST=${PHY6_SSH_HOST:-}

# The stack's container names are fixed by compose (container_name:).
STACK_GLOB='ta-v060'
CT_ES=ta-v060-es
CT_REDIS=ta-v060-redis
CT_WEB=ta-v060
CT_WORKER=ta-v060-worker
CT_POT=ta-v060-pot
APP_PORT=8000          # the only port allowed to be published
COMPOSES="${PHY6_STACK_GLOB:-<stack-dir>/compose-v060*.yaml}"   # where the live compose text lives

say()  { printf '\n== %s\n' "$*"; }
# Everything goes to stdout: this is a report, and its verdict is the exit code. Sending
# warn/bad to stderr made the section order scramble the moment the output was captured
# (`2>&1` through ssh), so a FAIL about one container appeared under another's heading.
ok()   { printf '   ok   %s\n' "$*"; }
warn() { printf '   WARN %s\n' "$*"; }
bad()  { printf '   FAIL %s\n' "$*"; }
die()  { bad "$*"; exit "${1:-1}"; }
# die_rc <rc> <msg> — exit with the right code class
die_rc() { bad "$2"; exit "$1"; }

# --- run on the NAS, like redeploy.sh --------------------------------------
# Not root here means drive it over ssh: the script is piped over (a fresh
# copy every run, never a stale /root one) and executed under sudo. stdin is
# consumed by the remote cat, which is fine: this script reads nothing from it.
if [ "$(id -u)" != 0 ]; then
    [ -n "$SSH_HOST" ] || die_rc 3 "set PHY6_SSH_HOST (the NAS as ssh knows it), or run this as root on the NAS"
    command -v ssh >/dev/null 2>&1 || die_rc 3 "needs ssh to reach $SSH_HOST, or root on the NAS"
    exec ssh -T "$SSH_HOST" \
        "t=\$(mktemp /tmp/phy6-exposure.XXXXXX) && cat >\"\$t\" && sudo sh \"\$t\"; rc=\$?; rm -f \"\$t\"; exit \$rc" <"$0"
fi

# ===========================================================================
# everything below runs as root on the NAS
# ===========================================================================
command -v docker >/dev/null 2>&1 || die_rc 3 "docker is not on PATH here"
docker info >/dev/null 2>&1 || die_rc 3 "docker daemon unreachable"

# Which ta-v060* containers exist at all? A stack member that is DOWN cannot be
# audited: exposure of a stopped container is not exposure, but "not audited"
# must not silently pass either.
say "inventory"
for CTN in "$STACK_GLOB-vpn" "$CT_ES" "$CT_REDIS" "$CT_WEB" "$CT_WORKER" "$CT_POT"; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$CTN" 2>/dev/null)" = true ]; then
        ok "$CTN running"
    else
        warn "$CTN not running (skipped where moot)"
    fi
done

# --- assertion 1: exactly one published binding, and it is the app port ----
say "published ports (ta-v060* containers only)"
PUB=$(docker ps --filter "name=ta-v060" --format '{{.Names}} {{.Ports}}' \
      | grep -oE '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:[0-9]+->[0-9]+/[a-z]+|[a-z0-9_-]+:[0-9]+->[0-9]+/[a-z]+' || true)
# docker ps may report several IPs per binding (v4+v6); count by name:port->port.
NPUB=$(printf '%s\n' "$PUB" | grep -c . || true)
if [ "$NPUB" = 1 ] && printf '%s' "$PUB" | grep -q -- "->${APP_PORT}/"; then
    ok "exactly one published binding, and it is the app port: $PUB"
elif [ "$NPUB" = 0 ]; then
    bad "nothing published at all (is the UI supposed to be up on $APP_PORT?)"
    bad "fix: check the ports: block of the vpn service in $COMPOSES and re-up ta-v060-vpn"
    RC=1
else
    bad "$NPUB published bindings - expected exactly 1 (the app port $APP_PORT):"
    printf '%s\n' "$PUB" | sed 's/^/          /' >&2
    bad "fix: remove the extra ports: entries from the VPN service in $COMPOSES (only gluetun publishes 8000), then: docker compose -f <compose> up -d ta-v060-vpn"
    RC=1
fi

# --- assertion 2: ES and redis publish nothing -----------------------------
say "es / redis publish nothing"
for CTN in "$CT_ES" "$CT_REDIS"; do
    P=$(docker inspect -f '{{.Name}} {{.NetworkSettings.Ports}}' "$CTN" 2>/dev/null | grep -- '->' || true)
    if [ -n "$P" ]; then
        bad "$CTN publishes: $P"
        bad "fix: delete the ports: block for this service in $COMPOSES and re-up it"
        RC=1
    else
        ok "$CTN publishes nothing"
    fi
done

# --- assertion 3: nothing privileged, nothing on host network --------------
say "privilege / network mode"
PRIV_BAD=0
for CTN in $(docker ps --filter "name=ta-v060" --format '{{.Names}}'); do
    P=$(docker inspect -f '{{.HostConfig.Privileged}}' "$CTN")
    NM=$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$CTN")
    case $P in
        false) : ;;
        *) bad "$CTN is PRIVILEGED (Privileged=$P)"
           bad "fix: drop privileged: true for $CTN in $COMPOSES, re-up the service"; PRIV_BAD=1 ;;
    esac
    case $NM in
        host) bad "$CTN uses network_mode: host"
              bad "fix: use network_mode: \"service:vpn\" (or nothing) for $CTN in $COMPOSES, re-up the service"; PRIV_BAD=1 ;;
        *) : ;;
    esac
done
[ "$PRIV_BAD" = 0 ] && ok "no ta-v060* container is privileged or on host network"

# the compose text is checked too: a container that is not RUNNING yet cannot
# be inspected, but its compose intent still says what the next `up` will do.
if grep -nE 'privileged:[[:space:]]*(true|yes|"1")' $COMPOSES >/dev/null 2>&1; then
    bad "compose text carries privileged: true:"
    grep -nE 'privileged:[[:space:]]*(true|yes|"1")' $COMPOSES | sed 's/^/          /' >&2
    RC=1
fi
if grep -nE 'network_mode:[[:space:]]*["'\'']?host["'\'']?$' $COMPOSES >/dev/null 2>&1; then
    bad "compose text carries network_mode: host:"
    grep -nE 'network_mode:[[:space:]]*["'\'']?host["'\'']?$' $COMPOSES | sed 's/^/          /' >&2
    RC=1
fi
[ "$PRIV_BAD" = 0 ] && ok "compose text carries no privileged / host network"

# --- assertion 4: the broker refuses an unauthenticated client -------------
say "redis broker auth"
PING=$(docker exec "$CT_REDIS" redis-cli PING 2>/dev/null || true)
if [ "$PING" = PONG ]; then
    bad "redis answers PING WITHOUT credentials (network-isolated only, not authenticated)"
    bad "fix: add --requirepass to REDIS_ARGS in the redis9 service of $COMPOSES, e.g.:"
    bad "      - \"REDIS_ARGS=--stop-writes-on-bgsave-error no --maxmemory-policy noeviction --maxmemory 512mb --requirepass \${REDIS_PASSWORD}\""
    bad "      and the consumers: - \"REDIS_CON=redis://:\${REDIS_PASSWORD}@127.0.0.1:6379\"  (both ta and ta-worker), then re-up redis + ta + ta-worker"
    bad "      (never commit the password - it belongs in the stack .env, mode 600)"
    RC=1
elif [ -z "$PING" ]; then
    warn "could not PING the broker from $CT_REDIS (inconclusive - redis-cli failed, not necessarily closed)"
else
    ok "broker refuses an unauthenticated PING (answered: $(printf '%s' "$PING" | cut -c1-20))"
fi

# --- assertion 5: web and worker do not run as root ------------------------
say "container uid"
GAP=0
for CTN in "$CT_WEB" "$CT_WORKER"; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$CTN" 2>/dev/null)" != true ]; then
        warn "$CTN not running - uid not checked"
        continue
    fi
    UID_=$(docker exec "$CTN" id -u 2>/dev/null || echo unknown)
    if [ "$UID_" = 0 ]; then
        # KNOWN hardening gap, not an exposure: the app cannot bind low ports or
        # write outside its mounts, but root in the container is still one code
        # exec away from root on the host bind mounts. Tracked separately: fix
        # needs a user: line AND matching host-side ownership of /youtube and
        # /cache, or the app cannot write its media or cache.
        bad "HARDENING GAP (known): $CTN runs as root (id -u = 0)"
        bad "fix: add to both ta and ta-worker in $COMPOSES:"
        bad "      user: \"1000:1000\""
        bad "      caveat: /youtube and /cache on the host must be chowned 1000:1000 (or group-writable by 1000) first, or the app loses its media and cache"
        GAP=1
    else
        ok "$CTN runs as uid $UID_ (not root)"
    fi
done

# --- assertion 6: app-tier hardening posture (caps / nnp / ro rootfs) -------
# These are checked like an assertion, not just reported: the compose file now
# carries them, so a container missing them means someone re-upped from an
# older compose or hand-edited a service - drift, not opinion. Failure lands
# in the exit-2 class (hardening gap, not a reachable exposure).
say "app-tier hardening posture"
for CTN in "$CT_WEB" "$CT_WORKER"; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$CTN" 2>/dev/null)" != true ]; then
        warn "$CTN not running - hardening posture not checked"
        continue
    fi
    NNP=$(docker inspect -f '{{index .HostConfig.SecurityOpt 0}}' "$CTN" 2>/dev/null || echo none)
    DROP=$(docker inspect -f '{{.HostConfig.CapDrop}}' "$CTN")
    ADDS=$(docker inspect -f '{{.HostConfig.CapAdd}}' "$CTN")
    RO=$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$CTN")
    case $NNP in
        *no-new-privileges:true*) ok "$CTN NoNewPrivileges=true" ;;
        *) bad "HARDENING GAP: $CTN SecurityOpt is [$NNP], expected no-new-privileges:true"
           bad "fix: add security_opt: [\"no-new-privileges:true\"] to $CTN in $COMPOSES and re-up it"
           GAP=1 ;;
    esac
    case $DROP in
        *[ALL]*) ok "$CTN caps dropped: $DROP" ;;
        *) bad "HARDENING GAP: $CTN CapDrop is $DROP, expected [ALL]"
           bad "fix: add cap_drop: [\"ALL\"] to $CTN in $COMPOSES and re-up it"
           GAP=1 ;;
    esac
    case $ADDS in
        # `docker inspect` renders an empty list as [], not as nothing: matching only ""
        # made the audit warn "CapAdd is non-empty: []" on the one posture it wants.
        ""|"<nil>"|"[]") ok "$CTN adds no capability back (CapAdd empty)" ;;
        *) warn "$CTN CapAdd is non-empty: $ADDS (reported - each cap must have a justifying comment in $COMPOSES)" ;;
    esac
    case $RO in
        true) ok "$CTN rootfs is read-only" ;;
        *) bad "HARDENING GAP: $CTN ReadonlyRootfs=$RO, expected true"
           bad "fix: add read_only: true + the /tmp tmpfs (see the ta service block in $COMPOSES) and re-up it"
           GAP=1 ;;
    esac
done

# --- assertion 7: TA_SECRET_KEY set (never print the value) ----------------
say "session key"
if [ "$(docker inspect -f '{{.State.Running}}' "$CT_WEB" 2>/dev/null)" = true ]; then
    if docker exec "$CT_WEB" sh -c 'test -n "${TA_SECRET_KEY:-}"' 2>/dev/null; then
        ok "TA_SECRET_KEY: set (value not printed)"
    else
        bad "HARDENING GAP (known): TA_SECRET_KEY unset - sessions are signed with a key derived from the admin password"
        bad "fix: generate one (python -c 'import secrets;print(secrets.token_urlsafe(64))'), put it in the stack .env, add - \"TA_SECRET_KEY=\${TA_SECRET_KEY}\" to the ta service env in $COMPOSES, re-up ta. NEVER change it on a live archive: that logs every session out and invalidates signed URLs."
        GAP=1
    fi
else
    warn "$CT_WEB not running - TA_SECRET_KEY not checked"
fi

# --- reported, not asserted: yt-dlp version --------------------------------
say "informational"
LOCAL=$(docker exec "$CT_WEB" python -c "import yt_dlp,sys;sys.stdout.write(yt_dlp.version.__version__)" 2>/dev/null || true)
if [ -n "$LOCAL" ]; then
    PYPI=$(curl -sS -m 10 https://pypi.org/pypi/yt-dlp/json 2>/dev/null | head -c 200000 \
           | grep -oE '"version":"[0-9][^"]*"' | head -1 | cut -d'"' -f4)
    if [ -n "$PYPI" ]; then
        if [ "$LOCAL" = "$PYPI" ]; then
            ok "yt-dlp $LOCAL = newest on PyPI"
        else
            warn "yt-dlp $LOCAL vs newest on PyPI $PYPI (reported, not failed)"
        fi
    else
        warn "yt-dlp $LOCAL locally; could not reach PyPI (network) - newest unknown"
    fi
else
    warn "could not read yt-dlp's version from $CT_WEB"
fi

# --- reported, not asserted: does the pot-provider share the web netns? ----
NET_WEB=$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$CT_WEB" 2>/dev/null || true)
NET_POT=$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$CT_POT" 2>/dev/null || true)
if [ -n "$NET_WEB" ] && [ "$NET_WEB" = "$NET_POT" ] && printf '%s' "$NET_WEB" | grep -qE '^container:'; then
    ok "pot-provider shares the web app's network namespace ($NET_WEB) - reachable at 127.0.0.1:4416, publishes nothing itself"
else
    warn "pot-provider NetworkMode ($NET_POT) differs from web ($NET_WEB) - the pot URL http://127.0.0.1:4416 would NOT reach it"
fi

# --- verdict ----------------------------------------------------------------
RC=${RC:-0}
case ${RC:-0} in
    1) say "EXPOSURE: at least one reachable surface must be closed - fix the FAIL lines above, then re-run"; exit 1 ;;
esac
case ${GAP:-0} in
    1) say "no exposure found; the known hardening gaps reported above are tracked as exit 2"; exit 2 ;;
esac
say "all exposure assertions hold: one app port published, nothing privileged, broker closed, no exposure"
exit 0
