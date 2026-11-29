# Cutting /v2/ over to the root

## Readiness: not yet. The audit says so, with numbers.

An earlier read of this situation said route parity was near-complete. That was wrong, and the
error is worth recording: it counted screens that exist, not operations they perform. The
shell renders almost every screen the SPA has; it performs a fraction of what they do.

Measured against the running application and the tree:

| area | SPA | shell today |
| --- | --- | --- |
| app settings keys writable | 31 (the whole config document) | **11** |
| playlists (create, reorder, delete, add) | full | **read-only by decision**, pinned by tests |
| channels (subscribe, bulk subscribe, reindex, mark-watched) | full | **read-only**, pinned by tests |
| queue bulk actions | Ignore / Download / Clear errors / Add to queue / Forget | **none** (0 references) |
| "move page N to the top" | flagship bulk feature | **none** |
| comments on a video | full pane | **none** (the 18 `comment` hits in the template are `{% comment %}` blocks) |
| Google Cast | full sender, with subtitles and resume | **none** |
| log viewer | polling pane | **none** |

The 20 settings keys the shell cannot write, exactly:

    add_metadata  comment_max  comment_sort  cookie_import  dl_order  extract_flat
    extractor_lang  integrate_ryd  integrate_sponsorblock  live_channel_size  pause_one_in
    pot_provider_url  shorts_channel_size  sleep_requests  sleep_subtitles  subtitle
    subtitle_index  subtitle_source  throttledratelimit  videos_per_hour

Five of those — `videos_per_hour`, `pause_one_in`, `sleep_requests`, `sleep_subtitles`,
`throttledratelimit` — are the fork's own pacing controls, and three more (`subtitle`,
`subtitle_index`, `subtitle_source`) decide whether speech search has anything to search.
Retiring the SPA today would leave the headline features configurable only through the REST
API. That is not a cutover, it is a regression with a redirect.

## What has to port first

Ordered by what a user loses if the SPA vanishes tonight, not by difficulty.

1. **The 20 config keys**, in the existing form's section table
   (`backend/ui/src/appsettings.py`), one coercion each, same refusals as the serializer.
   Biggest single item; nothing else unlocks as much.
2. **Comments on the video page.** Read path exists in the API; the shell needs the pane.
3. **Queue bulk actions and "move page N to top".** The backend already parses the params;
   the shell needs the form and the per-row selection.
4. **Playlist and channel writes** — subscribe/unsubscribe, playlist create/reorder/delete and
   add-video. This contradicts a documented "read-only by decision", so it needs that decision
   reversed explicitly and the tests that pin it updated, not deleted.
5. **Channel about** — description, tags, banner, sizes. The view does not fetch those fields
   yet, so this starts at the index query, not the template.
6. **Google Cast** — the only genuinely large piece. Recommended: port it last, or accept its
   absence in the release notes, because it is one screen's worth of client-side work and
   everything above outranks it.

Deliberately dropped, with reasons in `docs/audit/`: view-style toggles, banner images,
sponsorblock coverage badges, inline embed player, live-search-as-you-type, polling chrome,
numbered pagination, the membership sponsor service, ZIP restore.

## The five steps, when readiness is real

**1. Move the include, and leave a redirect behind.**

```python
path("", include("ui.urls")),                      # was path("v2/", include("ui.urls"))
re_path(r"^v2/(?P<rest>.*)$", legacy_v2),          # old links keep working
```

`legacy_v2` redirects to `/{rest}` permanently. Bookmarks and the extension's own links to
`/v2/...` survive the move. The SPA's hash routes (`/#/video/…`) never reached the server and
cannot be redirected; they land on the new 404, which is why that page comes first.

**2. Repoint the four hardcoded strings.** Everything else uses `{% url %}` or `reverse()`:

- `backend/config/settings.py` — `LOGIN_URL`, `LOGOUT_REDIRECT_URL` → `/auth/`
- `backend/ui/src/words.py:314` — the cue link builder → `/video/{id}/?t={s}`
- `backend/ui/views_queue_actions.py:82` — download-now redirect → `/queue/{id}/download/`

**3. Delete the three links into the SPA:** `base.html:47` ("Old UI"), `channel/page.html:107`,
`find/page.html:231`. Four more mention the classic UI in prose and need rewording to past
tense rather than deletion.

**4. Rewrite `"/v2/` in 19 test files.** Mechanical, the bulk of the diff, and the half most
likely to hide a real failure — several assert on `Location:` headers and generated absolute
URLs, so they need reading, not search-and-replace.

**5. Flip `BUILD_SPA` and prove it.** `Dockerfile` takes `ARG BUILD_SPA=1`. Set the default to
`0`, deploy, roll the worker, and click through. Only after a deploy on that image is healthy
does `frontend/` get deleted in its own commit.

## What would make this go wrong

- **Deleting `static/<path>`** with the Vite routes beside it. It looks interchangeable and is
  not: it serves the collected Django static that the shell's stylesheet and the admin both
  need, and its absence reads as a missing file rather than a missing route.
- **Removing the catch-all before adding the 404.**
- **Rewriting the tests by search-and-replace without reading them.**
- **Deleting `frontend/` in the same commit as the flag flip** — that removes the fast path
  back.
- **Repeating my first mistake**: treating a screen that renders as a feature that works.
