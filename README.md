# PHY6 ARK2

A fork of [TubeArchivist](https://github.com/tubearchivist/tubearchivist), taken from
**v0.6.0**.

TubeArchivist is a self-hosted YouTube archive: subscribe to channels, download with
yt-dlp, index the metadata in Elasticsearch, and search and play it all offline. That
design, the UI and the great majority of this code are the TubeArchivist project's work.

This fork is built for a different question. TubeArchivist asks *how do I get everything
a channel ever published*; this archive asks *how do I get the right part of it, prove
what I have, find the second a sentence was spoken, and leave a traffic pattern that
looks like a person rather than a machine*. Everything below is a consequence of that.

**Not affiliated with the TubeArchivist project.** Do not report bugs in this fork
upstream — open them here. Upstream's documentation at
[docs.tubearchivist.com](https://docs.tubearchivist.com/) still describes the UI.

---

## How this fork differs

| Concern | TubeArchivist v0.6.0 | This fork |
| --- | --- | --- |
| Acquisition policy | rescan subscriptions, add everything to the queue, download as fast as the worker allows | a hard per-hour ceiling, one voice towards YouTube at a time, jitter that escalates when YouTube pushes back, and a disk floor that refuses to start rather than fill the pool |
| Queue control | `pending` / `ignore` | integer priority tiers on top of status: keyword rules assign small values, an operator bump assigns an epoch value that always wins, and every action is verifiable from the API |
| Searching what was *said* | titles and metadata | captions and comments, each hit carrying the second it was spoken and a link that lands on it |
| Citation accuracy | the start of a 5-cue caption chunk | per-cue offsets, so a link points at the sentence, not at the chunk it happens to live in |
| Videos with no captions | invisible to search, silently | a transcription queue drained by a separate GPU worker; results are added as a new track and existing captions are never touched |
| Knowing what search can reach | not exposed | a coverage report: how much of the archive is captioned, by source, per channel |
| Honest task state | a run that dies can sit in the UI looking alive | every run records why it stopped, a refused write is never reported as a success, abandoned runs are reconciled instead of displayed |
| Portability | metadata lives in Elasticsearch | yt-dlp `.info.json` sidecars written next to the media at download time by the same serializer the bulk export uses — the format is stable, the bytes are not: a later export re-reads the document, which by then carries the subtitle track an ASR transcription added and refreshed stats |
| Operations | `docker compose up` | a health-gated deploy with automatic rollback and a DB snapshot per deploy, a disk guard, backup rotation, a re-installable ops bundle |
| API hardening | ids are concatenated into Elasticsearch paths | ids are validated before they reach a path, unreadable parameters are 400s rather than 500s, and the log tail is admin-only |

## Acquisition, deliberately paced

The default behaviour of a download worker is to fetch as fast as it can, which is both
the loudest thing an archive can do and, on a large channel, the fastest way to a 429 that
stops everything for hours. Three mechanisms bound it:

- **A per-hour ceiling** (fixed window, so the allowance really does come back at the
  hour). When it is spent the run stops and leaves the queue exactly as it was — nothing
  is marked ignored, and the next hour picks up where this one stopped.
- **A single gate towards YouTube.** Every task that speaks to YouTube takes it first —
  the download loop, the subtitle sweep, the comment fetcher — so however many celery
  slots are busy, the traffic leaves as one request sequence with no overlaps. It is held
  per unit of work (one video, one comment thread), not per run, so a long run cannot
  starve the sweeps and the interleaving looks like a person moving between videos.
- **Escalating jitter.** The delay between requests grows with consecutive failures and
  decays on success; when the penalty keeps climbing the run *stops* rather than
  hammering a service that is already refusing it.

And a fourth floor that has nothing to do with YouTube: **the disk budget**. A byte floor
and a percentage floor are checked before a run starts and again before every single
video, because an Elasticsearch index flips to read-only at its flood-stage watermark and
a download that eats the last few hundred GB takes the whole stack down with it.

## Queue priority you can prove

`status` alone cannot express "run these twenty next" without throwing the rest away.
Every download row carries an integer `dl_priority`:

- `0` / missing — no opinion, the configured strategy decides as it always did
- small integers — assigned by keyword rules (say, `600` for a topic), so matching videos
  drift to the front of the strategy's order without displacing an explicit choice
- epoch-sized integers — an operator bump, always larger than any rule value, so a bump
  always wins

The API exposes `top`, `set` and `clear` over either an id list or a filter, plus the
rules themselves; and a page of the queue can be fetched in the same order the bump would
use, so "I moved these to the top" is a claim the API can be asked to confirm.

## Answers, not just titles

- `GET /api/said/?q=<phrase>` — phrase search over caption text, returning video,
  timestamp and a ready-to-play link per hit.
- `GET /api/comments/search/` — comments by text or author, with the thread they belong
  to.
- `GET /api/transcript/?video=<id>` — one video's full track, ordered and bounded, for
  the transcript panel.
- `GET /api/coverage/` — captioned vs silent videos, by caption source, overall or per
  channel.
- `GET /api/queue/stats/`, `GET /api/queue/pacing/` — a six-figure queue summarised, and
  the two numbers that explain its speed: the hourly allowance and whether the gate is
  held.

**Why the cue map exists.** A caption document holds five cues glued together and carries
only the first cue's start, so a citation is the start of the *chunk*: ask about a line
said at 00:04:30 in a chunk that begins 00:04:11 and the link is 19 seconds early.
Re-cutting to one document per cue would fix the citation and break phrase search across
cue boundaries ("torque on the barrel nut" routinely spans two cues). So the chunks stay
as they are and each document gains two small integer arrays — where each cue starts, and
where it sits in the text — which makes citations exact at no cost to search.

## Videos with no caption track

The browser cannot run whisper and the machine that can is not reachable from the app, so
a request is a row in Elasticsearch: the UI writes it, the transcription worker claims it,
and both sides can see what happened without either holding a connection to the other. The
result is added as a subtitle track tagged with its source; a video that already has
captions is never touched.

## An honest task layer

Every background run keeps a record that says what it was doing, what it finished, and —
when it stops early — why: allowance spent, disk floor reached, YouTube pushing back,
abandoned by a restart. A write that was refused is never reported as a success. A run
whose worker died is reconciled at startup instead of being displayed as alive. This
matters more than it sounds: an archive that cannot tell you it stopped is an archive you
have to babysit.

## Deploying it

`deploy/` holds the operational side. Site-specific values — host, directories, dataset,
backup path — live in `deploy/ops/ops.env`, which is **git-ignored**; only
`deploy/ops/ops.env.example` is tracked. Nothing here hard-codes a hostname.

- `deploy/ops/redeploy.sh` — build, snapshot the database, recreate the web tier behind a
  health gate, then verify; a container that comes up **unhealthy** is rolled back
  automatically, a failed verify sweep is not — it exits non-zero with the failing
  checks named and leaves the new image live. Every outcome is recorded.
- `deploy/ops/phy6-disk-guard.sh` — the host-side counterpart of the in-app disk budget
- `deploy/ops/beat-backup.sh` — rotating backups with a naming scheme you can parse
- `deploy/ops/cue-map.sh` — rebuilds cue maps for tracks that predate them
- `deploy/ops/install-ops.sh`, `quarantine.sh` — install the units, and move media aside
  instead of deleting it

### Upgrading an existing archive

The schema travels with the image; the shell around it does not.

```sh
bash deploy/ops/redeploy.sh --status      # what is live, the anchors, the recent runs
bash deploy/ops/redeploy.sh --push        # push committed work, build, deploy
sudo sh deploy/ops/cue-map.sh             # only for videos the cue pass has not seen
```

Migrations are planned before anything is recreated (`migrate --plan` inside the new
image). An empty plan deploys; a plan that carries operations stops the deploy and prints
them — re-run with `--schema-ok`, which snapshots the database first. A mapping change on
a `ta_*` index is reindexed once at startup and the move is logged
(`reindex … moved created/total`), so "it upgraded" is a line, not a guess. `cue-map.sh`
is bounded and resumable and marks each video it finishes; without it citations are
chunk-accurate rather than sentence-accurate, and nothing else depends on it. The worker
tier rolls only when it is idle — if the queue was busy, the web tier is current and the
worker is one build behind until `redeploy.sh --worker` runs.

### Rolling back

```sh
bash deploy/ops/redeploy.sh --rollback                     # newest keep-* anchor
bash deploy/ops/redeploy.sh --rollback keep-<sha>-<stamp>  # a named one
```

It retags the anchor as the running tag, mirrors **that image's** SPA over the host mount,
recreates `ta`, waits for healthy, runs the same verify sweep, and rolls the worker only
if the queue is idle. What it cannot do is un-migrate: if the bad deploy advanced the
schema, the old code now runs against a newer database. Each deploy snapshots the database
before it recreates (`$STACK_DIR/backups/db.sqlite3.*@<sha>`, integrity-checked), and
restoring one is a deliberate manual act — stop the app, restore the file, then roll the
image back. Nothing deletes a `keep-*` tag except `--gc`, which keeps five.

### API tokens

One token per user, sent as `Authorization: Token <key>` — scripted clients use it instead
of the session cookie, which is what a browser keeps.

```sh
# read the token, creating it only if the user has none
docker exec ta-v060 python manage.py shell -c \
  "from rest_framework.authtoken.models import Token; \
   from django.contrib.auth import get_user_model; \
   u = get_user_model().objects.get(username='admin'); \
   print(Token.objects.get_or_create(user=u)[0].key)"

curl -s -H "Authorization: Token <key>" http://localhost:8000/api/coverage/ | head -c 200
```

An admin session can also read it with `GET /api/appsettings/token/` and revoke it with
`DELETE` on the same path. Keep the key in the environment or a file, never in a command
line: `deploy/ops/verify-new-api.sh` reads `TA_API_TOKEN` / `TA_API_TOKEN_FILE` and revokes
only the token it minted itself, which is the whole point of it no longer sweeping the
table. `/api/health/` is the unauthorised exception; everything else answers 401 without a
session or a token.

## Also hardened in this fork

- ids are validated before they are used to build an Elasticsearch path
- unreadable parameters (`?from=abc`, a non-integer `size`, a zero page size) answer 400
  with a sentence instead of 500 with a traceback
- CORS is limited to the configured origins plus extension origins of a well-formed
  shape (`chrome-extension://<32 characters a–p>`) — that shape admits **any** installed
  extension, not just the companion one, so `TA_EXTENSION_ORIGINS` is how a deployment
  narrows it to an explicit list
- boolean switches read `0`, `false`, `no` and `off` as off
- the log tail is admin-only; the log viewer page filters and can show warnings only
- responses tolerate documents written by older versions: a missing field is not a crash

None of this changes the API shapes upstream clients already use.

## What is unchanged

Subscriptions, yt-dlp downloads and format selection, playback and progress tracking,
playlists, comments, SponsorBlock, per-channel settings, user roles, backup/restore,
import of existing media, and the Jellyfin/Plex integrations are upstream's work and
behave as upstream documents them.

## Installing

Use upstream's [installation docs](https://docs.tubearchivist.com/installation/docker-compose/)
as the baseline: the stack is still TubeArchivist + Elasticsearch + Redis in Docker, and
the environment variables are the same. What differs:

- **Elasticsearch 9.** This line of the fork is developed against ES 9 — use the image
  named in `docker-compose.yml`.
- **Site values go in `deploy/ops/ops.env`**, not in compose and not in the tree. Copy
  `ops.env.example` and fill it in.
- `TA_PASSWORD` and `ELASTIC_PASSWORD` may be suffixed with `_FILE` to read them from
  secrets, as upstream and Elasticsearch both support.
- The fork adds its own indexes (caption cue arrays, the transcription queue). The core
  `ta_*` indexes are created and migrated on startup; `ta_asr_queue` and
  `phy6_queue_rule` are created lazily the first time something writes to them, so they
  do not exist on an archive that has never queued a transcription or a priority rule.
  The cue arrays are not an index but two integer arrays on each caption document, filled
  by a CLI pass (`manage.py precise_captions`, wrapped by `deploy/ops/cue-map.sh`) —
  until it has run over a video, its citations start at the chunk, not the sentence.

### Environment variables added by this fork

| Variable | Meaning | Default |
| --- | --- | --- |
| `PHY6_MIN_FREE_TB` | absolute free-space floor before a download may start | `1.0` |
| `PHY6_MIN_FREE_PCT` | percentage floor of the media filesystem | `3.0` |
| `PHY6_WARN_TB` | log a warning below this, but keep running | `1.5` |
| `TA_SECRET_KEY` | override the session signing key independently of the password | derived |
| `TA_EXTENSION_ORIGINS` | extra browser-extension origins allowed by CORS | none |

`downloads.videos_per_hour` in the app's config sets the hourly ceiling; `0` turns the
ceiling off.

## Known limitations

- This fork tracks upstream **v0.6.0**. It is not a drop-in replacement for later
  upstream releases, and patches from either side will conflict.
- Every yt-dlp limitation applies: if yt-dlp cannot extract or fetch it, neither can this.
- Codec compatibility is whatever your browser supports; set a compatible download format
  before the queue grows.
- The transcription queue needs a separate worker with whisper installed. Without one,
  requests simply accumulate as rows — nothing fails, nothing claims them.
- Caption coverage depends on what YouTube offered; a video with no track and no
  transcription request stays silent, and `/api/coverage/` is how you find it.

## Common errors

`vm.max_map_count` too low, Elasticsearch volume permissions, read-only indices at the
flood-stage watermark, `error setting rlimit` under nested virtualisation — all of these
are documented by upstream and unchanged here: [docs.tubearchivist.com](https://docs.tubearchivist.com/).

## Licence and attribution

GPL-3.0, the same licence as upstream — see [LICENSE](LICENSE). TubeArchivist is the work
of Simon and its contributors; the application, the UI and the API design are theirs. This
fork's contributions are the acquisition controls, the priority layer, the caption and cue
subsystems, the transcription queue, the sidecar writer, the operational scripts, and the
hardening described above.

If you want to support the project this is built on, upstream's
[sponsor links](https://github.com/sponsors/bbilly1) are the right place.

![Tube Archivist](assets/tube-archivist-front.jpg?raw=true "Tube Archivist UI")
