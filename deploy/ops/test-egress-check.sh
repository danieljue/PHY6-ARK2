#!/bin/bash
# Offline harness for phy6-egress-check.sh. Run on any host with bash:
#
#   bash deploy/ops/test-egress-check.sh deploy/ops/phy6-egress-check.sh
#
# Docker and curl are replaced by shims in a scratch dir, so this never touches a
# container, a network, or /root. It exercises the failure that took the archive down:
# a single address match - from a stale /root/.phy6-home-ip, or one odd answer from the
# IP service - must not stop a tier, because unless-stopped containers do not come back
# on their own.
set -u
SCRIPT=${1:?usage: test-egress-check.sh <path to phy6-egress-check.sh>}
T=$(mktemp -d "${TMPDIR:-/tmp}/egresstest.XXXXXX")
BIN="$T/bin"; mkdir -p "$BIN"
pass=0; fail=0
ok()  { printf '  PASS  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf '  FAIL  %s\n' "$1"; fail=$((fail+1)); }

# --- shims -----------------------------------------------------------------
cat >"$BIN/curl" <<EOF
#!/bin/sh
cat "$T/host_ip" 2>/dev/null
EOF

cat >"$BIN/docker" <<EOF
#!/bin/sh
T="$T"
case "\$1" in
  inspect)
    n=\$4
    [ "\$(cat "\$T/run_\$n" 2>/dev/null)" = 1 ] && echo true || echo false
    exit 0 ;;
  exec)
    c=\$2
    if [ -f "\$T/seq_\$c" ]; then
      i=\$(cat "\$T/count_\$c" 2>/dev/null || echo 0)
      i=\$((i + 1))
      echo "\$i" >"\$T/count_\$c"
      sed -n "\${i}p" "\$T/seq_\$c"
    else
      cat "\$T/ip_\$c" 2>/dev/null
    fi
    exit 0 ;;
  restart|start)
    n=\$2; echo 1 >"\$T/run_\$n"; echo "\$1 \$n" >>"\$T/actions"; exit 0 ;;
  stop)
    n=\$2; echo 0 >"\$T/run_\$n"; echo "stop \$n" >>"\$T/actions"; exit 0 ;;
esac
exit 0
EOF
chmod +x "$BIN/curl" "$BIN/docker"
export PATH="$BIN:$PATH"

seq_for() {   # successive probes of one container read successive lines
    c=$1; shift
    : >"$T/seq_$c"
    for l in "$@"; do printf '%s\n' "$l" >>"$T/seq_$c"; done
}

reset() {
    rm -f "$T"/run_* "$T"/ip_* "$T"/seq_* "$T"/count_* "$T"/actions "$T"/home_ip
    rm -rf "$T/state" "$T/state.lock" "$T/log"
    echo 1 >"$T/run_ta-v060"
    echo 1 >"$T/run_ta-v060-worker"
    echo 1 >"$T/run_ta-v060-vpn"
    echo 192.0.2.77 >"$T/ip_ta-v060"
    echo 192.0.2.77 >"$T/ip_ta-v060-worker"
    echo 203.0.113.5 >"$T/host_ip"
    : >"$T/actions"
}
run_check() {
    HOME_IP_FILE="$T/home_ip" STATE="$T/state" LOG="$T/log" SETTLE=0 \
        EGRESS_CONFIRM="${1:-3}" sh "$SCRIPT"
}

echo "== A: stale cache, tiers on the VPN -> no action"
reset
echo 198.51.100.9 >"$T/home_ip"
run_check 3 >/dev/null
grep -q 'stale' "$T/log" && ok "stale home-ip cache is reported" || bad "stale cache not reported"
[ -s "$T/actions" ] && bad "acted with no leak: $(cat "$T/actions")" || ok "nothing was stopped or restarted"
[ -f "$T/state.strikes" ] && bad "strike recorded with no leak" || ok "no strike recorded"

echo "== B: no cache file at all, tiers on the VPN -> no action"
reset
run_check 3 >/dev/null
[ -s "$T/actions" ] && bad "acted without a cache file" || ok "nothing was stopped or restarted"

echo "== C: one odd answer that does not repeat -> warn only"
reset
echo 203.0.113.5 >"$T/home_ip"
seq_for ta-v060-worker 203.0.113.5 192.0.2.77
run_check 3 >/dev/null
grep -q 'did not repeat' "$T/log" && ok "single-answer suspect was not confirmed" || bad "single-answer suspect was acted on"
[ -s "$T/actions" ] && bad "acted on an unconfirmed answer: $(cat "$T/actions")" || ok "nothing stopped or restarted"

echo "== D: persistent leak, CONFIRM=2 -> strike 1 warns, strike 2 contains"
reset
echo 203.0.113.5 >"$T/home_ip"
echo 203.0.113.5 >"$T/ip_ta-v060-worker"
run_check 2 >/dev/null
grep -q 'strike 1/2' "$T/log" && ok "first confirmed leak warns, does not stop" || bad "strike 1 not recorded"
grep -q '^stop ' "$T/actions" && bad "stopped on the first confirmed run" || ok "nothing stopped on strike 1"
[ -f "$T/state.strikes" ] && ok "strike counter persisted" || bad "strike counter not persisted"

run_check 2 >/dev/null
grep -q 'stop ta-v060-worker' "$T/actions" && ok "strike 2 stops the leaking tier" || bad "did not stop the leaking tier"
grep -q 'stop ta-v060$' "$T/actions" && bad "stopped the web tier too" || ok "the clean web tier was left running"
grep -qx 'ta-v060-worker' "$T/state.stopped" 2>/dev/null && ok "stopped tier is recorded for recovery" || bad "stopped tier not recorded"

echo "== E: recovery -> the stopped tier is started again"
reset
mkdir -p "$T/state"
printf 'ta-v060-worker\n' >"$T/state.stopped"
echo 0 >"$T/run_ta-v060-worker"
echo 192.0.2.77 >"$T/ip_ta-v060-worker"
run_check 2 >/dev/null
grep -q 'start ta-v060-worker' "$T/actions" && ok "a clean run restarts what the guard stopped" || bad "stopped tier was never restarted"
[ -f "$T/state.stopped" ] && bad "stopped marker survived recovery" || ok "stopped marker cleared"
grep -q 'recovered' "$T/log" && ok "recovery is logged" || bad "recovery not logged"

echo "== F: recovery finds the restarted tier still leaking -> contains again"
reset
mkdir -p "$T/state"
printf 'ta-v060-worker\n' >"$T/state.stopped"
echo 0 >"$T/run_ta-v060-worker"
echo 203.0.113.5 >"$T/ip_ta-v060-worker"
run_check 2 >/dev/null
grep -q 'stop ta-v060-worker' "$T/actions" && ok "a leaking restarted tier is stopped again" || bad "leak survived recovery"
grep -qx 'ta-v060-worker' "$T/state.stopped" && ok "it stays recorded as stopped" || bad "marker lost after re-containment"

echo "== G: recovery, one odd answer after the restart -> tiers stay up"
reset
mkdir -p "$T/state"
printf 'ta-v060-worker\n' >"$T/state.stopped"
echo 0 >"$T/run_ta-v060-worker"
seq_for ta-v060-worker 203.0.113.5 192.0.2.77
run_check 2 >/dev/null
grep -q '^stop ' "$T/actions" && bad "stopped a tier on an unconfirmed recovery answer" || ok "an unconfirmed recovery answer stops nothing"
[ -f "$T/state.stopped" ] && bad "marker kept after an unconfirmed answer" || ok "marker cleared, the guard no longer holds it"

echo "== H: nothing conclusive anywhere -> do nothing"
reset
rm -f "$T/host_ip"
run_check 2 >/dev/null
grep -q 'inconclusive' "$T/log" && ok "inconclusive run is logged" || bad "inconclusive run not logged"
[ -s "$T/actions" ] && bad "acted on an inconclusive run" || ok "nothing stopped"

echo
echo "  $pass passed, $fail failed"
[ "$fail" -eq 0 ] && rm -rf "$T" || echo "  scratch kept: $T"
[ "$fail" -eq 0 ]
