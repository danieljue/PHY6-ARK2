#!/usr/bin/env bash
# deps-audit.sh — one command, two halves: Python and JavaScript dependency audit.
#
# Python half: pip-audit + per-pin staleness (`pip index versions`) inside a throwaway
#   container from the image that runs, over ssh. It never touches the live stack.
#   pip-audit 2.10.1 installs cleanly in the image; if it ever fails to install, the script
#   says so and falls back to staleness-only, with the vulnerability check explicitly
#   reported as skipped rather than silently dropped.
# JS half: `npm ci --dry-run` (proves the committed lockfile still resolves) and
#   `npm audit --json` summarised to counts by severity, from frontend/, on the host that
#   runs this script. If the registry is unreachable the exact failure is printed — counts
#   are never invented.
#
# Exit code: non-zero ONLY when a vulnerability with a fix available exists (either half).
# Staleness alone exits 0. Network failure with no fixable vulns exits 3 so it can be told
# apart from a finding.
#
# usage: deploy/ops/deps-audit.sh [--ssh-host HOST] [--image phy6-ark2:1.0.0]
set -u

SSH_HOST=${PHY6_SSH_HOST:-}
PY_IMAGE=phy6-ark2:1.0.0
while [ $# -gt 0 ]; do
  case "$1" in
    --ssh-host) SSH_HOST=$2; shift 2 ;;
    --image)    PY_IMAGE=$2; shift 2 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done
# No default host on purpose: a published tree should not name anyone's machine. The Python
# half runs in a throwaway container, so an empty host means "run it right here" -- which is
# correct when the audit is invoked on the host that has the image.
if [ -z "$SSH_HOST" ] && ! command -v docker >/dev/null 2>&1; then
  echo "deps-audit: no docker here and no --ssh-host/PHY6_SSH_HOST given" >&2
  exit 2
fi
REPO=$(cd "$(dirname "$0")/../.." && pwd)
LOCK=$REPO/backend/requirements.lock
[ -f "$LOCK" ] || { echo "no $LOCK - nothing to audit" >&2; exit 2; }

fail=0
network_down=0

# ---------------------------------------------------------------- Python half
# The image has no git binary, so the VCS line is dropped for the in-container audit; pip-audit
# cannot see a git dep anyway. Its provenance is pinned by commit in requirements.lock.
echo "== Python audit (throwaway container of $PY_IMAGE on $SSH_HOST) =="
PINS_B64=$(sed -e 's/^#.*//' -e '/^[[:space:]]*$/d' "$LOCK" | grep -v ' @ git+' | base64 -w0)
REMOTE=$(mktemp "${TMPDIR:-/tmp}/deps-audit-py.XXXXXX.sh")
cat > "$REMOTE" <<'PYEOF'
#!/bin/bash
set -u
echo "$1" | base64 -d > /tmp/pins.txt
awk '!/^#/ && NF {print $1}' /tmp/pins.txt > /tmp/names.txt
rc=0
if pip install -q --disable-pip-version-check pip-audit 2>/dev/null; then
  echo "PYAUDIT: installed - vulnerability scan active"
  pip-audit -r /tmp/pins.txt --format json 2>/dev/null | python -c "
import json, sys
data = json.load(sys.stdin)
deps = data.get('dependencies', data)
found = False
for dep in deps:
    for v in dep.get('vulns', []):
        found = True
        fixes = []
        for f in v.get('fixes') or []:
            if isinstance(f, dict) and f.get('version'):
                fixes.append(f['version'])
            elif isinstance(f, str):
                fixes.append(f)
        tag = 'FIXABLE' if fixes else 'NO-FIX'
        line = 'PYVULN: ' + tag + ' ' + dep['name'] + '==' + dep['version'] + ' ' + v.get('id', '')
        if fixes:
            line += ' -> ' + ','.join(fixes)
        print(line)
if not found:
    print('PYVULN: none')
" || rc=2
  while IFS= read -r req; do
    name=${req%%==*}; pinned=${req#*==}
    latest=$(pip index versions "$name" 2>/dev/null | head -1 | sed -e 's/.*(//' -e 's/)//')
    if [ -z "$latest" ]; then
      echo "STALE-ERR: could not query $name (network or index unreachable)"
      continue
    fi
    [ "$latest" = "$pinned" ] || echo "STALE: $name pinned=$pinned latest=$latest  (upgrade: pip install $name==$latest)"
  done < /tmp/names.txt
else
  echo "PYAUDIT: pip-audit did NOT install cleanly in this image - staleness-only fallback; THE VULNERABILITY CHECK IS SKIPPED and must be rerun where pip-audit installs"
  while IFS= read -r req; do
    name=${req%%==*}; pinned=${req#*==}
    latest=$(pip index versions "$name" 2>/dev/null | head -1 | sed -e 's/.*(//' -e 's/)//')
    if [ -z "$latest" ]; then
      echo "STALE-ERR: could not query $name (network or index unreachable)"
      continue
    fi
    [ "$latest" = "$pinned" ] || echo "STALE: $name pinned=$pinned latest=$latest  (upgrade: pip install $name==$latest)"
  done < /tmp/names.txt
fi
exit $rc
PYEOF
REMOTE_B64=$(base64 -w0 < "$REMOTE")
if [ -n "$SSH_HOST" ]; then
  OUT=$(ssh -T "$SSH_HOST" "sudo -n docker run --rm -i --entrypoint bash $PY_IMAGE -c \"echo $REMOTE_B64 | base64 -d > /tmp/audit.sh; bash /tmp/audit.sh $PINS_B64\"" 2>&1)
else
  OUT=$(sudo -n docker run --rm -i --entrypoint bash "$PY_IMAGE" -c "echo $REMOTE_B64 | base64 -d > /tmp/audit.sh; bash /tmp/audit.sh $PINS_B64" 2>&1)
fi
rm -f "$REMOTE"
echo "$OUT"
echo "$OUT" | grep -q 'STALE-ERR' && network_down=1
if echo "$OUT" | grep -q '^PYVULN: FIXABLE'; then
  echo "-- fixable Python vulnerabilities (upgrade commands):"
  echo "$OUT" | sed -n 's/^PYVULN: FIXABLE /  pip install /p'
  fail=1
fi

# ---------------------------------------------------------------- JS half
echo
echo "== JavaScript audit (frontend/, this host) =="
if ! command -v npm >/dev/null 2>&1; then
  echo "JS AUDIT SKIPPED: npm not found on this host - reported, not hidden"
elif [ ! -f "$REPO/frontend/package-lock.json" ]; then
  echo "JS AUDIT SKIPPED: frontend/package-lock.json missing - nothing to dry-run"
else
  if (cd "$REPO/frontend" && npm ci --dry-run >/dev/null 2>.npm-ci-err.log); then
    echo "NPM CI DRY-RUN: lockfile resolves cleanly"
  else
    echo "NPM CI DRY-RUN FAILED:"; sed 's/^/  /' "$REPO/frontend/.npm-ci-err.log"
    network_down=1
  fi
  # npm audit needs the registry; on failure print the error verbatim, never invent counts
  # npm audit exits 1 when findings exist; the JSON on stdout is still the result
  (cd "$REPO/frontend" && npm audit --json > .npm-audit.json 2>.npm-audit-err.log) || true
  if node -e "JSON.parse(require('fs').readFileSync(process.argv[1]))" "$(command -v cygpath >/dev/null 2>&1 && cygpath -m "$REPO/frontend/.npm-audit.json" || echo "$REPO/frontend/.npm-audit.json")" 2>/dev/null; then
# node on Windows mangles MSYS paths; give it a Windows-friendly form when cygpath exists
WREPO=$REPO
command -v cygpath >/dev/null 2>&1 && WREPO=$(cygpath -m "$REPO")
    node - "$WREPO/frontend/.npm-audit.json" <<'JSEOF'
const a = require(process.argv[2]);
const vulns = a.vulnerabilities || {};
const sev = { critical: 0, high: 0, moderate: 0, low: 0, info: 0 };
const fixable = [];
for (const [name, v] of Object.entries(vulns)) {
  sev[v.severity] = (sev[v.severity] || 0) + 1;
  if (v.fixAvailable) {
    fixable.push(typeof v.fixAvailable === "object"
      ? `npm install ${v.fixAvailable.name}@${v.fixAvailable.version}  (fixes ${name})`
      : `npm audit fix  (fixes ${name})`);
  }
}
console.log(`NPM AUDIT severity counts: ${JSON.stringify(sev)}`);
if (fixable.length) {
  console.log("NPM AUDIT fixable (run these):");
  fixable.forEach(f => console.log("  " + f));
} else {
  console.log("NPM AUDIT: no fix available for any finding");
}
process.exitCode = fixable.length ? 1 : 0;
JSEOF
    [ $? -ne 0 ] && fail=1
  else
    echo "NPM AUDIT FAILED - exact error follows; no counts were invented:"; sed 's/^/  /' "$REPO/frontend/.npm-audit-err.log"
    network_down=1
  fi
fi
rm -f "$REPO/frontend/.npm-ci-err.log" "$REPO/frontend/.npm-audit.json" "$REPO/frontend/.npm-audit-err.log"

[ "$network_down" = 1 ] && [ "$fail" -eq 0 ] && exit 3
exit "$fail"
