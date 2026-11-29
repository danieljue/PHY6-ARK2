"""Reading a WebVTT caption file into cues, and searching inside it.

The archive stores a `.vtt` next to every video that has words. Story A2 is "read a
22-minute video in two minutes", A1 is "find the sentence I half remember", A3 is "cite it
with the second" -- all three are the same job: cues in order, each with a start time, that
can be filtered by words. So the parse is pure: a string in, a list of cues out, no file
access, no Elasticsearch, no request. Reading the file is `catalog.load_transcript`, which
has to contain a path.

Two things about real caption files shape the code. They arrive with CRLF, a BOM, and cue
settings on the timing line (`align:start position:0%`), because yt-dlp writes what YouTube
sent. And auto-generated ones repeat: the same line re-emitted in consecutive cues while the
speaker is still talking. A reader wants that once, spanning the whole interval, so identical
neighbours merge and everything else is left alone -- the parse does not try to be cleverer
than the source, because a transcript that silently drops lines is worse than a verbose one.
"""

from __future__ import annotations

import html
import re
from typing import NamedTuple

#: `<00:00:01.500>` and `<c.colorE5E5E5>` and `<v Speaker>` -- caption markup, not words.
_TAG = re.compile(r"<[^>]*>")
_TIMESTAMP = re.compile(
    r"^(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,2}):(?P<s>\d{2})[.,](?P<ms>\d{1,3})$"
)
_TIMING_LINE = re.compile(r"(?P<start>\S+)\s*-->\s*(?P<end>\S+)")
_BLOCKS_TO_SKIP = ("NOTE", "STYLE", "REGION")


class Cue(NamedTuple):
    """One spoken line. Times are seconds from the start of the video."""

    start: float
    end: float
    text: str

    @property
    def stamp(self) -> str:
        return timestamp(self.start)


def parse_seconds(raw: str) -> float:
    """`00:01:02.500` (or `01:02.500`) as seconds. Raises ValueError when it is not one.

    Refusing is the point: a cue whose start cannot be read must not become cue 0, because
    every timestamp link after it would then point at the wrong second while looking right.
    """
    match = _TIMESTAMP.match(raw.strip())
    if not match:
        raise ValueError(f"not a timestamp: {raw!r}")
    hours = int(match.group("h") or 0)
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    millis = int(match.group("ms").ljust(3, "0"))
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def timestamp(seconds: float) -> str:
    """Seconds as `2:03` or `1:02:03` -- the form a person reads, and a URL can carry."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _clean(lines: list[str]) -> str:
    """Cue body as one plain line: markup removed, entities decoded, whitespace collapsed."""
    joined = " ".join(line.strip() for line in lines)
    return " ".join(html.unescape(_TAG.sub("", joined)).split())


def parse(text: str) -> list[Cue]:
    """A .vtt document as ordered cues, identical neighbours merged."""
    body = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", body):
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines or lines[0].strip().startswith(_BLOCKS_TO_SKIP):
            continue
        if lines[0].strip().startswith("WEBVTT"):
            continue

        # The timing line is the first one with an arrow; anything above it is a cue id.
        index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if index is None:
            continue
        match = _TIMING_LINE.search(lines[index])
        if not match:
            continue
        try:
            start = parse_seconds(match.group("start"))
            end = parse_seconds(match.group("end"))
        except ValueError:
            continue

        spoken = _clean(lines[index + 1 :])
        if not spoken:
            continue
        if cues and cues[-1].text == spoken:
            # The same line, still being spoken: extend the interval instead of repeating.
            previous = cues[-1]
            cues[-1] = Cue(previous.start, max(previous.end, end), spoken)
            continue
        cues.append(Cue(start, end, spoken))
    return cues


def search(cues: list[Cue], query: str) -> list[Cue]:
    """Cues containing every word of `query`, case-insensitively.

    Every word, not any: two words that appear in different parts of a long cue would
    otherwise match everything, and the reader is looking for a phrase they half remember.
    """
    terms = [term for term in query.lower().split() if term]
    if not terms:
        return list(cues)
    return [cue for cue in cues if all(term in cue.text.lower() for term in terms)]


def highlight(text: str, query: str) -> str:
    """`text` with each query word wrapped in <mark>, for the template.

    Returns HTML, so the caller must render it with `|safe`. The text has already been
    tag-stripped and entity-decoded by `parse`, and the only thing added here is the
    `mark` element, so there is no user input in the result that was not in the caption
    file -- and the query is escaped before it becomes a pattern.
    """
    terms = sorted({t for t in query.lower().split() if t}, key=len, reverse=True)
    if not terms:
        return html.escape(text)
    pattern = re.compile("|".join(re.escape(term) for term in terms), re.IGNORECASE)
    out, last = [], 0
    for match in pattern.finditer(text):
        out.append(html.escape(text[last : match.start()]))
        out.append(f"<mark>{html.escape(match.group(0))}</mark>")
        last = match.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def summarise(cues: list[Cue]) -> dict:
    """What the page says above the transcript: how much talk, how long."""
    if not cues:
        return {"cues": 0, "spoken": 0, "first": None, "last": None, "words": 0}
    words = sum(len(cue.text.split()) for cue in cues)
    spoken = int(cues[-1].end - cues[0].start)
    return {
        "cues": len(cues),
        "spoken": spoken,
        "first": cues[0].start,
        "last": cues[-1].end,
        "words": words,
    }
