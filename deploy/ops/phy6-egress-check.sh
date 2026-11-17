#!/bin/sh
# PHY6: egress leak guard for the TubeArchivist stack.
#
# The archive must never talk to YouTube from the home IP. gluetun is a hard
# compose dependency, so a tunnel failure normally means nothing starts - but a
# container can also lose its namespace, or gluetun can come up "healthy" and
# still route directly. This checks the only thing that matters: the address
# the archive's traffic actually leaves from.
#
# Sequence on a detected leak:
#   1. restart the VPN namespace container
#   2. re-check after a short settle
#   3. if still leaking, STOP the archive (containment beats availability)
#
# It deletes nothing and never edits config. Unknown (no answer from the IP
# service) is treated as inconclusive - it does not trigger a restart, because
# a broken check must not cause an outage.

set -u

CT=ta-v060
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
    "$DC" exec "$CT" curl -sS -m 12 https://api.ipify.org 2>/dev/null | tr -d '\r\n '
}

ip=$(egress)

if [ -z "$ip" ]; then
    log "inconclusive: archive produced no egress IP (tunnel-broken or IP service down)"
    exit 0
fi

if [ "$ip" != "$HOME_IP" ]; then
    log "ok: egress $ip"
    exit 0
fi

log "LEAK: archive egress is the home IP ($ip) - restarting $VPN"
"$DC" restart "$VPN" >/dev/null 2>&1 || true
sleep "$SETTLE"

ip=$(egress)
if [ -n "$ip" ] && [ "$ip" != "$HOME_IP" ]; then
    log "recovered: egress now $ip after VPN restart"
    exit 0
fi

log "CRITICAL: still leaking (egress=${ip:-none}) - STOPPING $CT to contain"
"$DC" stop "$CT" >/dev/null 2>&1 || true
exit 0
