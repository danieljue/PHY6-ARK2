# Dependency lock and audit — how this stays honest

Owns two artifacts: `backend/requirements.lock` and `deploy/ops/deps-audit.sh`. `backend/requirements.txt`
stays the hand-written intent file; the lock is the image's truth.

## What the lock is

`backend/requirements.lock` is `pip freeze --exclude-editable` from **inside a throwaway container of the
image that runs** (not from a dev venv, not from a resolver on another machine — the image is what runs,
so the image's own installed set is the only honest source). Every PyPI line carries the sha256 of the
artifact pip resolved for that exact version, produced with `pip download --no-deps` + `pip hash`.

- 63 hashed Py packages + 1 VCS dep.
- The VCS dep (`bgutil-ytdlp-pot-provider @ git+…@9b8f5e8…#subdirectory=plugin`) **cannot carry a hash**:
  the image has no `git` binary, and a wheel built from a git checkout is not byte-reproducible, so a
  `--hash` on a VCS URL would be false confidence. It is installed separately after the hashed set.

## Reproducing the lock (proven 2026-11-29, diff empty, 64/64)

```bash
# from a workstation that can ssh to the NAS; IMAGE_ID = docker image inspect -f '{{.Id}}' phy6-ark2:1.0.0
ssh <nas-host> 'sudo -n docker run --rm -i --entrypoint bash <IMAGE_ID>' <<'EOS'
apt-get update -qq && apt-get install -y -qq git >/dev/null   # throwaway only; the image ships no git
# ... pipe requirements.lock in (minus the git line) and install it with hashes:
grep -v ' @ git+' requirements.lock > /tmp/lock.txt
pip install --require-hashes --no-deps -r /tmp/lock.txt
pip install --no-deps 'bgutil-ytdlp-pot-provider @ git+https://github.com/bbilly1/bgutil-ytdlp-pot-provider@9b8f5e8d9a1eb936134eb995d6702716b895e1e4#subdirectory=plugin'
pip freeze --exclude-editable | sort > /tmp/now.txt
diff /tmp/orig.txt /tmp/now.txt   # must be empty
EOS
```

Never tag anything `phy6-ark2:1.0.0` yourself and never run this against the live stack — throwaway
containers only (`--rm --entrypoint bash`).

## Regenerating the lock

Same throwaway-container rule. Freeze the image's venv, `pip download --no-deps` each pin, `pip hash` the
downloaded artifact, emit `req==ver --hash=sha256:...` per line. The exact commands live in the lock's own
header comment, so the file carries its recipe with it. Update the header's date + image sha every time.

## When to bump, and the bump rule

- Bump a pin only when (a) `deps-audit.sh` reports a fixable vulnerability, (b) a stale pin blocks a
  needed feature, or (c) the quarterly staleness review — staleness alone is not urgency.
- Respect the constraints in `requirements.txt` comments (e.g. `django-celery-beat 2.9.0` caps Django at
  6.0.x; `deepdiff` has a `rc:ignore` note). A bump that violates a written constraint needs the comment
  updated in the same commit, with the reason.
- **A bump is its own commit.** The commit message states the versions before → after, one package (or one
  coherent set) per commit: `bump yt-dlp 2026.11.23 -> 2026.12.08`. No drive-by bumps inside feature work.
- After a bump: regenerate the lock from the *new* image (not hand-edited hashes), re-run the reproduction
  diff, then run `deps-audit.sh`. The lock is regenerated, never patched by hand.

## The audit

`deploy/ops/deps-audit.sh` — one command, two halves:

- **Python**: installs `pip-audit` in a throwaway container of the running image and scans the pinned set,
  then `pip index versions` per pin for staleness. pip-audit installs cleanly (verified 2.10.1); if it ever
  fails to, the script says so and does staleness-only, explicitly flagging that the vulnerability scan was
  skipped.
- **JavaScript**: from `frontend/` (where `package-lock.json` is committed), `npm ci --dry-run` to prove the
  lockfile still resolves, then `npm audit --json` summarised to counts by severity.

Exit codes: `0` clean or staleness-only; `1` a vulnerability with a fix available (the script prints the
upgrade command for each); `3` network/index unreachable (reported, never faked). Staleness never fails the
run — `cron-descriptor`, `Django` (capped by django-celery-beat), `python-dateutil` and `uvicorn` being
behind is a review item, not an alarm.
