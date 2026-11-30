# What it looks like

Screenshots of the server-rendered shell — the interface this fork actually runs. No framework,
no build step: every page below is HTML from the server plus one 5 KB script.

## Find the sentence, not just the video

<img src="assets/v2/find.png" alt="Search results, each with the second it was said" width="900">

One word, 2,574 matches, each row carrying the channel, length, size and date — and for the
videos with a transcript, the second inside the video where the word was spoken.

## Every transcript line is a citation

<img src="assets/v2/video.png" alt="A video page, scrolled to the transcript" width="900">

The sidebar states it: *69 cues, from 2s to 5m 02s. Each timestamp is a link: the address is
the citation.* Click a line and playback starts at that second; the URL is the evidence.

## The queue

<img src="assets/v2/queue.png" alt="The download queue" width="900">

Bulk actions on a selection, the same three gestures on a whole page (“move this page to the
top”), per-item actions, and filters that are dropdowns — they submit on change with
JavaScript, and the Apply button works without it. Ticking is per click: no script remembers
it across pages, so nothing you did not ask for is acted on later.

## Channels

<img src="assets/v2/channels.png" alt="Channels, with coverage at a glance" width="900">

Subscribed channels with what is already held and what is missing, so an empty search means
"nothing was said" rather than "nothing downloaded yet".

## Status

<img src="assets/v2/status.png" alt="What the stack is doing, and why" width="900">

Runs report why they stopped — allowance spent, disk floor, stop pressed, YouTube pushing
back — because a refused write reported as success is how archives quietly rot.

## The log, without leaving the shell

<img src="assets/v2/logs.png" alt="The durable log, read in the tail" width="900">

Server-rendered from the rotating file the app and the worker both write: 100, 500 or 2000
lines, a substring filter, a level, and an opt-in refresh that is a `<meta>` tag rather than a
timer. Staff-only and read-only, and the page says which size it actually used — a malformed
URL cannot make it claim a tail it did not serve.

## Library, and the transcription queue

| | |
|---|---|
| <img src="assets/v2/library.png" alt="Library" width="430"> | <img src="assets/v2/asr.png" alt="The transcription queue" width="430"> |
| Everything held, with the words it contains | The queue for streams nobody captioned |

## Brand

![The PHY6 ARK2 palette](assets/phy6-ark2-palette.svg)

The archive carries PHY6's house mark: the section sign, in the brand mint `#3cdbc0` on
`#2d2d2d`, the same lockup as the PHY6 wordmark. The mark is a glyph rather than drawn paths
because the brand's own vector file is one too, and the fallback stack keeps it reading as a
section sign wherever the brand face is absent.

| File | Use |
| --- | --- |
| `assets/phy6-ark2-icon.svg` · `.png` | avatar and favicon; the shell serves it from its own static |
| `assets/phy6-ark2-logo-dark.svg` · `.png` | wordmark on dark backgrounds |
| `assets/phy6-ark2-logo-light.svg` · `.png` | wordmark on light backgrounds |
| `assets/phy6-ark2-social-preview.jpg` | repository social preview, 1280 × 630 |

---

The base application, its original interface and the videos made about it are
[upstream's work](https://github.com/tubearchivist/tubearchivist). The screens above are this
fork's replacement interface.
