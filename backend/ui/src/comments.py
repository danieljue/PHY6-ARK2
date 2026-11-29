"""Reading a video's comment thread out of `ta_comment`, shaped for the watch page.

The shell does not fetch comments and cannot add them: the archive has only what the
downloader's comment pass indexed, one document per video whose flat
`comment_comments` list carries every comment with its `comment_parent` reference.
Threading it back into parents and replies is the same job the API's
`CommentItemSerializer` performs for `GET /api/video/<id>/comment/`, and this module
does it against the same document rather than calling that endpoint -- the ui app
reads the index the way `catalog` reads it, never its own HTTP routes.

Order and width are the downloader's settings, not the page's: `comment_sort` decides
which end of the thread YouTube served (and the document preserves that order), and
`comment_max` is the yt-dlp limit list whose second and fourth numbers are the two
that shape a page. Both are read live from the config document, the same way
`download.src.auto` reads its switch, so the pane follows what the settings page
wrote without a restart.

A thread the index does not have is a normal fact, not a failure (the video may never
have been fetched with comments on); a thread the index cannot answer is a failure and
is raised as a refusal, so the page can say so instead of showing a convincing empty
box (R5).
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import requests
from appsettings.src.config import AppConfig
from common.src.es_connect import ElasticWrap
from ui.src.catalog import Unavailable

logger = logging.getLogger(__name__)

COMMENT_INDEX = "ta_comment"

#: Hosts YouTube serves avatars from. Rendering them means every reader's browser
#: asks Google for an image and sends the shell's page address as the referrer, so
#: the pane omits the <img> for these hosts instead of hotlinking (the same
#: judgement the poster images do not need, because those are served from the
#: archive's own /media/).
_GOOGLE_HOSTS = (
    "ytimg.com",
    "googleusercontent.com",
    "ggpht.com",
    "youtube.com",
)


def _avatar(thumbnail) -> str | None:
    """A thumbnail URL only when hotlinking it does not leak the page to YouTube."""
    if not thumbnail:
        return None
    host = (urlparse(thumbnail).hostname or "").lower()
    if any(host == h or host.endswith("." + h) for h in _GOOGLE_HOSTS):
        return None
    return thumbnail


def _download_config() -> dict:
    """The downloads section of the config document, defaulting when unreadable.

    An unreadable config is not a reason to break the page: the same fail-to-default
    rule `download.src.auto` keeps for its switch applies here, with the log line
    saying what was missed.
    """
    try:
        config = AppConfig().config or {}
    except (ValueError, KeyError, TypeError, requests.RequestException) as error:
        logger.warning(f"[ui] comments config unreadable, using defaults: {error}")
        return {}
    return config.get("downloads") or {}


def _caps(config: dict) -> tuple[int, int]:
    """(parents, replies per thread) from the configured comment limit list.

    `comment_max` is the four numbers `max-comments,max-parents,max-replies,
    max-replies-per-thread` that `video.src.comments` hands to yt-dlp; the second
    shapes a page of parents and the fourth the replies under each. An empty value
    means the downloader fetches no comments at all, so the pane shows none.
    """
    raw = (config.get("comment_max") or "").strip()
    if not raw:
        return 0, 0
    numbers: list[int] = []
    for token in raw.split(","):
        token = token.strip()
        try:
            numbers.append(int(token))
        except ValueError:
            logger.warning(f"[ui] ignoring unusable comment_max token {token!r}")
            break
    if not numbers:
        return 0, 0
    parents = numbers[1] if len(numbers) > 1 else numbers[0]
    replies = numbers[3] if len(numbers) > 3 else parents
    return max(0, parents), max(0, replies)


def _thread(flat: list[dict], sort, caps: tuple[int, int]) -> list[dict]:
    """The flat indexed list as parent comments with nested replies.

    Mirrors the shape the API's `CommentItemSerializer` serves: `comment_parent` is
    the literal string `root` for a parent or another comment's id for a reply, and
    every comment gains a `comment_replies` list. A reply whose parent is not in the
    document (cut off by the downloader's own limits) is dropped rather than shown
    floating, because an orphaned reply without its parent misquotes a thread.
    """
    parents_cap, replies_cap = caps
    if not flat or parents_cap <= 0:
        return []

    lookup: dict[str, dict] = {}
    for comment in flat:
        comment = dict(comment)
        comment["comment_replies"] = []
        comment["avatar"] = _avatar(comment.get("comment_author_thumbnail"))
        lookup[comment.get("comment_id")] = comment

    tree: list[dict] = []
    for comment in lookup.values():
        parent = comment.get("comment_parent")
        if parent == "root":
            tree.append(comment)
        elif parent in lookup:
            lookup[parent]["comment_replies"].append(comment)

    if sort == "new":
        # `comment_sort=new` asks YouTube for the newest first; the document already
        # arrived in that order, and this re-applies it so a re-fetch cannot quietly
        # change the page's ordering without the setting changing.
        tree.sort(
            key=lambda comment: comment.get("comment_timestamp") or 0, reverse=True
        )

    tree = tree[:parents_cap]
    for comment in tree:
        comment["comment_replies"] = comment["comment_replies"][:replies_cap]
    return tree


def thread(video_id: str) -> dict:
    """A video's thread as `{rows, error}`; error is None when the answer is real.

    `rows` empty with no error is a fact (nothing archived or comments off); a
    refusal raised here is the index failing to answer, which the view renders as a
    sentence instead of an empty box.
    """
    try:
        data, status = ElasticWrap(f"{COMMENT_INDEX}/_doc/{video_id}").get()
    except requests.RequestException as error:
        logger.warning(f"[ui] comment read failed for {video_id}: {error}")
        raise Unavailable("the comment index did not answer") from error

    if status == 404:
        return {"rows": [], "error": None}
    if status != 200:
        raise Unavailable(f"the comment index did not answer (status {status})")

    flat = ((data or {}).get("_source") or {}).get("comment_comments") or []
    if not flat:
        return {"rows": [], "error": None}

    # The config is asked only when there is something to order or cut: a page with
    # no comments should not spend a second read learning a width it cannot use.
    config = _download_config()
    return {
        "rows": _thread(flat, config.get("comment_sort"), _caps(config)),
        "error": None,
    }
