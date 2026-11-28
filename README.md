<div align="center">

<img src="assets/ark2-hero.svg" alt="PHY6 ARK2 — a private video archive that answers questions" width="900">

**A private video archive that answers questions — and tells you the second it was said.**

**PHY6-ARK2 v1.0.0** · built on [TubeArchivist](https://github.com/tubearchivist/tubearchivist) v0.6.0

</div>

ARK2 keeps a copy of the videos you chose to keep, and makes that copy *answerable*. Ask it
what was said about valve lash and it comes back with the sentence, the exact second, and a
link that starts playback there — including for the multi-hour streams YouTube never
captioned, because ARK2 can transcribe them itself on your own GPU.

It is built on [TubeArchivist](https://github.com/tubearchivist/tubearchivist) v0.6.0 and it
is not upstream: subscriptions, downloads, playback and playlists are that project's work.
Everything below is what this fork adds, and every row says whether it runs today.

**Why 1.0, not 0.6.x.** The version number used to track upstream's, which stopped being true
the moment this tree carried captions the upstream does not have, a transcription queue, a
citation-precise cue map and its own pacing. `v1.0.0` is this project's own number; the
upstream base it descends from is recorded in `settings.TA_UPSTREAM_VERSION` (`v0.6.0`) and
never inferred. Tags follow the same rule — `v1.0.0` is ARK2's release, upstream's `v0.6.0`
tag is their commit, kept in the history for attribution.

---

## What this fork does that the upstream does not

| Capability | What it means | Status |
| --- | --- | --- |
| **Search the speech** | Captions and comments, not just titles. Each hit carries the second it was spoken, whether that second is exact or approximate, and a link that plays from there. | **shipped** |
| **Caption the streams** | A video with no caption track can be transcribed locally by a GPU worker; the result is added as a new track and an existing caption is never overwritten. | **shipped** (queue, API, UI; the worker is yours to run) |
| **Know what is reachable** | A coverage report: captioned vs silent, by caption source, so "nothing was said about it" can be distinguished from "no transcript exists yet". | **shipped** |
| **Pace the acquisition** | A per-hour ceiling, one voice towards YouTube at a time, jitter that backs off when pushed, and a disk floor that refuses to start rather than fill the pool. | **shipped** |
| **Leave through somewhere else** | The stack egresses through a VPN tunnel, with a kill switch: no tunnel, no internet, no archive. Provider-agnostic — two commands and your own credentials. | **shipped** |
| **Say what it did** | Every run records why it stopped — allowance spent, disk floor, stop pressed, YouTube pushing back — and a refused write is never reported as success. | **shipped** |
| **Survive its own operations** | Health-gated deploys with automatic rollback, a database snapshot per deploy, and backups that carry a manifest of counts and hashes a restore verifies. | **shipped** |
| **Be readable by an agent** | A small MCP server exposes search-the-speech, transcripts, comments, coverage and pacing as tools. | **shipped** (`mcp/`) |
| **Semantic search** | Vector search across transcripts, so "what did they say about *this idea*" need not share my words. | **roadmap** |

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
- **A UI refresh.** The interface is upstream's; it deserves to look like what this has
  become.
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

The gate that keeps this honest: `black`, `isort`, `flake8`, `codespell` and 748 backend
tests, plus `eslint` and `prettier --check` on the frontend. CI runs it on every push, and
`deploy/ops/publish.sh` runs the same hooks locally before it will push anything.

Not in the gate yet: `tsc --noEmit` passes today and `vitest` has no CI job, so neither is
claimed here until a workflow actually runs them.

## Limitations

- Tracks upstream **v0.6.0**; it is not a drop-in for later upstream releases.
- Every yt-dlp limitation applies.
- Caption coverage depends on what YouTube offered plus what you transcribed.
- The transcription queue needs a worker with whisper; without one, requests wait.
- The MCP server is a thin projection of the REST API — if the API refuses a request, the
  tool returns the refusal, not a guess.

## Licence and attribution

GPL-3.0 — see [LICENSE](LICENSE). TubeArchivist is the work of Simon and its contributors;
the application, the UI and the API design are theirs, and upstream's documentation still
describes most of what you see. This fork's contributions are the caption/cue subsystem, the
transcription queue, the acquisition controls, the priority layer, the backup manifest, the
operational scripts, the MCP server, and the hardening described above.

Not affiliated with the TubeArchivist project. Bugs belong here; upstream release notes
describe a different tree.
