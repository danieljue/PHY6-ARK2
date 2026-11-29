"""The comments pane on the watch page, and the thread that fills it.

The page tests stub at the same seam `test_video.py` stubs -- the modules the view
calls, not the socket -- and the thread unit tests call the real `ui.src.comments`
functions with canned documents, so the threading, the configured order and the
configured width are all exercised without Elasticsearch.

What the page must never do is invent anything the archive does not have: no compose
box, no pager, and no comment of its own. An unreadable index is a sentence (R5);
an absent thread is the ordinary fact that nobody fetched one.
"""

import pytest
from django.urls import reverse
from ui.src import catalog, comments
from ui.src.timecode import linkify

pytestmark = pytest.mark.django_db

DOC = {
    "youtube_id": "dQw4w9WgXcQ",
    "title": "Degreeing a cam without a wheel",
    "description": "A short clip about cam timing. Watch 12:34 for the timing marks.",
    "published": "2026-11-18T00:00:00",
    "date_downloaded": 1715376165,
    "media_url": "UC123/dQw4w9WgXcQ.mp4",
    "vid_type": "videos",
    "tags": ["engine"],
    "subtitles": [
        {"lang": "en", "source": "asr", "media_url": "UC123/dQw4w9WgXcQ.en.vtt"}
    ],
    "duration": 1369,
    "duration_str": "22m 49s",
    "watched": False,
    "channel_id": "UC123",
    "channel_name": "Sloppy Mechanics",
    "channel_subs": 240000,
    "views": 249414,
    "likes": 6315,
}

#: One parent with a reply, one parent without: the smallest thread that shows the
#: nesting, the uploader mark, a like count and a timestamp that seeks.
THREAD = [
    {
        "comment_author": "Sloppy Mechanics",
        "comment_author_id": "UC123",
        "comment_author_is_uploader": True,
        "comment_author_thumbnail": "https://yt3.ggpht.com/ytc/photo.jpg",
        "comment_id": "c1",
        "comment_is_favorited": False,
        "comment_likecount": 12,
        "comment_parent": "root",
        "comment_text": "great point at 1:23 -- see http://example.com/tool",
        "comment_time_text": "2024-05-10",
        "comment_timestamp": 1_714_406_400,
    },
    {
        "comment_author": "<script>alert(1)</script>",
        "comment_author_id": "anon",
        "comment_author_is_uploader": False,
        "comment_author_thumbnail": "https://yt3.ggpht.com/ytc/other.jpg",
        "comment_id": "c2",
        "comment_is_favorited": False,
        "comment_likecount": 0,
        "comment_parent": "c1",
        "comment_text": "mine reads <b>0:45</b> instead",
        "comment_time_text": "2024-05-10 18:02",
        "comment_timestamp": 1_714_471_320,
    },
    {
        "comment_author": "LatheFan",
        "comment_author_id": "UC999",
        "comment_author_is_uploader": False,
        "comment_author_thumbnail": "https://yt3.ggpht.com/ytc/fan.jpg",
        "comment_id": "c3",
        "comment_is_favorited": False,
        "comment_likecount": 4,
        "comment_parent": "root",
        "comment_text": "which cam did you use?",
        "comment_time_text": "2024-05-11",
        "comment_timestamp": 1_714_492_800,
    },
]


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="***")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


#: What the pane's view context carries when the thread is real, and its empty twin.
FULL_THREAD = {
    "rows": comments._thread(list(THREAD), "top", (10, 10)),
    "error": None,
}
EMPTY_THREAD = {"rows": [], "error": None}


@pytest.fixture
def watch(monkeypatch):
    """The video the page reads, with words on disk; the caller adds its own thread."""
    monkeypatch.setattr(catalog, "video", lambda video_id: dict(DOC))
    monkeypatch.setattr(
        catalog,
        "load_transcript",
        lambda doc, media_root="/youtube": {"text": "", "path": None, "error": None},
    )
    monkeypatch.setattr(
        catalog, "media_present", lambda doc, media_root="/youtube": True
    )
    monkeypatch.setattr(catalog, "asr_state", lambda video_id: {"state": "none"})


# --- the thread module ----------------------------------------------------------------


def test_the_flat_index_list_becomes_parents_with_nested_replies():
    rows = comments._thread(list(THREAD), "top", (10, 10))

    assert [row["comment_id"] for row in rows] == ["c1", "c3"]
    assert rows[0]["comment_replies"][0]["comment_id"] == "c2"


def test_a_reply_whose_parent_is_not_indexed_is_dropped():
    orphan = dict(THREAD[1], comment_parent="gone")
    rows = comments._thread(list(THREAD[:1]) + [orphan], "top", (10, 10))

    assert rows and rows[0]["comment_replies"] == []


def test_the_configured_sort_orders_the_parents():
    rows = comments._thread(list(THREAD), "new", (10, 10))

    assert [row["comment_id"] for row in rows] == ["c3", "c1"]


def test_the_configured_width_cuts_the_parents_and_the_replies():
    rows = comments._thread(list(THREAD), "top", (1, 0))

    assert len(rows) == 1 and rows[0]["comment_replies"] == []


def test_an_empty_limit_list_means_no_comments_are_shown():
    assert comments._caps({"comment_max": None}) == (0, 0)
    assert comments._caps({"comment_max": ""}) == (0, 0)


def test_the_limit_list_gives_parents_and_replies_their_numbers():
    assert comments._caps({"comment_max": "100,20,10,5"}) == (20, 5)
    assert comments._caps({"comment_max": "20"}) == (20, 20)


def test_a_youtube_served_avatar_is_not_offered_for_hotlinking():
    rows = comments._thread(list(THREAD), "top", (10, 10))

    assert rows[0]["avatar"] is None


def test_an_avatar_somewhere_else_is_offered():
    comment = dict(THREAD[2], comment_author_thumbnail="https://example.com/pic.jpg")

    assert comments._avatar(comment["comment_author_thumbnail"]) == (
        "https://example.com/pic.jpg"
    )


# --- the pane -------------------------------------------------------------------------


def test_the_thread_renders_parents_and_their_nested_replies(
    client, staff, watch, monkeypatch
):
    monkeypatch.setattr(comments, "thread", lambda video_id: dict(FULL_THREAD))
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert "Comments" in body
    assert "which cam did you use?" in body
    assert "1 reply" in body
    assert "mine reads" in body  # the reply is inside the parent's details
    # Three comments: two parents and the one reply nested in the first.
    assert body.count('<article class="comment') == 3


def test_the_uploader_is_marked_and_others_are_not(client, staff, watch, monkeypatch):
    monkeypatch.setattr(comments, "thread", lambda video_id: dict(FULL_THREAD))
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    # The uploader answered once, so the mark lands once; the fan carries none.
    assert body.count("from-uploader") == 1
    assert ">Uploader</span>" in body


def test_a_comment_shows_when_it_was_posted_and_does_not_seek_the_player(
    client, staff, watch, monkeypatch
):
    """`comment_timestamp` is the comment's post time in epoch seconds, not a position in
    the video -- the archive's real value is 1,642,809,600 with `comment_time_text`
    "2022-01-22". Linking it as ?t=1642809600 would ask the player to seek 52 years in.
    A timecode *inside* the text is what jumps the player, and that is a separate test.
    """
    monkeypatch.setattr(comments, "thread", lambda video_id: dict(FULL_THREAD))
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert "?t=1714406400" not in body
    assert "?t=1714471320" not in body
    assert '<span class="time" title="posted 2024-05-10">2024-05-10</span>' in body


def test_comment_text_is_escaped_and_its_timecode_linked(
    client, staff, watch, monkeypatch
):
    monkeypatch.setattr(comments, "thread", lambda video_id: dict(FULL_THREAD))
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert "&lt;script&gt;" in body
    assert "<script>alert(1)" not in body
    assert '&lt;b&gt;<a href="?t=45">0:45</a>&lt;/b&gt;' in body
    assert (
        '<a href="http://example.com/tool" rel="noopener noreferrer" target="_blank">'
        in body
    )


def test_the_description_runs_through_the_same_linkifier(
    client, staff, watch, monkeypatch
):
    monkeypatch.setattr(comments, "thread", lambda video_id: dict(EMPTY_THREAD))
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert '<a href="?t=754">12:34</a> for the timing marks' in body


def test_a_video_without_a_thread_says_so_in_one_sentence(
    client, staff, watch, monkeypatch
):
    monkeypatch.setattr(comments, "thread", lambda video_id: dict(EMPTY_THREAD))
    client.force_login(staff)

    body = client.get(
        reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"})
    ).content.decode()

    assert "No comments are archived for this video." in body
    assert '<ol class="thread"' not in body


def test_an_index_that_does_not_answer_is_a_sentence_not_a_500(
    client, staff, watch, monkeypatch
):
    def refused(video_id):
        raise catalog.Unavailable("the comment index did not answer")

    monkeypatch.setattr(comments, "thread", refused)
    client.force_login(staff)

    response = client.get(reverse("ui:video", kwargs={"video_id": "dQw4w9WgXcQ"}))

    assert response.status_code == 200
    assert "the comment index did not answer" in response.content.decode()


def test_the_linkifier_sees_the_raw_text_not_the_escaped_text():
    """The filter chain order: linkify first, linebreaksbr second.

    Reversed, `linebreaksbr` would have already turned the `&` of a URL into `&amp;`
    and the linkifier would either re-escape it or miss the URL entirely.
    """
    assert linkify("a\nhttp://x/?a=1&b=2") == (
        'a\n<a href="http://x/?a=1&amp;b=2" rel="noopener noreferrer" '
        'target="_blank">http://x/?a=1&amp;b=2</a>'
    )
