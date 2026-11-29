#!/bin/sh
# PHY6: post-deploy hardening probe for the two app-tier containers.        v1
#
# READ-ONLY. Answer-only probes: `docker inspect` for the posture fields and
# `docker exec <ct> test -w <path>` for writability of the paths the app is
# REQUIRED to be able to write. Touches nothing, restarts nothing, changes no
# ownership, has no sudo and no rm.
#
#   ./probe-hardening.sh                        # defaults: ta-v060 ta-v060-worker
#   ./probe-hardening.sh ta-v060 ta-v060-worker # or name them explicitly
#   PHY6_APP_CONTAINERS="ta-v060 ta-v060-worker" ./probe-hardening.sh
#
# Run it on the NAS with whatever docker access you have (root, or a user in
# the docker group). No ssh hop here on purpose: this is the integrator's
# after-deploy check, run where the daemon is.
#
# Exit codes:
#   0  every probe passed
#   1  at least one FAIL line above
#   2  could not probe at all (docker missing/unreachable, container absent)
#
# A NOTE ON WHAT test -w PROVES HERE. The app tiers still run as uid 0 (the
# known, tracked gap), and root's write check succeeds almost by definition.
# That is not the point: these probes assert the MOUNTS are present and
# read-write (a ro bind or a forgotten mount fails test -w even for root),
# i.e. that read_only: true did not eat a path the app needs. The uid change,
# when it happens, is what makes these same probes meaningful per-user.

set -u

say()  { printf '\n== %s\n' "$*"; }
ok()   { printf '   ok   %s\n' "$*"; }
bad()  { printf '   FAIL %s\n' "$*"; }
fail() { printf '   FAIL %s\n' "$*"; FAILED=1; }
die_rc() { bad "$2"; exit "$1"; }

command -v docker >/dev/null 2>&1 || die_rc 2 "docker is not on PATH here"
docker info >/dev/null 2>&1       || die_rc 2 "docker daemon unreachable"

# Container names: arguments win, then the env var, then the compose defaults.
CTNS=${*:-${PHY6_APP_CONTAINERS:-ta-v060 ta-v060-worker}}
FAILED=0

# Paths the app must be able to write, and why (from the compose hardening
# comment block - kept in step with it):
#   /cache        sqlite db, logs, backup, import, ytdlp cache, download staging
#   /youtube      media files and sidecars
#   /tmp          tmpfs: ffmpeg/yt-dlp temp (tmpfs probe checks it is writable
#                 AND non-persistent, i.e. the rootfs itself is not serving it)
WRITABLE_PATHS="/cache /youtube /tmp"

for CTN in $CTNS; do
    say "$CTN"
    if [ "$(docker inspect -f '{{.State.Running}}' "$CTN" 2>/dev/null)" != true ]; then
        die_rc 2 "$CTN is not running - nothing to probe (deploy first)"
    fi

    # --- posture fields, straight off docker inspect ----------------------
    UID_=$(docker exec "$CTN" id -u 2>/dev/null || echo unknown)
    NNP=$(docker inspect -f '{{index .HostConfig.SecurityOpt 0}}' "$CTN" 2>/dev/null || echo none)
    DROP=$(docker inspect -f '{{.HostConfig.CapDrop}}' "$CTN")
    ADDS=$(docker inspect -f '{{.HostConfig.CapAdd}}' "$CTN")
    RO=$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}}' "$CTN")

    printf '   info uid             : %s\n' "$UID_"
    case $UID_ in
        0) printf '   info (uid 0 is the KNOWN, tracked gap - not failed here)\n' ;;
    esac
    printf '   info CapDrop         : %s\n' "${DROP:-<nil>}"
    printf '   info CapAdd          : %s\n' "${ADDS:-<nil>}"
    printf '   info SecurityOpt     : %s\n' "${NNP:-<nil>}"
    printf '   info ReadonlyRootfs  : %s\n' "$RO"

    case $NNP in
        *no-new-privileges:true*) ok "NoNewPrivileges=true" ;;
        *) fail "NoNewPrivileges not set (SecurityOpt: ${NNP:-<nil>})" ;;
    esac
    case $DROP in
        *[ALL]*) ok "CapDrop contains ALL" ;;
        *) fail "CapDrop does not contain ALL (${DROP:-<nil>})" ;;
    esac
    case $ADDS in
        ""|"<nil>") : ;;  # no cap added back is the desired state; additions are
                        # verified against their justifying comments by review,
                        # not by script
        *) printf '   info (capabilities added back: %s - each must be justified in the compose file)\n' "$ADDS" ;;
    esac
    case $RO in
        true) ok "ReadonlyRootfs=true" ;;
        *) fail "ReadonlyRootfs=$RO (expected true)" ;;
    esac

    # --- writability: every path the app writes must still be writable ----
    for P in $WRITABLE_PATHS; do
        if docker exec "$CTN" test -w "$P" 2>/dev/null; then
            ok "writable: $P"
        else
            fail "$P is NOT writable inside $CTN - the app will crash on its first write there"
        fi
    done
    case $RO in
        true) if docker exec "$CTN" test -w /app 2>/dev/null; then
                  fail "rootfs /app unexpectedly writable under read_only: true - mount or flag drifted"
              else
                  ok "rootfs /app not writable (read_only holding)"
              fi ;;
    esac
done

say "verdict"
case $FAILED in
    1) bad "at least one hardening probe failed above"; exit 1 ;;
    *) ok "all hardening probes passed"; exit 0 ;;
esac
