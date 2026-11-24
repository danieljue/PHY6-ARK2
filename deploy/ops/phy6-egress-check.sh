#!/bin/sh
# PHY6: egress leak guard for the TubeArchivist stack.
#
# The archive must never talk to YouTube from the home IP. gluetun is a hard
# compose dependency, so a tunnel failure normally means nothing starts - but a
# container can also lose its namespace, or gluetun can come up "healthy" and
# still route directly. This checks the only thing that matters: the address
# the archive's traffic actually leaves from.
#
# BOTH TIERS ARE CHECKED, worker first. That ordering is not cosmetic: every
# YouTube request - yt-dlp, thumbnails, comments, subtitles - is issued by the
# celery worker (task/tasks.py), not by the web container. Probing only the web
# tier proved nothing about the process that actually scrapes, so a worker
# recreated without network_mode: service:vpn would scrape from the home IP
# forever while this script reported ok.
#
# Sequence on a detected leak:
#   1. restart the VPN namespace container
#   2. re-check after a short settle
#   3. if still leaking, STOP the leaking tier(s) - containment beats availability,
#      and the worker is stopped before the web container
#
# It deletes nothing and never edits config. Unknown (no answer from the IP
# service) is treated as inconclusive - it does not trigger a restart, because
# a broken check must not cause an outage.

set -u

CT_WEB=ta-v060
CT_WORKER=ta-v060-worker
PROBE="$CT_WORKER $CT_WEB"
VPN=ta-v060-vpn
HOME_IP_FILE=/root/.phy6-home-ip
STATE=/root/.phy6-egress
LOG=/root/phy6-egress.log
SETTLE=20

DC="$(command -v docker || echo /usr/bin/docker)"

log() {
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >>"$LOG"
}

if ! mkdir "$STATE.lock" 2>/dev/null; then
    exit 0
fi
trap 'rmdir "$STATE.lock" 2>/dev/null' EXIT

if [ ! -f "$HOME_IP_FILE" ]; then
    log "no $HOME_IP_FILE - cannot detect leaks, skipping"
    exit 0
fi
HOME_IP=$(cat "$HOME_IP_FILE")

# gluetun must be running; bring it back if not
if ! "$DC" inspect -f '{{.State.Running}}' "$VPN" 2>/dev/null | grep -q true; then
    log "CRITICAL: $VPN not running - starting it"
    "$DC" start "$VPN" >/dev/null 2>&1 || true
    sleep "$SETTLE"
fi

egress() {
    "$DC" exec "$1" curl -sS -m 12 https://api.ipify.org 2>/dev/null | tr -d '\r\n '
}

# Prints "container ip" for every tier whose traffic leaves from the home IP.
# Inconclusive tiers are logged and skipped, never treated as a leak.
find_leaks() {
    for c in $PROBE; do
        if ! "$DC" inspect -f '{{.State.Running}}' "$c" 2>/dev/null | grep -q true; then
            log "skip: $c not running"
            continue
        fi
        ip=$(egress "$c")
        if [ -z "$ip" ]; then
            log "inconclusive: $c produced no egress IP (tunnel-broken or IP service down)"
            continue
        fi
        if [ "$ip" = "$HOME_IP" ]; then
            printf '%s %s\n' "$c" "$ip"
        else
            log "ok: $c egress $ip"
        fi
    done
}

LEAKS=$(find_leaks)
if [ -z "$LEAKS" ]; then
    exit 0
fi

log "LEAK: $(printf '%s' "$LEAKS" | tr '\n' ' ')- restarting $VPN"
"$DC" restart "$VPN" >/dev/null 2>&1 || true
sleep "$SETTLE"

LEAKS=$(find_leaks)
if [ -z "$LEAKS" ]; then
    log "recovered: no tier is on the home IP after VPN restart"
    exit 0
fi

# Containment. Stop the leaking tiers only, worker first, and keep the other tier
# up so the archive stays readable.
for c in $PROBE; do
    case " $LEAKS " in
        *" $c "*) ;;                # not leaking, leave it running
        *) continue ;;
    esac
    log "CRITICAL: $c is still on the home IP - STOPPING it to contain"
    "$DC" stop "$c" >/dev/null 2>&1 || true
done
exit 0
