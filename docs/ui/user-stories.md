# User stories for the archive UI

Written 2026-11-28, before P2 of the shell (`/v2/`) was built. Every story is written
against a capability the archive actually has; where it does not, the story says so and the
gap becomes work rather than a wish.

The point of writing them down is that a UI decision is only arguable against a story.
"No JavaScript" is not a principle, it is a consequence of Tom reading a transcript on a
phone over a VPN at lunch; "the rail" is not a layout preference, it is Tom not losing his
place when a download starts.

---

## 1. Who is in here

| Persona | Who | What they do | What they hate |
|---|---|---|---|
| **Tom** | the owner, watching and curating | finds videos, reads transcripts, nominates work, decides what stays | losing his place, waiting for a spinner, a button that lies |
| **Operator** | the same person, at 23:00 | deploys, checks the queue is moving, flips the scheduler, reads a failure | having to ssh to learn whether anything is happening |
| **Reader** | a guest account, or Tom on a phone | reads a transcript, follows one citation, searches a phrase | a page that needs 540 KB of JavaScript to show text |
| **Future me** | whoever reads this in six months | trusts the numbers on the screen, or knows which ones are soft | being told "all good" by a page that cannot know |

Tom is the centre of gravity. The other three exist so that Tom's conveniences do not
become their hazards.

---

## 2. Stories, grouped by the job being done

Each story: the situation, what Tom does, and what has to be true for the story to end well.
The acceptance line is the part a test can hold.

### A. Watching — "what was said, and in which second"

**A1. The quote hunt.** Tom remembers a sentence from a video he watched months ago — "the
firing order is wrong if the cam is degreed 4 degrees off" — and wants to find it again. He
opens the video and types three words into the transcript box.
*Ends well:* the cues containing all three words are the only ones shown, each with a
timestamp, and clicking one seeks the player to that second.
*Acceptance:* `?q=` filters server-side; each result is a link to `?t=<seconds>`; the page
works with scripting off.

**A2. Reading, not watching.** Tom wants the content of a 22-minute engine build without
watching it. He reads the transcript.
*Ends well:* the cues are dense, timestamped, and read like prose at ~75 characters a line;
scrolling the transcript does not fetch anything.
*Acceptance:* one HTML response carries the whole transcript; no `<script>`; cue text is
plain (no caption markup), line length constrained by CSS `max-width` in `ch`.

**A3. The citation.** Tom pastes a quote into a forum post with the second it was said.
*Ends well:* every cue has a stable anchor he can copy, and the URL opens at that second.
*Acceptance:* each cue renders `?t=123` in its own link; the page accepts `?t=` and renders
the cue list with that cue marked as current.

**A4. No words yet.** The video has no caption track — one of ~33k. Tom wants the words
anyway.
*Ends well:* the page says there is no transcript **and** offers one action: nominate it for
transcription, which puts it at the front of the GPU batch. When he comes back, the page tells
him whether it is queued, claimed, finished, or (for a clip with no speech) finished with
nothing to show.
*Acceptance:* state is read from `asrqueue.video_state` — `done`, `requested`, `claimed`,
`no-speech`, `none` — and each state has different copy; the control is a POST that cannot
be triggered by a page load.

**A5. The four-second clip.** The ASR engine finished and wrote nothing because the audio is
engine noise. Tom must not be told the words exist.
*Ends well:* the page says "no speech was found in this audio" instead of showing an empty
transcript box.
*Acceptance:* `no-speech` is its own state with its own sentence; an empty transcript never
renders as a blank success.

### B. Curation — "is this worth keeping, and what else is here"

**B1. The channel rabbit hole (the owner's own example).** Tom sees an interesting video from
a channel in the archive. He wants to know whether the archive has more from that channel, and
what of it he has not got.
*Ends well:* one click from the watch page lands on the channel page: how many videos are in
the archive, how many have transcripts, and the newest first. The count of what is *missing*
is stated as unknown rather than guessed, because the archive cannot know what a channel
publishes today without asking YouTube.
*Acceptance:* channel page shows `in archive`, `with transcript`, `without transcript` from
two terms queries; a filter switches the list to captionless-only; paging is server-side.

**B2. Keywords across the archive.** Same instinct, different axis: Tom wants the other videos
about a subject, not from the channel.
*Ends well:* a search box on every page returns videos ranked by title relevance with the
channel and duration visible, and a filter for "has transcript".
*Acceptance:* search reuses the same field list and refusal rules as the queue
(`title^3`, `channel_name^2`), returns 400 on a malformed filter rather than ignoring it.

**B3. Triage at scale.** 241.8k rows are queued. Tom wants to know which channels are eating
the space before deciding to ignore them.
*Ends well:* the queue page's rail already shows pending/ignored; the channel page shows that
channel's share of the backlog.
*Acceptance:* no new number appears on screen that is not read from the index in the same
request.

**B4. The bad download.** A video is in the archive, played, and is 12 seconds of black.
*Ends well:* the watch page shows the file size and whether media exists, so a zero-byte or
missing file is visible without ssh. (Not built in P2 — the page shows duration and download
date; media presence is P3 with the repair action that must go through the deletion gate.)

### C. Operating — "is it working, and stop it if it is not"

**C1. The 23:00 check.** Tom wants to know whether the archive is downloading and whether the
scheduler is on, without ssh.
*Ends well:* the switch and the pending count are in the rail of the queue page, both read
fresh on each request, and the switch says what it does to a run already in flight.
*Acceptance:* already live; `POST /v2/queue/auto/` is the only state change on that page.

**C2. The honest refusal.** Tom clicks something the archive cannot do — a page that does not
exist, a sort that does not exist, a video id that is not an id.
*Ends well:* he is told which, in one sentence, with a link back to something that works.
*Acceptance:* 400 with the reason in the body for bad input; 404 page names the id it could
not find; never a blank page or a silent redirect.

**C3. The number that is soft.** Tom reads a count on screen and needs to know how much to
trust it.
*Ends well:* a count that could not be read says "unknown" and never zero; a count that is a
subset says what it is a subset of.
*Acceptance:* the queue rail's fallback is the literal string `unknown — not zero`.

### D. Reading anywhere — HCI constraints the stories impose

**D1. Phone over the VPN.** Tom reads a transcript on a phone, one-handed, in portrait.
*Ends well:* no horizontal scrolling, tap targets ≥ 44 px, the primary action within thumb
reach at the top of the rail, and the transcript reflows instead of scaling.
*Acceptance:* the rail becomes a block above the content under 1100 px (already in
`ui.css`); no fixed-width element wider than the viewport.

**D2. Keyboard only.** Tom is on a laptop with a bad trackpad, or a reader with no mouse.
*Ends well:* every control is a `<button>` or `<a>`, focus is visible, tab order follows the
reading order, and nothing important is an image.
*Acceptance:* the study found 65 `<img>`-as-button in the SPA; the shell ships zero. Each
page's interactive elements are enumerable from the HTML.

**D3. Slow link.** The NAS is behind a VPN and Tom is on hotel wifi.
*Ends well:* the page is useful at 4.5 KB gzip; nothing on it waits for a script, and a
second page is one navigation.
*Acceptance:* gzip budget of the queue page ≤ 12 KB; transcript pages ≤ 60 KB (they carry
prose); no request is made after the document arrives.

---

## 3. What the stories decided, and why

| Decision | Story that forced it | What it rules out |
|---|---|---|
| Server-rendered, zero JS | A2, D3 | a spinner between the click and the words |
| Sticky rail for state, content in the flow | C1, A4, D1 | status blocks pushing the transcript down mid-read |
| Everything list-shaped lives in the URL | A1, A3, D3 | a filter that cannot be bookmarked or sent |
| Refusals name the value | C2 | "something went wrong" |
| Counts read from the index per request, `unknown` when not | C3, B3 | a hard-coded denominator (the old one said 34,742; the index says 33,321) |
| Nomination is a POST with a state, not a toast | A4, C2 | a button that says "queued" forever |
| Transcript parsed on the server | A1, A2 | a player component deciding what the words are |
| No images on the shell's pages | D1, D2, D3 | thumbnails that shift layout and add 40 KB |

**The rail rule, stated once:** anything that can appear on its own — a run starting, a
nomination being claimed, a count changing — belongs in the rail, because content that
inserts itself above the text moves the text while it is being read. That is why the
transcript page's controls are all in the rail and the transcript itself never moves.

**The feedback rule:** a control's label after a click must describe what the archive will
actually do, not what the user hoped. "Nominate for transcription" is honest; "Transcribe
now" is not — the GPUs are a different machine and the request waits its turn at the head
of the batch. When the request is claimed, the page says so on the next load, because the
row in `ta_asr_queue` is the truth and a toast is not.

---

## 4. Story → surface

| Surface | Serves | Built |
|---|---|---|
| `/v2/queue/` | C1, C3, B3 | P1, live |
| `/v2/video/<id>/` | A1–A5, B1 (entry), D2 | P2 |
| `/v2/video/<id>/transcribe/` | A4 (POST) | P2 |
| `/v2/channel/<id>/` | B1, B2 (partial) | P2 |
| `/v2/search/` | B2 | P3 |
| classic `/` | everything, unchanged | live |

Anything not built is listed with the story it serves, so "not yet" is a state and not an
oversight.
