# Working on PHY6-ARK2 as a coding agent

This is `PHY6-ARK2` (the repository was called phy6-archive), the PHY6 Heavy Industries fork of
TubeArchivist. It is released as **v1.0.0** (`settings.TA_VERSION`), and `master` is the branch
that carries it: the v0.6.0 line finished, became the repository default, and the long-lived
`upgrade/v0.6.0` branch name went with it. The `v0.6.0` in that old name is the upstream release
this tree descends from (`settings.TA_UPSTREAM_VERSION`), not this project's version. Bumping `TA_VERSION` also renames the migration-skip variable
(`TA_MIG_SKIP_<VERSION>`), so a new version needs the matching name in the compose files or the
next start will run migrations that were being skipped. It runs in production: it is the archiver behind ARK2 at `:8000`, holding a
curated offline library. Treat every change as a change to a live system.

## If you are here to install this, not to change it

This file is for developing in the tree. Installing it on a machine — Docker on Linux or Windows,
a NAS, a homelab — has its own contract: [`docs/AGENT-INSTALL.md`](docs/AGENT-INSTALL.md). It is
written to be *used* by an agent on someone else's behalf rather than executed as a script:
discover first, ask only what the machine cannot answer, never guess a secret, and prove the result
with a real request instead of a container status.

Read in this order before touching code:

1. **This file** - how the repo is laid out and the rules that are not negotiable.
2. [`docs/FORK.md`](docs/FORK.md) - every behavioural difference from upstream, why it exists, and the
   log signature that proves it still works. If you are about to change download, queue, task, budget or
   logging behaviour, that file is part of the specification.
3. The operator's private runbook (not in this repository) - access, rebuild, rollback and the
   operational history. It is deliberately unpublished: it names hosts, addresses and pools.

`CONTRIBUTING.md` is upstream's PR etiquette for contributing back to TubeArchivist. It does not describe
this fork.

## Repository map

```
backend/            Django 6 + DRF service, one package per domain
  appsettings/        config, snapshot, backup, manual import, reindex
  channel/  video/  playlist/   indexing and querying of the media types
  download/           queue management, the download loop, ordering strategies
    src/strategies/     one module per ordering family + registry.py (see below)
  common/             Elasticsearch client, sidecars, budget policy, logging, helpers
  task/               Celery app, tasks, task manager
  user/  stats/       auth, watch state, aggregates
  config/             settings, urls, management commands (ta_*), celery beat
frontend/           React 19 + TypeScript + MUI, Vite, pnpm
deploy/             compose files, ops scripts, runbook-adjacent docs
docs/FORK.md        the fork's behavioural contract
```

Data lives in Elasticsearch (`ta_video`, `ta_channel`, `ta_playlist`, `ta_download`, `ta_config`, ...)
plus the media tree on disk (`/youtube` in the container). Redis carries the Celery broker and locks.

## Running things locally (this host)

A dev virtualenv exists at `.venv` (Python 3.14, `uv` managed). Django settings need the usual env vars;
without Elasticsearch only the unit tests and import checks are meaningful.

```bash
# tests - 136 pass, no ES and no Redis needed
.venv/Scripts/python.exe -m pytest -q

# import every module in every app; catches import cycles and missing settings
cd backend && DJANGO_SETTINGS_MODULE=config.settings ../.venv/Scripts/python.exe -c "
import django, pkgutil, importlib
django.setup()
bad = []
for app in ['appsettings','channel','common','download','playlist','stats','task','user','video']:
    mod = importlib.import_module(app)
    for m in pkgutil.walk_packages(mod.__path__, app + '.'):
        try: importlib.import_module(m.name)
        except Exception as e: bad.append((m.name, type(e).__name__, str(e)[:100]))
print('import failures:', len(bad), bad[:5])"
```

`pytest.ini` pins `DJANGO_SETTINGS_MODULE`, `pythonpath = backend` and `testpaths`, so `pytest` works from
the repo root with no exports. Tests live in `<app>/tests/test_src/`.

Production is a container image built from the repo root `Dockerfile`; `deploy/compose-v060*.yaml` runs
it next to Elasticsearch and Redis. Never test a destructive change against the production media tree -
use the `ta_download` queue and a single video, or a scratch index.

## Rules that are not negotiable

- **No data loss, ever.** Media, subtitles, comments and sidecars are the product. A bug that fails a
  download is recoverable; a bug that deletes or overwrites an archive file is not. When something must
  go, move it to a quarantine path and report it; do not `rm` and do not overwrite in place.
- **Quarantine, do not delete.** Before replacing a file wholesale, write the original to
  `.\_quarantine\<name>-<timestamp>\`.
- **Elasticsearch mapping changes are migrations.** A wrong mapping silently matches nothing instead of
  erroring; `priority.py` documents the field-path table for exactly this reason. Adding a field means
  adding it to the index template *and* handling documents indexed before it existed.
- **Log through `logging`, never `print()`.** One module logger per file,
  `logger = logging.getLogger(__name__)`. Failure paths are `warning`/`error`; payload dumps are `debug`.
  Django management commands are the exception: they write to `self.stdout` (see `self.say()` in
  `ta_export_sidecars.py`) because stdout is their interface.
- **Comments explain the code in front of them, not its history.** "Why this must be this way" is
  welcome and load-bearing; "was X before", "for now", "ported from", "legacy", "workaround" are not.
  The record of what changed lives in `git log` and `docs/FORK.md`.
- **Tests and the import sweep must pass before you report a change as done.** Both commands are above
  and neither needs any service running. For `frontend/`, the gates are `npm test`, `npx tsc --noEmit`,
  `npm run lint`, `npm run format:check` and `npm run build:deploy`; see `frontend/README.md`.
- **Stay inside the fork's shape.** New behaviour belongs in the module that owns the behaviour, and its
  regression signature belongs in `docs/FORK.md`. A change that a future rebase can silently drop is a
  change that has not been written yet.

## Recipes

**Add a download ordering strategy.** Write the class against
`backend/download/src/strategies/base.py::Strategy` (set `desc`, implement `get_next` and
`get_download_queue`), put it in the module that matches its family, and add it to `STRATEGY_CLASSES` in
`strategies/registry.py`. `downloads.dl_order` then accepts its class name. Nothing reflects over modules
any more; the registry is the only list.

**Add a keyword topic.** One tuple in `strategies/topics.py::TOPICS` -
`(name, [seed keywords], topn[, [(term, weight), ...]])`. The literal list is for vocabulary the word2vec
model handles badly (acronyms, product names).

**Add a config setting.** `backend/appsettings/src/config.py` (the dataclass and the default dict),
`backend/appsettings/serializers.py` (validation), then read it where it is used. Settings are stored as a
single document in `ta_config`; unknown keys are rejected by `ValidateUnknownFieldsMixin`. On the frontend,
add a descriptor row to the section's table rendered through `components/SettingsField.tsx` (see
`frontend/README.md`) rather than another inline block of JSX.

**Add an API endpoint.** A view in the app's `views.py` built on `common.views_base.ApiBaseView`, routed
from the app's `urls.py`, which `config/urls.py` includes under `/api/<app>/`. Serializers live in the
app; views stay thin and delegate to `<app>/src/`.

**Add a frontend pane or control.** `frontend/src/components/`, data fetching through the helpers in
`frontend/src/api/`, MUI components, no bespoke CSS framework. Keep presentational pieces controlled
(values in, `(key, value)` callbacks out) and put copy tables in `configuration/constants/`, the way
`QueueSearchPanel.tsx` and `QueueSorts.ts` do it - that is what makes a page testable. New user-visible
strings appear in the component, and a download-page addition normally has a tooltip explaining what it
does: the owner reads those to learn the UI.

## Publishing, and seeing the lint before it is public

GitHub runs `.github/workflows/pre_commit.yml` on every push: black, isort, flake8, codespell,
eslint and prettier, plus `unit_tests.yml` for pytest. A red lint on a pushed branch is a
notification, not a gate, so `deploy/ops/publish.sh` runs the same hooks locally and refuses to
push when they fail:

```sh
deploy/ops/publish.sh --check     # compare the mirrors only
deploy/ops/publish.sh --dry-run   # what would be pushed
deploy/ops/publish.sh             # lint -> push every branch and tag -> prove the mirrors agree
```

It also refuses a dirty tree and any history that still matches a credential pattern, then
compares every branch and tag tip across `gitea` and `github` and fails if one did not receive
the push. That comparison is the only thing that makes "the two remotes are the same" a fact.

**The gate runs in WSL on this host.** pre-commit's npm-based hooks (`eslint`, `prettier`) cannot
install here: nodeenv's internal clone trips over the msys path translation and dies with
`fatal: not a git repository`. So `publish.sh` shells out to `wsl.exe -d Ubuntu`, where the same
hooks install and run on the same Linux the workflow uses. `pre-commit` must be installed there:

```sh
wsl -d Ubuntu -- python3 -m pip install --user pre-commit
```

Running `pre-commit run --all-files` natively on Windows installs the python hooks fine and then
fails on the node ones, which looks like a lint failure and is not.

## Hands off

- Upstream files that carry no fork change: leave them upstream-shaped so rebases stay cheap.
- `backend/config/settings.py` beyond the `LOGGING` and midware blocks - that part is upstream plus the
  fork's log contract.
- Anything under `deploy/ops/` that touches the host (disk guard, VPN key rotation) without reading the
  vault runbook first.
