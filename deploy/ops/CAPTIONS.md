# Captions: where they live, and the cue map

What an agent or a future operator needs to know to answer "where in the archive does
somebody say X", to rebuild the caption layer, and to understand what a returned
timestamp actually promises.

## The three places captions exist

| layer | what it is | where |
|---|---|---|
| the `.vtt` file | per-cue truth, written when the video was downloaded or transcribed | `$TA_MEDIA_DIR/<channel_id>/<youtube_id>.<lang>.vtt` |
| the `ta_video` document | which tracks a video has (`subtitles.name`, `subtitles.source`) | `ta_video` index |
| the `ta_subtitle` document | the searchable text, **five cues glued into one document** | `ta_subtitle` index |

`ta_subtitle` holds one document per five cues, not per cue. That was a choice made for
search quality and it costs citation precision -- see below.

## Timestamps are TEXT

`subtitle_start` and `subtitle_end` are strings (`"00:00:05.759"`). Sorting on them sorts
alphabetically, which is wrong at 1 hour. Sort on `subtitle_index` instead.

## The chunk problem, and the cue map

A chunk knows only where its **first** cue starts. Ask about a sentence in the middle of a
chunk and a naive citation points at the chunk: typically 5-20 seconds early, and up to
about a minute for slow speech.

Re-cutting to one document per cue was rejected: it makes citations exact and breaks
phrase search across cue boundaries ("torque on the barrel nut" routinely spans two cues
of YouTube's captions), which is most of what `said` does.

Instead each document carries two integer arrays:

| field | meaning |
|---|---|
| `cue_starts` | milliseconds, one per cue in the chunk -- the citation times |
| `cue_offsets` | character positions in `subtitle_line` where each cue's text begins |
| `cue_mapped_at` | when the map was written (`%Y%m%dT%H%M%S`) |

No text is duplicated and the document count is unchanged. A document without these
fields is simply unmapped, and `said` reports `precision: "chunk"` for it.

## Filling the map in

```bash
# dry run: reports what it would do and writes nothing
python manage.py precise_captions --limit 50

# one video, then a batch
python manage.py precise_captions --video FUkM1cmSurU --apply
python manage.py precise_captions --limit 500 --apply
```

Run it inside the web container (`docker exec ta-v060 python manage.py ...`) -- it reads
the media mount and talks to Elasticsearch directly.

The command is **idempotent**: documents that already have `cue_starts` are skipped.
`--refresh` rewrites them anyway. There is no bookkeeping to lose, so a batch interrupted
by a deploy simply resumes with the next run.

### Why it can be trusted

Offsets are located **inside the stored `subtitle_line`**, not in a text rebuilt from the
`.vtt`. Every cue must be found, in order, in the document that already exists -- a
stricter claim about what matters, and immune to the whitespace trivia (YouTube's json3
cues keep trailing spaces that a `.vtt` round-trip need not preserve) that made an
equality check refuse 100% of three real videos.

A document whose cues cannot be located is **skipped and counted**, never written with
guessed offsets. Chunks absent from the index are counted separately from text
disagreements: the first is a truncated tail, the second is a real inconsistency.

## What a returned timestamp promises

`said` returns `precision` on every hit:

- `"cue"` -- the searched phrase was located inside the chunk and the start is that
  cue's own start. `excerpt` carries that cue's text alone.
- `"chunk"` -- no map on the document, or the phrase could not be located (a hit from a
  relaxation rung that matched different words, for instance). The start is the chunk's
  first cue; the citation is honest about being coarser.

`link` always follows whichever start was used, so a `?t=` deep link never disagrees with
`start_seconds`.

## Coverage, measured

```
ta_subtitle                10,435,034 documents (1 shard, 0 replicas)
videos with a caption track   203,200   auto 184,144 / user 19,054 / asr 2
videos with no caption track   34,757   (exact; Elasticsearch's 10,000 cap is disabled)
```

`es_query` answers those numbers directly, e.g.
`{"missing": ["subtitles.name"], "size": 0}`.

## Rebuilding this layer from nothing

1. Videos must exist in `ta_video` with `media_url` set and the `.vtt` present beside the
   media file. Without the file there is nothing to map -- no offsets are invented.
2. `python manage.py precise_captions --limit N --apply` in batches.
3. Verify: pick a video, then
   `GET /api/said/?q=<phrase>&video=<id>` and confirm `precision: "cue"` and a
   `start_seconds` that matches the cue in the `.vtt`.

Tests covering the parser, the chunker and the offset logic:
`backend/common/tests/test_src/test_cuemap.py` (20 tests, one of which asserts the
rebuilt chunk equals the text actually stored for a real archived video).
