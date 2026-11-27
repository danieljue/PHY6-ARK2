"""Per-cue positions inside the caption chunks the index already stores.

The problem
-----------
A caption document holds five cues glued together, and carries only the first cue's
start. So a citation is the start of the chunk, not of the sentence: ask about a line
said at 00:04:30 in a chunk that begins at 00:04:11 and the link is 19 seconds early.

The fix, and why not simply re-cut
----------------------------------
Re-cutting to one document per cue would make citations exact but break phrase search
across cue boundaries -- "torque on the barrel nut" routinely spans two cues of
YouTube's captions. So the chunks stay exactly as they are and each document gains two
small integer arrays: where each cue starts (milliseconds, for citation) and where each
cue's text begins in ``subtitle_line`` (character offset, for finding which cue a match
fell in). No text is duplicated, no document count changes, and a phrase that spans
cues still matches.

What this module refuses to do is guess: :func:`build_chunks` reproduces the fork's own
chunking (``SubtitleCue.create_documents``), so the caller can compare the rebuilt line
with the indexed one and skip a document they do not match, instead of writing offsets
that point at the wrong words.
"""

from __future__ import annotations

import re

#: How many cues the fork glues into one document.
CHUNK_SIZE = 5

_TIMING = re.compile(
    r"^(?P<start>\d{1,2}:\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*(?P<end>\d{1,2}:\d{2}:\d{2}[.,]\d{1,3})"
)
_TAGS = re.compile(r"<[^>]+>")


def to_ms(stamp: str) -> int:
    """'00:04:30.500' -> 270500. VTT allows a comma as the decimal separator."""
    clean = stamp.strip().replace(",", ".")
    parts = clean.split(":")
    if len(parts) == 3:
        hours, minutes, seconds = parts
    elif len(parts) == 2:
        hours, (minutes, seconds) = "0", parts
    else:
        raise ValueError(f"not a timestamp: {stamp!r}")
    seconds, _, millis = seconds.partition(".")
    millis = (millis + "000")[:3]
    return (
        int(hours) * 3_600_000
        + int(minutes) * 60_000
        + int(seconds) * 1000
        + int(millis)
    )


def to_hms(ms: int) -> str:
    """270500 -> '00:04:30.500' -- the format the caption index stores."""
    ms = max(0, int(ms))
    hours, rest = divmod(ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def parse_vtt(text: str) -> list:
    """WebVTT -> [{start_ms, end_ms, text}], with the cue text normalised.

    Handles what YouTube actually emits: a WEBVTT header with Kind/Language lines, NOTE
    blocks, numeric cue identifiers, cue settings after the arrow, inline <c>/<i> tags
    and the byte-order mark some files start with.
    """
    cues = []
    block = []

    def flush() -> None:
        if not block:
            return
        timing_at = None
        for position, line in enumerate(block):
            if "-->" in line:
                timing_at = position
                break
        if timing_at is None:
            block.clear()
            return
        match = _TIMING.match(block[timing_at].strip())
        if not match:
            block.clear()
            return
        # Lines inside one cue are joined with a newline, not a space: that is how the
        # fork's cue text is built from YouTube's json3 events, and the chunker appends
        # later cues as " " + text + "\n". Joining with a space here would shift every
        # offset after the first line break and put citations on the wrong words.
        body = "\n".join(
            _TAGS.sub("", part).strip()
            for part in block[timing_at + 1 :]
            if part.strip()
        )
        body = "\n".join(line for line in body.splitlines() if line.strip())
        if body:
            cues.append(
                {
                    "start_ms": to_ms(match.group("start")),
                    "end_ms": to_ms(match.group("end")),
                    "text": body,
                }
            )
        block.clear()

    for raw in (text or "").lstrip("\ufeff").splitlines():
        if raw.strip():
            block.append(raw)
        else:
            flush()
    flush()
    return cues


def build_chunks(cues: list, size: int = CHUNK_SIZE) -> list:
    """Rebuild the indexed documents, keeping each cue's position inside them.

    Mirrors the fork's chunking exactly: the first cue's text, then for every later cue
    " " + text + "\\n". If this drifts from the server, the verification step catches it
    -- which is the point of computing it here rather than trusting it.
    """
    chunks = []
    for start in range(0, len(cues), size):
        group = cues[start : start + size]
        if not group:
            continue
        line = group[0]["text"]
        cue_starts = [group[0]["start_ms"]]
        cue_offsets = [0]
        for cue in group[1:]:
            line += f" {cue['text']}\n"
            cue_starts.append(cue["start_ms"])
            cue_offsets.append(len(line) - len(cue["text"]) - 1)
        chunks.append(
            {
                "subtitle_index": len(chunks) + 1,
                "subtitle_line": line,
                "subtitle_start": to_hms(group[0]["start_ms"]),
                "subtitle_end": to_hms(group[-1]["end_ms"]),
                "cue_starts": cue_starts,
                "cue_offsets": cue_offsets,
            }
        )
    return chunks


def _normalise(line: str):
    """Collapse whitespace runs and keep a map back to original positions.

    The chunker separates cues with "\\n " (a newline and a space), so a phrase that
    spans two cues is not a substring of the raw line even though Elasticsearch's
    analyser happily matches it. Searching the normalised form finds it; the position
    map puts the hit back where it actually sits so cue offsets still apply.
    """
    out = []
    positions = []
    previous_space = False
    for original, char in enumerate(line):
        if char.isspace():
            if previous_space:
                continue
            out.append(" ")
            positions.append(original)
            previous_space = True
        else:
            out.append(char)
            positions.append(original)
            previous_space = False
    return "".join(out), positions


def locate_offsets(line: str, cue_texts: list) -> list | None:
    """Where each cue's text begins inside an already-stored chunk, or None.

    Reproducing the stored line exactly is the wrong way to earn trust: YouTube's json3
    cues carry trailing spaces that a round-trip through a .vtt need not preserve, so an
    equality check refuses work over a difference of one space. Locating each cue in the
    text that is actually stored is both stricter about what matters -- every cue must be
    found, in order -- and immune to whitespace trivia.
    """
    if not line or not cue_texts:
        return None

    normalised, positions = _normalise(line)
    haystack = normalised.lower()
    offsets = []
    cursor = 0
    for text in cue_texts:
        needle = " ".join((text or "").split()).lower()
        if not needle:
            return None
        found = haystack.find(needle, cursor)
        if found < 0:
            return None
        offsets.append(positions[found])
        cursor = found + 1
    return offsets


def cue_text_at(line: str, offsets: list, index: int) -> str:
    """The text of one cue, sliced out of the chunk using its offsets."""
    if not line or not offsets or index < 0 or index >= len(offsets):
        return ""
    start = offsets[index]
    end = offsets[index + 1] if index + 1 < len(offsets) else len(line)
    return line[start:end].strip()


def cue_for_match(chunk: dict, phrase: str) -> dict | None:
    """Which cue does ``phrase`` fall in, and when does that cue start?

    Uses the character offsets to answer exactly; returns None when the phrase is not
    found, or when the document predates the cue map (no offsets to consult).
    """
    line = chunk.get("subtitle_line") or ""
    offsets = chunk.get("cue_offsets") or []
    starts = chunk.get("cue_starts") or []
    if not offsets or not starts or not phrase:
        return None

    normalised, positions = _normalise(line)
    needle = " ".join(phrase.split()).lower()
    found = normalised.lower().find(needle)
    if found < 0:
        return None
    position = positions[found]

    index = 0
    for cursor, offset in enumerate(offsets):
        if offset <= position:
            index = cursor
        else:
            break
    if index >= len(starts):
        return None
    return {
        "cue_index": index,
        "cue_start_ms": starts[index],
        "cue_start": to_hms(starts[index]),
        # how far into the chunk the sentence actually is
        "offset_seconds": round((starts[index] - starts[0]) / 1000, 3),
    }
