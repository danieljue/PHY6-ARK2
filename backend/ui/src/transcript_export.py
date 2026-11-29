"""Portable transcripts: the cues the player shows, as VTT, SRT or plain text.

The watch page parses the caption file with `ui.src.transcript.parse` and renders the
result as rows. Export is the same list in the same order, serialised for the reader who
wants to leave the browser: a subtitle editor (VTT), a video player (SRT), or a document
(TXT). The parse is reused rather than re-invented because the whole point of the export
is to contain exactly what the page showed -- same cues, same start times -- and two
parsers guarantee two answers.

What the parse does to the text decides what the export can promise:

* markup (`<c>`, `<v Speaker>`, `<00:00:01.500>`) and entities are gone, and repeated
  auto-caption neighbours are merged -- so every format carries the cleaned text the page
  renders, including VTT. A subtitle editor can read a plain line fine; it cannot read
  YouTube's markup the way YouTube's player did.
* cue settings (`align:start position:0%`) are not carried: `parse` drops the settings
  part of the timing line, and re-attaching text-position hints to text that has been
  re-merged and re-wrapped would position nothing truthfully. A VTT cue without settings
  is valid everywhere; a wrong position is not.
* a cue the parser refused (bad timestamp, no text) is not in the page and is not in the
  export either. Nothing is re-numbered, re-timed or zeroed to fill the gap.

Every builder joins lines with explicit `\\n`. No platform translation happens anywhere
between here and the response body: hashed artifacts of this archive have been bitten by
CRLF before.
"""

from __future__ import annotations

from ui.src import transcript as transcripts

#: format -> (Content-Type, file extension). The three facts a response needs about the
#: file it is handing over, in one table, so the view cannot mix a type with a name.
FORMATS = {
    "vtt": ("text/vtt", "vtt"),
    "srt": ("application/x-subrip", "srt"),
    "txt": ("text/plain; charset=utf-8", "txt"),
}

_BLOCK_GAP = "\n\n"


def stamp(seconds: float, decimal: str = ".") -> str:
    """Seconds as `HH:MM:SS.mmm` (VTT) or `HH:MM:SS,mmm` (SRT).

    Milliseconds are the single source of truth: the whole timestamp is rounded to
    milliseconds once, so `.000` boundaries cannot render as `00:00:60.000` and a cue
    start never shifts by a millisecond between the page and the file.
    """
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, ms = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{decimal}{ms:03d}"


def build_vtt(cues: list[transcripts.Cue]) -> str:
    """A WEBVTT document. The header, then one block per cue."""
    blocks = ["WEBVTT"]
    for cue in cues:
        blocks.append(f"{stamp(cue.start)} --> {stamp(cue.end)}\n{cue.text}")
    return _BLOCK_GAP.join(blocks) + "\n"


def build_srt(cues: list[transcripts.Cue]) -> str:
    """SubRip: numbered cues, comma before the milliseconds -- the one place SRT and
    VTT differ, and the mistake every hand-rolled converter has made once."""
    blocks = []
    for number, cue in enumerate(cues, start=1):
        blocks.append(
            f"{number}\n{stamp(cue.start, ',')} --> {stamp(cue.end, ',')}\n{cue.text}"
        )
    return _BLOCK_GAP.join(blocks) + "\n" if blocks else ""


def build_txt(cues: list[transcripts.Cue]) -> str:
    """One line per cue, no timestamps: the transcript for pasting into a document."""
    return "".join(f"{cue.text}\n" for cue in cues)


def build(cues: list[transcripts.Cue], fmt: str) -> str:
    """The document for one of the three formats. Refuses a format it does not have."""
    if fmt == "vtt":
        return build_vtt(cues)
    if fmt == "srt":
        return build_srt(cues)
    if fmt == "txt":
        return build_txt(cues)
    raise ValueError(f"not an export format: {fmt!r}")
