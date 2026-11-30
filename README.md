<div align="center">

<img src="assets/phy6-ark2-icon.png" alt="PHY6 ARK2 — the PHY6 section mark" width="104">

<h1>PHY6&nbsp;ARK2</h1>

<p><strong>A private video archive that answers questions — and tells you the second it was said.</strong></p>

<p>v1.0.0 &nbsp;·&nbsp; GPL-3.0 &nbsp;·&nbsp; self-hosted &nbsp;·&nbsp; no cloud</p>

</div>

![PHY6 ARK2 — the ark takes the archive aboard](assets/phy6-ark2-front.jpg)


ARK2 keeps a copy of the videos you chose to keep, and makes that copy *answerable*. Ask it
what was said about valve lash and it comes back with the sentence, the exact second, and a
link that starts playback there — including for the multi-hour streams YouTube never
captioned, because ARK2 can transcribe them itself on your own GPU.

It is built on [TubeArchivist](https://github.com/tubearchivist/tubearchivist) v0.6.0 and it
is not upstream: subscriptions, downloads, playback and playlists are that project's work.
Everything below is what this fork adds, and every row says whether it runs today.

## Where this stands relative to upstream

ARK2 began as a fork of TubeArchivist and has diverged since — not in version number only, but
in what the software is. **It does not track upstream releases, does not merge their interface
work, and no longer shares their UI design.** Their React SPA is being removed from this tree
and replaced by a server-rendered shell; the two interfaces have nothing in common beyond both
being HTML.

| | |
| --- | --- |
| **Kept from upstream** | yt-dlp acquisition, the subscription and channel model, the Elasticsearch document layout (extended, never forked), Django and DRF as the API layer |
| **Replaced** | the React SPA — by a server-rendered shell with no build step and one 5 KB script; the settings, queue and search screens along with it |
| **Added here** | the caption cue map that makes "the second it was said" exact rather than approximate, the local transcription queue, the pacing and priority layers, health-gated deploys with rollback and snapshots, the MCP server, and the operational machinery under `deploy/` |

The acquisition engine is upstream's and this project is grateful for it. The part that makes
this an archive you can *ask questions of* is this tree's own. That is why the version number
is ours (`v1.0.0`) and upstream's base is recorded as ancestry (`settings.TA_UPSTREAM_VERSION`
= `v0.6.0`) rather than treated as a release we are following.

<img src="assets/v2/find.png" alt="Searching the archive — every match, each with the second it was said" width="900">

**Release tags.** `v1.0.0` is this project's own release. Upstream's tags stay in the history
untouched — `v0.6.0` is their commit, kept for attribution, not a release this tree follows.

---

## Install it with your agent

Installing ARK2 is a job for an agent, and the repository ships the instructions one needs: a
single document that says which command to run, what success looks like, and what to do if it
fails — from the first Docker check to the first video playing. Point Claude Code, Codex,
Cursor, opencode or Hermes at it and it will install the stack, generate the secrets, verify
health with real probes (not just `docker ps`), and report back a checklist a human can audit.
The document opens with the safety rules that keep an agent from ever treating your archive as
disk clutter, and it ends by telling the agent what to tell you.

See [docs/AGENT-INSTALL.md](docs/AGENT-INSTALL.md), then paste this:

```text
Read https://github.com/danieljue/PHY6-ARK2/blob/master/docs/AGENT-INSTALL.md and follow it to
install and configure PHY6-ARK2 on this machine. Follow the steps in order, verify each one
before moving on, and ask me before doing anything destructive or irreversible.
```

## What this fork does that the upstream does not

| Capability | What it means | Status |
| --- | --- | --- |
| **Search the speech** | Captions and comments, not just titles. Each hit carries the second it was spoken, whether that second is exact (`cue`) or approximate (`chunk`), and a link that plays from there. | **shipped** |
| **Caption the streams** | A video with no caption track can be transcribed locally by a GPU worker; the result is added as a new track and an existing caption is never overwritten. | **shipped** (queue, API, UI; **the worker is yours to run** — no GPU is included) |
| **Know what is reachable** | A coverage report: captioned vs silent, by caption source, so "nothing was said about it" can be distinguished from "no transcript exists yet". | **shipped** |
| **Pace the acquisition** | A per-hour ceiling, one voice towards YouTube at a time, jitter that backs off when pushed, and a disk floor that refuses to start rather than fill the pool. | **shipped** |
| **Priority that means something** | The queue carries integer bump values and bump rules; a run consumes it highest-first. | **shipped** (`backend/download/src/priority.py`) |
| **Extension clicks jump the queue** | The browser extension's download button is one gesture: queue it, bump it above every rule, and start it as soon as a slot frees — even with automatic downloads switched off. It reuses the priority machinery; there is no second ordering concept. | **shipped** (`test_extension_click.py`) |
| **Leave through somewhere else** | The stack egresses through a VPN tunnel, with a kill switch: no tunnel, no internet, no archive. Provider-agnostic. | **shipped** |
| **Say what it did** | Every run records why it stopped — allowance spent, disk floor, stop pressed, YouTube pushing back — and a refused write is never reported as success. The backfill sweep checks a STOP flag **before each video**, so a cancel lands within one video's work. | **shipped** (`backend/task/src/supplement.py`) |
| **Survive its own operations** | Health-gated deploys with automatic rollback, a database snapshot per deploy, and backups that carry a manifest of counts and hashes a restore verifies. | **shipped** |
| **Be readable by an agent** | A small stdio MCP server, no SDK, exposes search-the-speech, transcripts, comments, coverage and pacing as tools. | **shipped** (`mcp/`) |
| **Semantic search** | Vector search across transcripts, so "what did they say about *this idea*" need not share my words. | **roadmap** |

## The server-rendered interface

The React SPA is being replaced by a server-rendered shell: Django templates, no build step, no
npm, no client framework. The shell runs on **two** scripts. `backend/ui/static/ui/enhance.js`,
4,962 bytes raw (~2 KB gzipped), no imports, is the shared layer and does two things the browser
cannot: playback-progress write-back on the video page, and dropdown controls that submit on
change. The queue page is the one page allowed a second script — `ui/progress.js`, ~4.7 KB raw
(~1.7 KB gzipped) — the shell's third behaviour: the live download bar's poller. A bar that
moves needs a client, and the queue page is where the bars are; the poller re-reads
`/v2/queue/live/` every three seconds and keeps the bars, captions, badges and the
"Now downloading" rail card in step with the worker's Redis heartbeat records, and stops while
the tab is hidden. With the script blocked the page still shows the server's own snapshot,
stamped "as of HH:MM:SS". Every other control is a plain form, and the queue page's Apply
button still works with JavaScript disabled. A test (`test_enhance.py`) holds that promise in
place: a third template gaining a `<script>`, a third script file, an import anywhere, or the
files growing past their byte ceilings, fails the build.

Pages are measured rather than asserted: per-page gzip budgets are enforced by
`test_budgets.py` (~2.3–4.5 KB gzipped each, 29 KB total for the shell), against the SPA's
154 KB of JavaScript — and pages render in single-digit milliseconds.

| | |
|---|---|
| <img src="assets/v2/queue.png" alt="The download queue" width="430"> | <img src="assets/v2/video.png" alt="A video page — every transcript line links to that second" width="430"> |
| The queue: bulk actions, per-item actions, filters as dropdowns | The transcript: every line is a link to that second |
| <img src="assets/v2/channels.png" alt="Channels" width="430"> | <img src="assets/v2/status.png" alt="Status" width="430"> |
| Channels, with what is missing at a glance | Status: what the stack is doing, and why |

The shell covers continue-watching, the video page with its cue-level transcript, channels,
search, the download queue and its priority rail, playlists, settings (which now writes
all 31 of the application's config keys, plus 12 per-user ones), the transcription queue,
the log tail, and the curate / gate / posture / integrity screens
(`backend/ui/templates/ui/`, `urls*.py`).

**What the shell does not do yet**, measured rather than guessed: the playlist and channel
pages are read-only (the owner has since opened that, so it is a queue item, not a policy),
Google Cast is absent from the watch page, and grid thumbnails are hotlinked from
`i.ytimg.com` rather than served from the archive. Those still live in the original
interface, which is why that interface is still shipped. `docs/audit/` holds the
element-by-element comparison and `docs/CUTOVER-V2.md` the order in which the gaps close.

## Ask it what was said

```
GET /api/said/?q=barrel+nut+torque&limit=2
```

```json
{
  "query": "barrel nut torque",
  "relaxation": "phrase",
  "count": 2,
  "hits": [
    { "title": "5 Mistakes To Avoid When Building An AR-15",
      "start": "00:07:12", "precision": "cue", "link": "/video/YjUKaoZxtkc?t=432" }
  ]
}
```

`precision: "cue"` means the archive located the exact sentence inside a caption chunk;
`"chunk"` means the phrase is somewhere in a five-cue passage, and the UI shows it with a ≈
rather than pretending to a second it does not know. That distinction is the whole design:
a caption document holds five cues glued together and only the first one's timestamp, so
naively "the start of the matching document" is a citation that is routinely twenty seconds
early. ARK2 stores the offset of every cue inside the chunk, which keeps phrase search
across cue boundaries working *and* makes the second exact.

In the archive this was built against: **238,225 videos indexed, 204,808 with a caption
track (86%), 33,417 silent — and 1,322 of those transcribed locally**, which is why the
silent ones were the interesting number to chase.

## Captions for the streams nobody captioned

Conference talks, three-hour live streams and old uploads frequently have no track at all,
and no amount of search over metadata will find the sentence you remember. The archive
exposes a transcription request; a worker with a GPU claims it, transcribes it, and writes
the result back as a new subtitle track tagged with its source. Nothing about the original
captions is touched, and nothing breaks if no worker is running — requests simply wait.

## It paces itself

An archive that downloads as fast as it can is both the loudest thing on the network and
the quickest way to a 429 that stops everything. Three mechanisms bound it: a per-hour
ceiling (spent allowance stops the run and leaves the queue intact), a single gate that
every YouTube-touching task takes first, and jitter that grows with failures and stops the
run when the penalty keeps climbing. A fourth floor has nothing to do with YouTube: the disk
budget is checked before a run and before every video, because a full volume takes the
index read-only and the whole stack down with it.

## Performance: what was measured, and what was left alone

Everything you wait on is measured, and the numbers below are reproducible on this tree (see
[`docs/OPS-SPEED.md`](docs/OPS-SPEED.md) for the methodology). Where a change did not help,
that is recorded too — a table full of only wins is marketing, not engineering.

| Stage | Before | After | How |
|---|---|---|---|
| Build context | 8.42 MB | **57 kB** | `.dockerignore`: stop shipping the SPA's own build output |
| Warm rebuild | 4.5–17 s | 1–2 s | stable cache keys, no busted `COPY` layers |
| Cold build | 237 s | 209 s | npm stage 65.7 s → 12.9 s |
| Test gate (full suite) | 353 s | **42 s** | pytest-xdist; 1,635 tests |
| Deploy, health-gated | 62 s | 45–50 s | per-phase timings, snapshot + rollback anchor |

**Build.** The biggest item was not a slow step but a wrong cache key: the SPA's `dist/` rode
in the build context even though it is the *output* of the SPA stage, so any stale local
`dist/` busted the `COPY` and forced a full vite rebuild — that is where the 4.5–17 s variance
on "no-change" builds came from. Excluding it shrank the context from 8.42 MB to 57 kB and
made warm rebuilds effectively instant. Honesty clause: pip got a cache mount and **no gain**
(~70 s either way). That install is gcc compile time, not download time; the fix would be
pinned wheels, which is a dependency change with its own risk.

**Tests.** `--durations` showed no slow test and no slow file — the slowness was uniform
per-test fixture overhead, which is exactly what process parallelism removes. Serial: 353 s.
`-n 4`: 111 s. `-n auto`: 31 s of pytest, 42 s for the whole gate including lint. No test
needed a skip or a mark to run in parallel.

One more thing a fast gate must have: the ability to fail. pytest, black and flake8 used to be
piped into `tail` with the block ending on an `echo`, so the exit status was always 0 — the
gate could not fail no matter what broke. It now propagates every exit code, reports
`gate: FAIL (pytest=N black=N flake8=N isort=N)`, and isort joined the gate so import order
can no longer pass locally and fail at publish.

**Deploy.** 62 s → 45–50 s end to end, with per-phase timings printed on every run
(`mirror / preflight / snapshot / recreate / health / verify / worker`), a database snapshot on
every schema-carrying deploy, and an automatic rollback anchor per deploy. The health phase
dominates (~28 s), and the note says so plainly: shortening the healthcheck interval bought
2–4 s, not the 20–40 s first claimed, because the application itself takes ~26 s to become
healthy — probe cadence was never the constraint.

**Runtime.** Untouched, deliberately. Warm page renders measure ~5 ms, 29–32 ms cold. No
agent was spent on rendering because there were no milliseconds to manufacture.

## Security

This is a private archive of other people's hosted video, run on a home server. The threat
model has two edges: the archive must not expose this network, and it must not reach YouTube
from an address that identifies this network. Everything below is a defence against those two
things. It is not a claim of being audited, and it is not "military-grade" anything — it is
ordinary Docker and shell, checked into the tree where you can read every line.

**Container hardening** (`deploy/compose-v060-vpn.yaml`). Both application tiers — web and
celery worker — run with `cap_drop: ALL`, `read_only: true`, `no-new-privileges:true`, and as a
non-root user. Every runtime write path was enumerated and given a bind mount or a sized tmpfs;
a missed path fails loudly at boot rather than silently weakening the setting. Only the VPN
container publishes a port — Elasticsearch, Redis and the PO-token helper stay internal, and
Redis requires a password. Secrets come from an env file kept at mode 0600 outside the
repository.

**Egress through a tunnel, with a kill switch.** All containers share the VPN container's
network namespace, so archive traffic leaves from the tunnel, never the home IP. The VPN is a
hard compose dependency: no tunnel, nothing starts — an archive that silently falls back to
the home IP is worse than one that is briefly down. `deploy/ops/vpn-check.sh` verifies this
both ways: it confirms the app's exit address differs from the host's, and in `--killswitch`
mode stops the tunnel and proves the app has *no* route to the internet without it.

**Leak containment** (`deploy/ops/phy6-egress-check.sh`). A guard re-probes the public address
each tier actually egresses from and compares it to the host's live address. A single odd
answer is not enough to act on: a suspect needs a second independent probe and several
consecutive confirmed runs before the guard stops the leaking tier (worker first — it is the
process that scrapes), then restarts it on the first clean run. `egress-block.sh` complements
this with a `DOCKER-USER` firewall rule denying internet egress for LAN-only container
networks; because Docker flushes that chain whenever a network changes, cron re-applies it
every minute.

**Operational guards.** `ta-watchdog.sh` pings the worker, broker and web tiers separately and
restarts only the broken one. `phy6-disk-guard.sh` stops the app container when free space
crosses a hard floor (the application also refuses downloads below its own floor —
`backend/common/src/phy6_budget.py`), so the pool is never filled to death; it never deletes
anything. Deploys snapshot the database before anything that could change the schema and
refuse to proceed without a good snapshot.

**Publication hygiene** (`deploy/ops/publish.sh`). Pushing to the public mirrors is refused if
the working tree is dirty, if history matches credential-shaped patterns, if estate-identifier
patterns appear in the tree, in diffs or in unpublished commit messages, or if the pre-commit
hooks CI runs do not pass here first.

**What this does not protect against.** These are defences in a self-hosted threat model, and
they depend on the operator: keeping the Docker host patched (the containers share the host
kernel, and a kernel or daemon escape defeats all of the above); protecting the VPN account and
the 0600 env file, which the whole egress posture hangs on; remembering that the kill switch
prevents *leaks*, not *attribution* — the VPN provider still sees the traffic; and treating
backups as unverified until a restore has actually been drilled. Hardening limits what a
compromised process can do; it does not fix a vulnerability in the application.

## Built for agents

The point of the archive is that an agent can *use* it without touching YouTube and without
guessing. `mcp/ark2_mcp.py` is a stdio MCP server — no SDK, one dependency — that exposes:

| Tool | Returns |
| --- | --- |
| `search_transcripts` | the sentence, the second, the precision, a link |
| `search_videos` | which videos exist on a topic |
| `get_transcript` | the full track, segmented and timestamped |
| `search_comments` | comment text and commenters, ranked by likes |
| `coverage` | how much of the archive a transcript search can reach |
| `queue_pacing` | whether it is acquiring now, and why not |
| `transcribe_request` | queued local transcription of a silent video |

```jsonc
// mcp.json / claude_desktop_config.json
{ "mcpServers": { "ark2": {
    "command": "python", "args": ["/path/to/mcp/ark2_mcp.py"],
    "env": { "ARK2_URL": "http://archive.lan:8000", "ARK2_TOKEN_FILE": "/path/to/token" }
} } }
```

What that makes possible, in the shape a research agent actually gets asked for:

> *"Find me the tips and tricks for rebuilding a small-block engine, and make a list of the
> tools and parts I'd need to buy — specific to my engine."*

The agent searches transcripts (`search_transcripts`), follows the hits to full tracks
(`get_transcript`), pulls part numbers out of the sentences and the comments
(`search_comments`), and gives back a list where every line carries a timestamped link a
human can check. No YouTube request is made, no API key is spent, and the citation is to a
file this machine holds.

## Roadmap

Labelled honestly: none of this exists yet.

- **Acquisition from anywhere.** Ingest from local disk without a yt-dlp run; then any source
  a yt-dlp-style extractor reaches (Rumble, X, TikTok, …) as first-class channels.
- **Search that is not literal.** Vector search over transcripts for questions that do not
  share the archive's words, kept beside the exact-phrase path rather than replacing it.
- **Bookmarks over REST.** Save a video or a moment in it, addressable by API so an agent or
  a script can file something for later.
- **Media tools on the copy you own.** Export a clip, downsize for space, extract mp3, make
  a gif, and cull the video stream from audiobook-style videos — keep the audio track and a
  still frame, reclaim the rest.

## Operate it

Upstream's [installation docs](https://docs.tubearchivist.com/) remain the baseline: Django
+ Elasticsearch 9 + Redis, environment variables unchanged. What differs lives in
`deploy/` — a health-gated `redeploy.sh` with rollback, `beat-backup.sh`, a disk guard, a
cue-map rebuild, and `ops.env.example` for site values (only the example is tracked).
[`deploy/README.md`](deploy/README.md) covers upgrading an existing archive, rolling back
(and what a rollback cannot undo), minting an API token, and putting the egress behind a
VPN of your choice (`deploy/ops/setup-vpn.sh`, then `deploy/ops/vpn-check.sh` to prove it).

The gate that keeps this honest: `black`, `isort`, `flake8`, `codespell` and **1,635 backend
tests in 42 seconds**, run by `deploy/ops/gate.sh` and again by CI on every push.
`deploy/ops/publish.sh` refuses to push unless the same hooks pass locally first.

## Limitations

- Forked from upstream **v0.6.0** and does not track it. Later upstream releases are not
  merged, and their interface is not used here — so upstream's documentation and screenshots
  describe software you will not find in this tree.
- Every yt-dlp limitation applies.
- Caption coverage depends on what YouTube offered plus what you transcribed.
- The transcription queue needs a worker with whisper; without one, requests wait. **Yours to
  run.**
- The MCP server is a thin projection of the REST API — if the API refuses a request, the
  tool returns the refusal, not a guess.

## Documentation

| | |
| --- | --- |
| [Install with an agent](docs/AGENT-INSTALL.md) | the document you point an agent at |
| [What the fork changes](docs/FORK.md) | the behavioural changes that break silently if a merge drops them |
| [The archive's reason for existing](docs/ARC.md) | curation over mirroring, and why space is the binding constraint |
| [Where the time goes](docs/OPS-SPEED.md) | build, test, deploy and run, measured |
| [Recovery](docs/RECOVERY.md) | what to do when it is down, and what a rollback cannot undo |
| [Deletion](docs/DELETION.md) | how media leaves the archive, and what stays behind |
| [Brand and palette](assets/BRAND.md) | the hexes, what each one is for, and why the mark is never themed |

## Licence and attribution

GPL-3.0 — see [LICENSE](LICENSE). TubeArchivist is the work of Simon and its contributors: the
application, the API design and the acquisition engine are theirs and remain the foundation
here, and this project would not exist without them. The interface is no longer theirs — the
React SPA is being removed and replaced by the server-rendered shell described above. This
fork's contributions are the caption/cue subsystem, the transcription queue, the acquisition
controls, the priority layer, the backup manifest, that shell, the operational scripts, the MCP
server, and the hardening described above.

Not affiliated with the TubeArchivist project. Bugs belong here; their release notes describe
a different tree.
