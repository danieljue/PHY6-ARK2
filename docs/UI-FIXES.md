# UI fixes: what was wrong, and what "fixed" means

Reported from use, not from a review. Each item below records the cause found in the code, so
the fix addresses that rather than the symptom.

## 1. A second link to the queue — done

Every screen carried `<p class="crumb"><a>Queue</a></p>` above its title while the nav already
links Queue on every screen. Two doors to one room, paid in vertical space above every heading.
Removed from channel, channels, continue, curate, find, library and words. Crumbs that carry
*hierarchy* stay: Library → playlists, Settings → settings sub-pages, and the video page's
channel crumb.

## 2. Find does not match "teamphy6" — cause found

Find already searches channel names: `TERM_FIELDS` in `ui/src/find.py` includes
`channel.channel_name^2`. The channel is stored as **`TEAM PHY6`**, with a space, so the index
holds the tokens `team` and `phy6` while the query arrives as the single token `teamphy6`. The
promise on the page ("searched in titles, descriptions, tags and channel names") is true and
still fails the obvious query.

The fix must not reindex 238k videos. Elasticsearch 9.5.5 supports runtime fields, and
`ta_channel` holds only ~11k docs, so a *fallback* — run only when the term search returns
nothing — can compare the space-stripped name against the space-stripped query and answer with
the channel itself. A fallback, not the primary path: it costs a script pass, and the normal
case must not pay for it.

## 3. No sortable columns — every table

Tables print a `<thead>` of plain labels. Where sorting exists at all (find: `sort=media_size`,
`sort=duration`) it is hidden behind query parameters no reader can discover.

Requirement, for every list table: a column heading that is a link; the current sort named in
the URL (`?sort=<column>&dir=asc|desc`) so it is shareable and survives a reload; and an
indicator — `▲`/`▼` — in the heading that is sorted, plus `aria-sort` on the `<th>` for screen
readers. No JavaScript: the shell's one script is behaviour, not sorting. Numeric columns sort
numerically, text case-insensitively. Where a column cannot be sorted server-side without a new
ES field, say so by simply not linking it — a link that does nothing is worse than a label.

## 4. Channel pages show no image

`ta_channel` carries `channel_thumb_url` and `channel_banner_url`; the template renders neither,
and there is no placeholder. Every channel should show its avatar, and when the URL is absent,
a placeholder with the channel's initial — never a broken-image glyph, never an empty box.

## 5. Thumbnails for videos

`ta_video` carries `vid_thumb_url`. The archive shows only text rows. Add a view choice —
table (default) and grid with thumbnails — selected by `?view=grid`, so it is a link a reader
can bookmark, not a client-side preference.

**Privacy cost, stated plainly:** a thumbnail URL points at YouTube (`i.ytimg.com`), so
rendering one tells Google the reader's IP and which video they are looking at. That is a real
cost for a self-hosted archive that exists partly to avoid exactly that. Hence: thumbnails are
opt-in per view, never the default, `referrerpolicy="no-referrer"` and `loading="lazy"` on every
one, and the toggle says what it costs. A local cache is the better answer and is not this task.

## 6. "Ask for a transcript" was oversized, and inconsistently named — done

`.switch` is a toggle field, but six submit buttons borrowed it, and the shared rule set
`font-size: 1rem` on it — a floor that only *text fields* need (iOS zooms the page when a field
is under 16px). So the button grew to the field size while the prose beside it sat at 0.9rem.
There is a `.btn` class now, an action and a toggle are different controls, and the video page
says "Ask for a transcript" like the channel page does instead of "Nominate for transcription".

## 7. Inconsistent fonts — done

The stylesheet carried eight near-duplicate sizes (0.72, 0.75, 0.78, 0.8, 0.82, 0.85, 0.9,
1rem). There is now one five-step scale on `:root` — `--fs-xs`, `--fs-sm`, `--fs-base`,
`--fs-lead`, `--fs-h1`, `--fs-h2` — and `h2`, which had no rule at all and therefore rendered
at the browser default, larger than the page title on some screens.

## 8. The words page "does not do anything", and is not clearly different from find

It is not dead: `WordsView` searches all 10.99M subtitle rows for a phrase and shows the second
it was said. But the page never says that, so a reader arriving from the nav sees a text box,
types, and cannot tell what it searched or why the results differ from Find's.

The difference is the whole point of the product — **Find looks at videos, Words looks inside
them** — and the page must say so in one sentence, with an example, and show what it searched
(the caption index and its row count) so an empty result reads as "nobody said this" rather
than "the page is broken".
