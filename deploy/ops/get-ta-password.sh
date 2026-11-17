#!/usr/bin/env bash
# get-ta-password.sh — read the TubeArchivist BOOTSTRAP credential from the NAS.
#
# !! As of 2026-11-15 this is NO LONGER THE LOGIN PASSWORD !!
# The live login lives in TA's own database (changed via Settings -> Account).
# This file value is only used to (a) seed the superuser on a FRESH database and
# (b) seed Django's SECRET_KEY. Running this gives you a dead credential.
#
# It authenticates with the existing automation key on this PC
# (passwordless sudo on the NAS), so it needs no SSH login of your own.
#
#   WSL:      bash /srv/archive/deploy/ops/get-ta-password.sh
#   git-bash: bash /f/phy6-code/ta-ops/get-ta-password.sh
#
# Typical use, so the secret never lands in shell history or scrollback:
#   bash /srv/archive/deploy/ops/get-ta-password.sh > /tmp/ta.txt && cat /tmp/ta.txt
#   shred -u /tmp/ta.txt   (or: rm -f /tmp/ta.txt)

set -euo pipefail

NAS_HOST="192.0.2.10"
NAS_USER="admin"
ENV_FILE="/srv/archive/.env"

# The key lives on the Windows side. WSL sees it under /mnt/c, git-bash under ~.
if [ -r ~/.ssh/id_ed25519 ]; then
  SRC_KEY="~/.ssh/id_ed25519"
elif [ -r "${HOME}/.ssh/id_ed25519" ]; then
  SRC_KEY="${HOME}/.ssh/id_ed25519"
else
  echo "ERROR: cannot find id_ed25519 (looked in /mnt/c/Users/operator/.ssh and ~/.ssh)" >&2
  exit 1
fi

# /mnt/c is DrvFs: chmod is cosmetic there and ssh refuses keys it deems
# world-readable. Copy into a private dir on the Linux filesystem instead.
TMPDIR_KEY="$(mktemp -d)"
cleanup() { rm -rf "${TMPDIR_KEY}"; }
trap cleanup EXIT

cp "${SRC_KEY}" "${TMPDIR_KEY}/key"
chmod 600 "${TMPDIR_KEY}/key"

ssh -i "${TMPDIR_KEY}/key" \
    -o IdentitiesOnly=yes \
    -o StrictHostKeyChecking=accept-new \
    -o ConnectTimeout=10 \
    "${NAS_USER}@${NAS_HOST}" \
    "sudo test -r ${ENV_FILE} && sudo grep -E '^TA_(USERNAME|PASSWORD)=' ${ENV_FILE}" \
  || { echo "ERROR: could not read ${ENV_FILE} on ${NAS_HOST}" >&2; exit 1; }
