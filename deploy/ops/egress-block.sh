#!/bin/sh
# Deny internet egress for a container network, enforced on the host.
#
# Why: a self-hosted service that only ever talks to the LAN -- a forge, a dashboard, a
# database -- often needs no route to the internet at all. A host firewall frequently cannot
# separate two containers that share the host's source address, so the split is enforced here,
# on the container's own subnet, through Docker's DOCKER-USER chain.
#
# Policy: allow every private destination (DNS, LAN services, sibling containers), drop the
# rest.
#
# Configuration, from deploy/ops/ops.env next to this script (git-ignored):
#   EGRESS_BLOCK_CONTAINER_PATTERN   space-separated globs matched against the names of a
#                                    network's attached containers, e.g. 'myapp-* *-db'
#                                    No pattern means nothing is enforced, by design.
#   EGRESS_BLOCK_PRIVATE_CIDRS       destinations always allowed
#                                    default: RFC1918, link-local, loopback, multicast
#
# Idempotent: re-running adds no duplicate rules.
# FRAGILITY, measured rather than theoretical: Docker FLUSHES the whole DOCKER-USER chain when
# a network is created or removed, so stopping or starting any container in the stack wipes
# these rules. That is why install-ops.sh runs this on a short cron.
#
#   ./egress-block.sh            enforce
#   ./egress-block.sh --show     print the current DOCKER-USER chain and exit
#   ./egress-block.sh --remove   remove this script's rules for those subnets

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck disable=SC1091
[ -f "$HERE/ops.env" ] && . "$HERE/ops.env"

PATTERNS=${EGRESS_BLOCK_CONTAINER_PATTERN:-}
PRIV=${EGRESS_BLOCK_PRIVATE_CIDRS:-"10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 127.0.0.0/8 224.0.0.0/4 255.255.255.255/32"}

IPT=$(command -v iptables 2>/dev/null || echo /usr/sbin/iptables)
DC=$(command -v docker 2>/dev/null || echo /usr/bin/docker)

case ${1:-} in
    --show) "$IPT" -S DOCKER-USER 2>/dev/null || { echo "no DOCKER-USER chain"; exit 1; }; exit 0 ;;
esac

[ -n "$PATTERNS" ] || {
    echo "EGRESS_BLOCK_CONTAINER_PATTERN is not set in ops.env -- nothing to enforce"
    exit 0
}

# Select networks by their ATTACHED CONTAINERS, never by network-name pattern: abandoned
# CI networks accumulate, and a name glob sweeps those in too. A network matters only if one
# of its containers matches.
NETS=""
for net in $("$DC" network ls --format '{{.Name}}' 2>/dev/null); do
    cts=$("$DC" network inspect "$net" --format '{{range .Containers}}{{.Name}} {{end}}' 2>/dev/null)
    [ -n "${cts# }" ] || continue
    hit=0
    for pat in $PATTERNS; do
        for ct in $cts; do
            # shellcheck disable=SC2254
            case $ct in $pat) hit=1; break ;; esac
        done
        [ "$hit" = 1 ] && break
    done
    [ "$hit" = 1 ] || continue
    for sub in $("$DC" network inspect "$net" --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null); do
        case $sub in *:*) continue ;; esac        # IPv4 only
        NETS="$NETS $sub"
    done
done

if [ -z "${NETS# }" ]; then
    echo "no network with a container matching '$PATTERNS' -- nothing to enforce"
    exit 0
fi

for s in $NETS; do
    if [ "${1:-}" = "--remove" ]; then
        "$IPT" -D DOCKER-USER -s "$s" -j DROP 2>/dev/null || true
        for d in $PRIV; do "$IPT" -D DOCKER-USER -s "$s" -d "$d" -j RETURN 2>/dev/null || true; done
        echo "removed: $s"
        continue
    fi
    if "$IPT" -C DOCKER-USER -s "$s" -j DROP 2>/dev/null; then
        echo "already enforced: $s"
        continue
    fi
    # Insert DROP first, then the RETURNs: each -I inserts at position 1, so the RETURNs
    # end up above the DROP and private destinations keep working.
    "$IPT" -I DOCKER-USER -s "$s" -j DROP
    for d in $PRIV; do
        "$IPT" -I DOCKER-USER -s "$s" -d "$d" -j RETURN
    done
    echo "enforced: $s -> internet DROP, private RETURN"
done
