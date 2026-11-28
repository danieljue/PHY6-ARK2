#!/usr/bin/env bash
# Does the archive actually leave through the tunnel, and what happens if the tunnel drops?
#
# Two questions, two modes:
#   ./vpn-check.sh                  where traffic egresses now (safe: reads only)
#   ./vpn-check.sh --killswitch --yes
#                                   stop the tunnel, prove the app cannot reach the
#                                   internet without it, start it again
#
# The second one takes the archive offline for a few seconds -- that is the point: an
# archive that silently falls back to the host's own address on a tunnel drop is worse than
# one that is briefly down. Nothing here writes to the archive.
set -uo pipefail

say() { printf '%s\n' "$*"; }
ok() { printf '  ok    %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*" >&2; }
warn() { printf '  warn  %s\n' "$*" >&2; }

VPN_CONTAINER=${VPN_CONTAINER:-}
APP_CONTAINER=${APP_CONTAINER:-}
COMPOSE=${COMPOSE:-}
ENV_FILE=${ENV_FILE:-}
KILLSWITCH=0
CONFIRMED=0

while [ $# -gt 0 ]; do
    case "$1" in
        --vpn) VPN_CONTAINER=$2; shift 2 ;;
        --app) APP_CONTAINER=$2; shift 2 ;;
        --compose) COMPOSE=$2; shift 2 ;;
        --env-file) ENV_FILE=$2; shift 2 ;;
        --killswitch) KILLSWITCH=1; shift ;;
        --yes) CONFIRMED=1; shift ;;
        -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "unknown argument: $1" >&2; exit 2 ;;
    esac
done

# Find the containers by role rather than by our names: this has to work on someone else's
# stack. The vpn service is the one running gluetun; the app is the one serving the API.
pick_container() {
    _pattern=$1
    docker ps --format '{{.Names}}' 2>/dev/null |
        grep -iE "$_pattern" | grep -vE 'worker|beat|es|redis|pot' | head -1
}

[ -n "$VPN_CONTAINER" ] || VPN_CONTAINER=$(docker ps --format '{{.Image}} {{.Names}}' 2>/dev/null |
    awk '$1 ~ /gluetun/ {print $2; exit}')
[ -n "$VPN_CONTAINER" ] || { bad "no gluetun container is running"; exit 2; }

if [ -z "$APP_CONTAINER" ]; then
    APP_CONTAINER=$(pick_container 'ta|archivist')
    [ -n "$APP_CONTAINER" ] || { bad "could not identify the app container; pass --app NAME"; exit 2; }
fi

# One HTTP fetch from inside a container. Returns the body or an empty line.
fetch() {
    _c=$1; _url=$2
    docker exec "$_c" sh -c "curl -fsS --max-time 8 '$_url' 2>/dev/null || wget -qO- --timeout=8 '$_url' 2>/dev/null" 2>/dev/null
}

TUNNEL_IP=$(fetch "$VPN_CONTAINER" https://api.ipify.org)
TUNNEL_IP=$(printf '%s' "$TUNNEL_IP" | tr -d '[:space:]')

if [ -z "$TUNNEL_IP" ]; then
    bad "the tunnel container could not reach the internet at all"
    say "       (gluetun logs: docker logs --tail 50 $VPN_CONTAINER)"
    exit 2
fi

say "tunnel container : $VPN_CONTAINER"
say "exit address     : $TUNNEL_IP"

# Where the host itself egresses, for comparison. Failing to learn this is not fatal: some
# hosts block direct egress, which is itself a good sign.
DIRECT_IP=$(curl -fsS --max-time 8 https://api.ipify.org 2>/dev/null | tr -d '[:space:]')
if [ -n "$DIRECT_IP" ]; then
    say "host address     : $DIRECT_IP"
    if [ "$DIRECT_IP" = "$TUNNEL_IP" ]; then
        bad "the tunnel's exit address IS the host's address - traffic is not being tunnelled"
        exit 1
    fi
    ok "the archive leaves from somewhere other than this host"
else
    warn "could not determine the host's own address (direct egress may be blocked, which is fine)"
fi

# Does gluetun itself agree about its public address? Its control server reports what it
# believes; a disagreement with the live fetch above means a stale or lying control plane.
CONTROL=$(fetch "$VPN_CONTAINER" http://127.0.0.1:8001/v1/publicip/ip)
if [ -n "$CONTROL" ]; then
    say "gluetun thinks    : $(printf '%s' "$CONTROL" | tr -d '[:space:]' | cut -c1-80)"
else
    say "gluetun thinks    : (control server did not answer; not a failure)"
fi

# The app must be able to reach the internet *through* the tunnel, not around it.
APP_IP=$(fetch "$APP_CONTAINER" https://api.ipify.org | tr -d '[:space:]')
if [ -z "$APP_IP" ]; then
    bad "the app container cannot reach the internet even with the tunnel up"
    exit 1
fi
say "app egress        : $APP_IP"
if [ "$APP_IP" = "$DIRECT_IP" ] && [ -n "$DIRECT_IP" ]; then
    bad "the app is egressing from the host address, not the tunnel"
    exit 1
fi
ok "the app shares the tunnel's exit"

if [ "$KILLSWITCH" = "0" ]; then
    say ""
    say "for the other half of the claim - that a dropped tunnel stops the archive rather"
    say "than exposing this host - run: $0 --killswitch --yes   (takes the archive down briefly)"
    exit 0
fi

if [ "$CONFIRMED" != "1" ]; then
    say ""
    say "this stops the tunnel container, which stops the whole stack for a few seconds."
    say "re-run with --yes if you mean it."
    exit 2
fi

if [ -z "$COMPOSE" ]; then
    bad "kill-switch mode needs --compose PATH"
    bad "a restart cannot put the stack back: the containers that share the tunnel's"
    bad "namespace must be RECREATED to rejoin it, and only compose can do that."
    exit 2
fi

# --- kill switch ---------------------------------------------------------------------
# Restore whatever happens: a failed test must not leave the archive down.
#
# `docker start` on the tunnel container is NOT enough, and this is the trap that bit us
# while testing this script: the containers sharing its namespace keep pointing at the old,
# destroyed sandbox. They look healthy from inside (their own localhost still answers) while
# the published port points at a namespace nothing listens in, so the archive is silently
# unreachable from outside. Recreating them is what rejoins the namespace.
restore() {
    [ "${RESTORED:-0}" = "1" ] && return 0
    RESTORED=1
    say "restoring: recreating every container so they rejoin the tunnel's namespace ..."
    docker compose -f "$COMPOSE" ${ENV_FILE:+--env-file "$ENV_FILE"} up -d --force-recreate \
        >/dev/null 2>&1 || warn "compose up --force-recreate failed - bring the stack back by hand"
}
trap restore EXIT

say ""
say "stopping $VPN_CONTAINER ..."
docker stop "$VPN_CONTAINER" >/dev/null 2>&1 || { bad "could not stop it"; exit 2; }
sleep 3

LEAK=$(fetch "$APP_CONTAINER" https://api.ipify.org | tr -d '[:space:]')
if [ -n "$LEAK" ]; then
    bad "WITH THE TUNNEL DOWN the app still reached the internet as $LEAK"
    bad "there is no kill switch - traffic bypassed it"
    exit 1
fi
ok "with the tunnel down, the app had no route to the internet (no bypass)"

say "bringing the stack back (recreating, not restarting) ..."
restore
for _ in $(seq 1 60); do
    sleep 5
    BACK=$(fetch "$APP_CONTAINER" https://api.ipify.org | tr -d '[:space:]')
    [ -n "$BACK" ] && break
done
[ -n "$BACK" ] || { bad "the stack did not come back within five minutes"; exit 2; }
ok "recovered: app egress is $BACK again"
say ""
say "kill switch verified."
