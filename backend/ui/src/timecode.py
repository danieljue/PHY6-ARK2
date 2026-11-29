"""Plain text in, one kind of markup out: timecodes seek, URLs open, everything else
is escaped text.

The product thesis is "what was said, and in which second", so every timestamp a
reader can see must be a link whose address is that second -- the same `?t=` the
watch page's cues already carry. Comments and video descriptions are the two places
timestamps arrive as free text, and they share this one function so the two cannot
grow different rules.

What turns into a link is deliberately narrow, because the same shape lies about
other numbers:

* `12:34` and `1:23:45` seek; `3:4` (one-digit seconds), `16:9` (an aspect ratio is
  also just two small numbers apart) and `75:30` (minutes past 59 mean the writer
  meant `1:15:30`) stay text. Seconds must be two digits and both fields 0-59 --
  the same read a clock gets.
* A timecode inside a word (`abc12:34`) or joined to another stamp (`12:34:56:78`)
  is not a citation; the lookarounds refuse it.
* Anything matched as an http(s) URL is linked first and never re-scanned, so a
  URL that contains `12:34` does not grow a second anchor inside it.
* The source text is escaped unconditionally; the only raw HTML this function adds
  is its own anchors, so the result is safe to render with `|safe` and autoescape
  is never defeated for user words.
"""

from __future__ import annotations

import html
import re

from django.utils.safestring import SafeString, mark_safe

_URL = re.compile(r"https?://[^\s]+", re.IGNORECASE)

#: Standalone stamps only: not preceded by a word character or a colon (which kills
#: `abc12:34` and the tail of `1:23:45:67`), not followed by one (which kills `12:345`
#: and `12:34:56:78`). One-digit seconds (`3:4`) cannot match the `\\d{2}` at all.
_TIMECODE = re.compile(
    r"(?<![\w:])(?:(?P<h>\d{1,3}):)?(?P<m>\d{1,2}):(?P<s>\d{2})(?![\w:])"
)

#: Punctuation a sentence hangs on a URL does not belong to the URL. The quote
#: characters are last-resort: an unclosed quote in a comment is likelier than a
#: URL that genuinely ends in one.
_URL_TRAILING = ".,;:!?)\"'"

_ANCHOR_ATTRS = ' rel="noopener noreferrer" target="_blank"'


def _seconds(match: re.Match) -> int | None:
    """A stamp as seconds, or None when the fields cannot be clock time.

    Minutes past 59 are refused because they are almost always an hour written
    without the hour field (`75:30`), and a wrong seek points at the wrong second
    while looking right.
    """
    hours = int(match.group("h") or 0)
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    if minutes > 59 or seconds > 59:
        return None
    return hours * 3600 + minutes * 60 + seconds


def _link_timecodes(text: str) -> str:
    """The timecodes inside text that is already known to be outside any URL."""
    out: list[str] = []
    last = 0
    for match in _TIMECODE.finditer(text):
        seconds = _seconds(match)
        if seconds is None:
            # Not a citation: leave it for the next slice's escaped text.
            continue
        out.append(html.escape(text[last : match.start()]))
        out.append(f'<a href="?t={seconds}">{html.escape(match.group(0))}</a>')
        last = match.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def linkify(text: str | None) -> SafeString:
    """Plain text as HTML: timecodes seek the player, URLs open in a new tab.

    Returned marked safe, because every character of the input has been escaped
    here; the caller must not run it through another escaping pass, or a link
    becomes visible markup.
    """
    text = text or ""
    out: list[str] = []
    last = 0
    for match in _URL.finditer(text):
        out.append(_link_timecodes(text[last : match.start()]))
        url = match.group(0)
        trimmed = url.rstrip(_URL_TRAILING)
        out.append(
            f'<a href="{html.escape(trimmed, quote=True)}"{_ANCHOR_ATTRS}>'
            f"{html.escape(trimmed)}</a>"
        )
        out.append(html.escape(url[len(trimmed) :]))
        last = match.end()
    out.append(_link_timecodes(text[last:]))
    return mark_safe("".join(out))
