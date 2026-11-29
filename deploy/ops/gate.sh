#!/usr/bin/env bash
# The gate: run the backend suite and the lint inside the app image, from a Windows
# checkout, without touching the running stack.
#
#   PHY6_SSH_HOST=<nas-host> deploy/ops/gate.sh                     # everything
#   PHY6_SSH_HOST=<nas-host> deploy/ops/gate.sh backend/ui/tests/test_src/test_words.py
#
# Rules, each of which this script used to break:
#
#   1. NO ROOT IN THE FILESYSTEM PATH. The app image runs as uid 0 (unhardened -- the one
#      open item in README-exposure.md), so the first version ran a root container against a
#      bind mount and needed `sudo chmod 777` to let it write. That is backwards: it widened
#      permissions to accommodate root instead of removing the need. The container now runs
#      with `--user <ssh uid>:<ssh gid>`, so every file it writes is owned by a person, and
#      the cleanup is an unprivileged `rm` on a directory that person created.
#   2. SUDO, WHERE IT IS UNAVOIDABLE, REACHES ONLY THE DAEMON. This host does not let the
#      ssh user talk to /var/run/docker.sock (verified: "permission denied ... connect:
#      permission denied"), so `sudo -n docker run` is the minimum. It is used for nothing
#      else: no sudo to create, copy, chmod, or delete a path. If the host ever grants the
#      user docker access, the script silently stops using sudo -- probe, do not assume.
#   3. NOTHING IS DELETED THAT THIS SCRIPT DID NOT CREATE. The stage comes from `mktemp -d`
#      under a dedicated parent, and the one removal is guarded three ways: it must exist,
#      it must sit directly under that parent, and it must end in six mktemp characters.
#      There is no recursive delete on a hand-chosen variable -- that is how a test gate
#      becomes an incident.
#   4. THE STAGE IS NOT IN /tmp. /tmp is shared and world-writable and full of things this
#      script does not own. It lives in ~/phy6-gate/, mode 700, which exists only for this.
#   5. LINT RUNS FROM THE REPO ROOT, because .flake8's `per-file-ignores` name paths as
#      `backend/...`. Running the lint from inside `backend/` silently discards every one of
#      those entries, which reads as a pass and surfaces later as a page of C901s.
#
# Exit status is the gate's own, never a pipe's.
set -uo pipefail

HERE=$(cd -- "$(dirname -- "$0")" && pwd) || exit 1
REPO=$(cd -- "$HERE/../.." && pwd) || exit 1
SSH_HOST=${PHY6_SSH_HOST:-}
IMAGE=${PHY6_IMAGE:-phy6-ark2:1.0.0}
GATE_IMAGE=${PHY6_GATE_IMAGE:-phy6-ark2:gate}
STAGE_PARENT=${PHY6_GATE_HOME:-phy6-gate}
TARGETS=("$@")

if [ -z "$SSH_HOST" ]; then
    echo "gate: set PHY6_SSH_HOST to the Docker host that holds $IMAGE" >&2
    exit 3
fi

cd "$REPO" || { echo "gate: no repo at $REPO" >&2; exit 1; }

# --- who we are, and how we reach the daemon --------------------------------------------
IDS=$(ssh "$SSH_HOST" 'printf "%s %s %s\n" "$(id -u)" "$(id -g)" "$HOME"') || {
    echo "gate: cannot reach $SSH_HOST" >&2
    exit 3
}
read -r RUN_UID RUN_GID REMOTE_HOME <<<"$IDS"

if [ "$RUN_UID" = "0" ]; then
    echo "gate: refusing to run as root on $SSH_HOST -- use an unprivileged ssh user" >&2
    exit 3
fi

# Probe rather than assume: `docker` if the socket is open to us, otherwise the narrowest
# sudo that works -- and -n, so it fails instead of hanging on a password prompt.
DK=$(ssh "$SSH_HOST" 'docker info >/dev/null 2>&1 && echo docker || echo "sudo -n docker"')
case "$DK" in
    docker|"sudo -n docker") : ;;
    *) echo "gate: unexpected docker invocation: $DK" >&2; exit 3 ;;
esac
[ "$DK" = docker ] || echo "gate: using 'sudo -n docker' (the socket is not open to $(whoami)@$SSH_HOST)"

STAGE_PARENT_ABS="$REMOTE_HOME/$STAGE_PARENT"
STAGE=$(ssh "$SSH_HOST" "mkdir -p '$STAGE_PARENT_ABS' && chmod 700 '$STAGE_PARENT_ABS' && \
    mktemp -d '$STAGE_PARENT_ABS/run.XXXXXX'") || {
    echo "gate: could not create a staging directory" >&2
    exit 3
}

# --- the guard --------------------------------------------------------------------------
# Three independent conditions before anything is removed, in one place so an early exit
# still goes through it. An unmatched path is reported, never deleted.
case "$STAGE" in
    "$STAGE_PARENT_ABS"/run.??????) : ;;
    *)
        echo "gate: refusing an unexpected staging path: $STAGE" >&2
        exit 3
        ;;
esac

cleanup() {
    status=$?
    case "$STAGE" in
        "$STAGE_PARENT_ABS"/run.??????)
            # Every test of a remote path has to run remotely. `[ -d "$STAGE" ]` here would be
            # evaluated by the Windows shell, where the NAS mount does not exist, so the guard
            # would answer "not there" and skip the removal without saying anything -- which
            # is exactly how two stage directories survived a whole afternoon of runs.
            out=$(ssh "$SSH_HOST" "if [ -d '$STAGE' ]; then rm -rf -- '$STAGE' && echo removed; \
                else echo 'already gone'; fi" 2>&1)
            case "$out" in
                removed|"already gone") : ;;
                *) echo "gate: cleanup of $STAGE returned: ${out:-nothing}" >&2 ;;
            esac
            ;;
        *) echo "gate: not removing $STAGE -- it does not match the stage pattern" >&2 ;;
    esac
    return "$status"
}
trap cleanup EXIT

# --- the toolchain, baked once -----------------------------------------------------------
# Installed per run, this cost a pip resolve every invocation and needed write access to
# site-packages -- which is the pressure that made root look necessary. Baked once instead,
# into a disposable image derived from the app image.
if ! ssh "$SSH_HOST" "$DK image inspect '$GATE_IMAGE' >/dev/null 2>&1"; then
    echo "gate: building $GATE_IMAGE once (test tooling on top of $IMAGE)"
    printf 'FROM %s\nRUN pip install --no-cache-dir pytest pytest-django pytest-xdist "black==26.10.1" flake8 "isort==9.0.2"\n' \
        "$IMAGE" | ssh "$SSH_HOST" "$DK build -q -t '$GATE_IMAGE' -" >/dev/null || {
        echo "gate: could not build $GATE_IMAGE" >&2
        exit 3
    }
elif ! ssh "$SSH_HOST" "$DK run --rm '$GATE_IMAGE' python -c 'import xdist, isort' >/dev/null 2>&1"; then
    # Image exists but predates pytest-xdist or isort: rebuild it on top, same recipe.
    echo "gate: rebuilding $GATE_IMAGE (its test toolchain is out of date)"
    printf 'FROM %s\nRUN pip install --no-cache-dir pytest pytest-django pytest-xdist "black==26.10.1" flake8 "isort==9.0.2"\n' \
        "$IMAGE" | ssh "$SSH_HOST" "$DK build -q -t '$GATE_IMAGE' -" >/dev/null || {
        echo "gate: could not rebuild $GATE_IMAGE" >&2
        exit 3
    }
fi

# --- stage the tree ---------------------------------------------------------------------
# CRLF is the normal state of a Windows checkout; the tools count \r and report phantom
# findings. Normalised once here rather than eighteen times in the tests.
# `assets/BRAND.md` and the swatch strip it generates ride along because the palette guard
# compares them against the theme stylesheets; the rest of assets/ is images the tests never
# open, and staging a megabyte of them per run would buy nothing.
tar --exclude='__pycache__' --exclude='*.pyc' -cf - backend pytest.ini .flake8 \
  assets/BRAND.md assets/phy6-ark2-palette.svg 2>/dev/null | ssh "$SSH_HOST" "
  set -e
  tar -xf - -C '$STAGE'
  find '$STAGE' -name '*.py' -print0 | xargs -0 -r sed -i 's/\r\$//'
" || {
    echo "gate: could not stage the tree" >&2
    exit 3
}

if [ "${#TARGETS[@]}" -eq 0 ]; then
    PYARGS=backend
    LINT=backend
else
    PYARGS="${TARGETS[*]}"
    LINT="${TARGETS[*]}"
fi

# --user is the point: the container writes into the stage as the ssh user, so the result is
# owned by a person rather than by root, and removing it needs no privilege at all. --tmpfs
# gives Django's sqlite and anything else a private writable /tmp (sized for a full xdist
# run of ~72 workers); PYTHONDONTWRITEBYTECODE and -p no:cacheprovider keep the source tree
# itself untouched.
#
# pytest-xdist is fail-open: when it is importable the suite runs `-n auto`, otherwise
# serial. The mode is printed either way. The import check runs remotely and its dollars
# are escaped, so it is the CONTAINER's python that answers, never the local one.
#
# Exit status: pytest/black/flake8/isort each run to a file first, so the pipe into tail
# cannot eat the exit code (dash has no PIPESTATUS). The gate fails if any of them did.
ssh "$SSH_HOST" "$DK run --rm --user '$RUN_UID:$RUN_GID' \
  --tmpfs /tmp:rw,size=512m \
  -e HOME=/tmp -e TMPDIR=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
  -v '$STAGE':/src -w /src \
  '$GATE_IMAGE' sh -c '
    if python -c \"import xdist\" >/dev/null 2>&1; then
        XDARGS=\"-n auto\"; MODE=\"pytest-xdist (-n auto)\"
    else
        XDARGS=\"\"; MODE=\"serial (pytest-xdist not importable)\"
    fi
    echo \"gate: mode: \$MODE\"
    # --tb=no -rf makes pytest print the failed test names and their one-line reasons in
    # its own short summary, so no grep is needed inside this quoted ssh block. The old
    # line ended in tail -12, which kept the count and threw the names away: a run
    # reporting 27 failures showed eleven of them.
    python -m pytest -q -p no:cacheprovider \$XDARGS $PYARGS --tb=no -rf > /tmp/pytest.out 2>&1
    PY_EXIT=\$?
    tail -200 /tmp/pytest.out
    echo --- lint ---
    black --check -q -l 88 $LINT > /tmp/black.out 2>&1
    BK_EXIT=\$?
    cat /tmp/black.out
    echo \"black exit: \$BK_EXIT\"
    flake8 $LINT > /tmp/flake8.out 2>&1
    FL_EXIT=\$?
    cat /tmp/flake8.out
    echo \"flake8 exit: \$FL_EXIT\"
    # isort runs in the publish hooks but was missing here, so import order could pass this
    # gate and fail publish -- the exact surprise a gate exists to prevent.
    isort --check-only --profile black -l 88 $LINT > /tmp/isort.out 2>&1
    IS_EXIT=\$?
    cat /tmp/isort.out
    echo \"isort exit: \$IS_EXIT\"
    if [ \$PY_EXIT -eq 0 ] && [ \$BK_EXIT -eq 0 ] && [ \$FL_EXIT -eq 0 ] && [ \$IS_EXIT -eq 0 ]; then
        echo \"gate: PASS\"
    else
        echo \"gate: FAIL (pytest=\$PY_EXIT black=\$BK_EXIT flake8=\$FL_EXIT isort=\$IS_EXIT)\"
        exit 1
    fi
  '"
