#!/usr/bin/env bash
# Point the archive's egress at a VPN, once.
#
# It asks for the four things gluetun cannot guess, writes them to a mode-600 env file
# outside git, checks the file parses with compose, and optionally starts it. Nothing about
# a particular provider lives in the repository; this script only collects what the operator
# knows and keeps it out of git.
#
#   ./setup-vpn.sh                                  # prompted
#   ./setup-vpn.sh --provider mullvad --country NL --key-file ~/wg.conf
#   ./setup-vpn.sh --type openvpn --provider protonvpn
#
# WireGuard is the path this stack has been run with. openvpn sets the two variables
# gluetun expects and leaves the rest to it.
set -uo pipefail

say() { printf '%s\n' "$*"; }
ok() { printf '  ok    %s\n' "$*"; }
warn() { printf '  warn  %s\n' "$*" >&2; }
die() { printf '  FAIL  %s\n' "$*" >&2; exit 1; }

# --- where things are ----------------------------------------------------------------
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
COMPOSE=""
ENV_FILE=""
PROVIDER=""
COUNTRY=""
CITIES=""
VTYPE="wireguard"
KEY_FILE=""
START=0

while [ $# -gt 0 ]; do
    case "$1" in
        --provider) PROVIDER=$2; shift 2 ;;
        --country)  COUNTRY=$2; shift 2 ;;
        --cities)   CITIES=$2; shift 2 ;;
        --type)     VTYPE=$2; shift 2 ;;
        --key-file) KEY_FILE=$2; shift 2 ;;
        --env-file) ENV_FILE=$2; shift 2 ;;
        --compose)  COMPOSE=$2; shift 2 ;;
        --start)    START=1; shift ;;
        -h|--help)  sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) die "unknown argument: $1" ;;
    esac
done

# The compose file that carries the vpn service: prefer the stack's copy next to us, then
# the repo's tracked one (a stack that has not been set up yet).
if [ -z "$COMPOSE" ]; then
    for candidate in "$HERE/../compose-v060-vpn.yaml" "$REPO/deploy/compose-v060-vpn.yaml"; do
        [ -f "$candidate" ] && { COMPOSE=$candidate; break; }
    done
fi
[ -n "$COMPOSE" ] && [ -f "$COMPOSE" ] || die "no compose-v060-vpn.yaml found; pass --compose PATH"

# Default target is the stack's own .env, which compose reads automatically. It is the file
# that must never be in git.
[ -n "$ENV_FILE" ] || ENV_FILE="$(cd "$(dirname "$COMPOSE")" && pwd)/.env"

# --- refuse to write secrets into a tracked file -------------------------------------
# The whole point is that the key stays out of the repository. If the target is tracked,
# stop before writing a single byte.
if git -C "$(dirname "$ENV_FILE")" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    if git -C "$(dirname "$ENV_FILE")" ls-files --error-unmatch "$(basename "$ENV_FILE")" \
        >/dev/null 2>&1; then
        die "$ENV_FILE is tracked by git - refusing to write a key into it"
    fi
fi

# --- ask ------------------------------------------------------------------------------
if [ -z "$PROVIDER" ]; then
    say ""
    say "Which VPN provider? Use the slug gluetun knows (mullvad, protonvpn, windscribe,"
    say "airvpn, cyberghost, expressvpn, ipvanish, nordvpn, purevpn, privado, custom ...)."
    printf 'provider: '
    read -r PROVIDER
fi
[ -n "$PROVIDER" ] || die "a provider is required"

case "$VTYPE" in
    wireguard|openvpn) ;;
    *) die "type must be wireguard or openvpn" ;;
esac

if [ -z "$COUNTRY" ]; then
    printf 'country (two-letter code or name, empty for any): '
    read -r COUNTRY
fi

KEY=""
ADDRESSES=""
OVPN_USER=""
OVPN_PASS=""

if [ "$VTYPE" = "wireguard" ]; then
    if [ -n "$KEY_FILE" ]; then
        [ -r "$KEY_FILE" ] || die "cannot read $KEY_FILE"
        # Accept either a bare key or a whole WireGuard config pasted from the provider.
        KEY=$(sed -n 's/^[[:space:]]*PrivateKey[[:space:]]*=[[:space:]]*//p' "$KEY_FILE" | head -1)
        [ -n "$KEY" ] || KEY=$(head -1 "$KEY_FILE" | tr -d '[:space:]')
        ADDRESSES=$(sed -n 's/^[[:space:]]*Address[[:space:]]*=[[:space:]]*//p' "$KEY_FILE" | head -1 | cut -d, -f1 | tr -d ' ')
    else
        printf 'WireGuard private key (input hidden): '
        read -rs KEY
        printf '\n'
        printf 'interface address if your provider gives one (empty to skip): '
        read -r ADDRESSES
    fi

    # A key is 44 base64 characters ending in '='. Anything else is usually a pasted API
    # token or a truncated line, and saying so now beats a tunnel that silently fails.
    if ! printf '%s' "$KEY" | grep -qE '^[A-Za-z0-9+/]{43}=$'; then
        warn "that does not look like a WireGuard private key (expected 44 chars, base64, ending '=')"
        printf 'use it anyway? [y/N] '
        read -r answer
        [ "$answer" = "y" ] || [ "$answer" = "Y" ] || die "aborted"
    fi
else
    printf 'OpenVPN username: '
    read -r OVPN_USER
    printf 'OpenVPN password (input hidden): '
    read -rs OVPN_PASS
    printf '\n'
fi

# --- write, without clobbering what is already there ---------------------------------
umask 077
touch "$ENV_FILE" || die "cannot create $ENV_FILE"

set_key() {
    # Replace the first matching KEY= line, or append. Values are written verbatim; these
    # are env-file values, not shell code.
    _k=$1; _v=$2
    if grep -qE "^${_k}=" "$ENV_FILE"; then
        # awk avoids sed's delimiter trouble with characters that appear in keys. The value
        # travels in the ENVIRONMENT, not in -v: an argv is readable in ps and
        # /proc/<pid>/cmdline, and a WireGuard private key in a process listing is the exact
        # leak this script exists to prevent.
        if ! K="$_k" V="$_v" awk 'BEGIN{k=ENVIRON["K"]; v=ENVIRON["V"]; done=0}
            $0 ~ "^"k"=" && !done {print k"="v; done=1; next}
            {print}' "$ENV_FILE" > "$ENV_FILE.tmp"; then
            rm -f "$ENV_FILE.tmp"
            die "could not rewrite $ENV_FILE for $_k"
        fi
        mv "$ENV_FILE.tmp" "$ENV_FILE" || die "could not replace $ENV_FILE"
        grep -qE "^${_k}=" "$ENV_FILE" || die "$_k did not land in $ENV_FILE"
    else
        printf '%s=%s\n' "$_k" "$_v" >> "$ENV_FILE" || die "cannot append $_k to $ENV_FILE"
    fi
}

set_key VPN_SERVICE_PROVIDER "$PROVIDER"
set_key VPN_TYPE "$VTYPE"
set_key VPN_SERVER_COUNTRIES "$COUNTRY"
[ -n "$CITIES" ] && set_key VPN_SERVER_CITIES "$CITIES"
set_key WIREGUARD_PRIVATE_KEY "$KEY"
set_key WIREGUARD_ADDRESSES "$ADDRESSES"
# Only written when they came from a prompt: the shipped compose does not pass these,
# because an empty OPENVPN_USER is a value, and gluetun would try to use it.
[ -n "$OVPN_USER" ] && set_key OPENVPN_USER "$OVPN_USER"
[ -n "$OVPN_PASS" ] && set_key OPENVPN_PASSWORD "$OVPN_PASS"

chmod 600 "$ENV_FILE" || die "could not chmod 600 $ENV_FILE"
ok "wrote $ENV_FILE (mode $(stat -c '%a' "$ENV_FILE" 2>/dev/null || echo 600))"

# --- prove it parses before anything is started --------------------------------------
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    if docker compose -f "$COMPOSE" --env-file "$ENV_FILE" config -q 2>/tmp/vpn-config.err; then
        ok "compose accepts the file"
    else
        sed 's/^/        /' /tmp/vpn-config.err >&2
        die "compose rejected the file - nothing was started"
    fi
else
    warn "docker compose not available here; skipped the parse check"
fi

if [ "$VTYPE" = "openvpn" ]; then
    warn "the shipped compose passes no OpenVPN variables - add these two lines to the"
    warn "vpn service's environment before starting, or gluetun will not see the login:"
    warn '    - "OPENVPN_USER=${OPENVPN_USER:-}"'
    warn '    - "OPENVPN_PASSWORD=${OPENVPN_PASSWORD:-}"'
fi

if [ "$START" = "1" ]; then
    say ""
    say "starting the stack (nothing is reachable until the tunnel is up)..."
    docker compose -f "$COMPOSE" --env-file "$ENV_FILE" up -d || die "compose up failed"
    "$HERE/vpn-check.sh" || die "the tunnel did not come up cleanly"
else
    say ""
    say "next:"
    say "  docker compose -f $COMPOSE --env-file $ENV_FILE up -d"
    say "  $HERE/vpn-check.sh"
fi
