"""The transcription queue screen, shaped and rendered (stories C1/C3).

The page answers one question at 23:00: is anything stuck? These tests pin the four ways a
screen can answer that dishonestly -- a status folded into "other", a claim whose age was
never computed, a timestamp that crashed the page, and an index that was down while the page
showed zero -- and the one claim the page must never make: a completion speed.

Both index reads are replaced at the view module's own functions, so nothing here needs a
cluster.
"""

import re
from datetime import datetime, timedelta, timezone

import pytest
from django.urls import reverse
from ui import views_asr
from ui.src import asrstatus

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 11, 28, 23, 0, tzinfo=timezone.utc)

VIDEO_ID = "dQw4w9WgXcQ"
STALE_ID = "bXk29fLmQ7p"


def iso(moment: datetime) -> str:
    return moment.isoformat()


def now() -> datetime:
    return datetime.now(timezone.utc)


def millis(raw):
    """What an Elasticsearch date `min` agg returns: epoch milliseconds, or null.

    A stamp the index cannot store in a date field (the malformed-row case) has no min-agg
    value at all; the row's own `_source` is then what the page has to survive, which is
    exactly the fallback `asrstatus._oldest` takes.
    """
    if raw is None:
        return None
    try:
        return int(datetime.fromisoformat(raw).timestamp() * 1000)
    except ValueError:
        return None


def queue_reply(
    by_status=None,
    rows=(),
    total=None,
    waiting=None,
    waiting_id=VIDEO_ID,
    claims=(),
):
    """A queue search response with the aggregations the view asks for."""
    by_status = by_status or {}
    if total is None:
        total = sum(by_status.values())

    waiting_hits = []
    if waiting is not None:
        waiting_hits = [
            {"_source": {"youtube_id": waiting_id, "requested_at": waiting}}
        ]
    claim_hits = [
        {"_id": claim.get("youtube_id"), "_source": claim} for claim in claims
    ]
    oldest_claim = claims[0].get("claimed_at") if claims else None

    return {
        "hits": {
            "total": {"value": total},
            "hits": [{"_id": row.get("youtube_id"), "_source": row} for row in rows],
        },
        "aggregations": {
            "by_status": {
                "buckets": [
                    {"key": key, "doc_count": count} for key, count in by_status.items()
                ]
            },
            "oldest_waiting": {
                "doc_count": len(waiting_hits),
                "oldest": {"value": millis(waiting)},
                "row": {"hits": {"hits": waiting_hits}},
            },
            "oldest_claimed": {
                "doc_count": len(claim_hits),
                "oldest": {"value": millis(oldest_claim)},
                "rows": {"hits": {"hits": claim_hits}},
            },
        },
    }


def work_reply(count):
    return {"hits": {"total": {"value": count}, "hits": []}}


class Stub:
    """Both reads, replaceable per test. The lambdas read these attributes when called."""

    def __init__(self, monkeypatch):
        self.queue = queue_reply(by_status={"requested": 2}, total=2)
        self.work = work_reply(4242)
        monkeypatch.setattr(views_asr, "queue_response", lambda: (self.queue, 200))
        monkeypatch.setattr(views_asr, "work_response", lambda: (self.work, 200))


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START; without it every response is a 500."""
    from django.conf import settings

    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(name="op", password="x")
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    return user


@pytest.fixture
def stub(monkeypatch):
    return Stub(monkeypatch)


def rendered(client, staff) -> str:
    client.force_login(staff)
    return client.get(reverse("ui:asr")).content.decode()


# --- what the page shows ----------------------------------------------------------


def test_a_count_is_rendered_for_every_status(client, staff, stub):
    stub.queue = queue_reply(
        by_status={"requested": 3, "claimed": 1, "error": 2}, total=6
    )

    body = rendered(client, staff)

    assert '<td class="col-len">3</td>' in body
    assert '<td class="col-len">1</td>' in body
    assert '<td class="col-len">2</td>' in body
    # Statuses with no rows are still listed, at zero: an absent bucket is not a missing row.
    for status in ("requested", "claimed", "done", "no-speech", "error"):
        assert f'<span class="badge">{status}</span>' in body
    assert "<dd>6</dd>" in body


def test_a_status_the_page_does_not_know_is_shown_not_folded(client, staff, stub):
    stub.queue = queue_reply(by_status={"requested": 1, "wedged": 4}, total=5)

    body = rendered(client, staff)

    assert '<span class="badge">wedged</span>' in body
    assert '<td class="col-len">4</td>' in body
    assert "recognise" in body


def test_queue_depth_and_work_left_are_two_named_numbers(client, staff, stub):
    stub.queue = queue_reply(by_status={"requested": 1}, total=7)
    stub.work = work_reply(4242)

    body = rendered(client, staff)

    assert "Queue depth — rows in" in body
    assert "Work left — videos in" in body
    assert "<dd>7</dd>" in body
    assert "<dd>4242</dd>" in body


def test_the_oldest_waiting_request_is_aged_in_hours(client, staff, stub):
    started = iso(now() - timedelta(hours=2, minutes=40))
    stub.queue = queue_reply(
        by_status={"requested": 1}, total=1, waiting=started, waiting_id=VIDEO_ID
    )

    body = rendered(client, staff)

    assert "Oldest waiting request" in body
    assert "2h 40m" in body
    assert VIDEO_ID in body


def test_a_claim_older_than_thirty_minutes_is_called_out_by_id(client, staff, stub):
    claimed = iso(now() - timedelta(minutes=95))
    stub.queue = queue_reply(
        by_status={"claimed": 1},
        total=1,
        claims=[
            {
                "youtube_id": STALE_ID,
                "title": "bench test",
                "claimed_at": claimed,
                "claimed_by": "gpu-2",
            }
        ],
    )

    body = rendered(client, staff)

    assert 'class="notice bad"' in body
    assert "Wedged worker" in body
    assert STALE_ID in body
    assert "30 minutes" in body


def test_a_fresh_claim_is_not_called_wedged(client, staff, stub):
    claimed = iso(now() - timedelta(minutes=4))
    stub.queue = queue_reply(
        by_status={"claimed": 1},
        total=1,
        claims=[{"youtube_id": VIDEO_ID, "claimed_at": claimed, "claimed_by": "gpu-1"}],
    )

    body = rendered(client, staff)

    assert "Oldest claim" in body
    assert "Wedged worker" not in body


def test_a_timestamp_that_cannot_be_read_says_unknown_and_does_not_crash(
    client, staff, stub
):
    stub.queue = queue_reply(
        by_status={"requested": 1},
        total=1,
        rows=[
            {
                "youtube_id": VIDEO_ID,
                "title": "bench test",
                "status": "requested",
                "requested_at": "sometime on tuesday",
            }
        ],
        waiting="sometime on tuesday",
    )

    client.force_login(staff)
    response = client.get(reverse("ui:asr"))
    body = response.content.decode()

    assert response.status_code == 200
    assert "unknown" in body
    assert "could not be read" in body


def test_a_claimed_row_with_no_stamp_is_counted_on_its_own(client, staff, stub):
    stub.queue = queue_reply(
        by_status={"claimed": 1},
        total=1,
        claims=[{"youtube_id": VIDEO_ID, "claimed_at": None}],
    )

    body = rendered(client, staff)

    assert "neither stale nor fine" in body
    assert "Wedged worker" not in body


def test_an_empty_queue_says_so_and_still_shows_work_left(client, staff, stub):
    stub.queue = queue_reply(by_status={}, total=0)
    stub.work = work_reply(4242)

    body = rendered(client, staff)

    assert "The queue is empty" in body
    assert "4242" in body


def test_the_newest_rows_are_listed_with_an_age(client, staff, stub):
    stub.queue = queue_reply(
        by_status={"requested": 1},
        total=1,
        rows=[
            {
                "youtube_id": VIDEO_ID,
                "title": "bench test",
                "status": "requested",
                "requested_at": iso(now() - timedelta(minutes=12)),
            }
        ],
    )

    body = rendered(client, staff)

    assert "bench test" in body
    assert VIDEO_ID in body
    assert "12m" in body


# --- the two refusals -------------------------------------------------------------


def test_an_unreachable_queue_index_is_a_503_that_names_it(
    client, staff, monkeypatch, stub
):
    monkeypatch.setattr(views_asr, "queue_response", lambda: ({"error": "boom"}, 503))
    client.force_login(staff)

    response = client.get(reverse("ui:asr"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "ta_asr_queue" in body
    assert "status 503" in body
    assert "0 waiting" not in body


def test_a_broken_work_left_read_is_a_503_that_names_the_video_index(
    client, staff, monkeypatch, stub
):
    monkeypatch.setattr(views_asr, "work_response", lambda: ({"error": "boom"}, 502))
    client.force_login(staff)

    response = client.get(reverse("ui:asr"))
    body = response.content.decode()

    assert response.status_code == 503
    assert "ta_video" in body
    assert "status 502" in body


def test_a_rising_exception_is_a_refusal_not_a_crash(client, staff, monkeypatch, stub):
    def refuse():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(views_asr, "queue_response", refuse)
    client.force_login(staff)

    response = client.get(reverse("ui:asr"))

    assert response.status_code == 503
    assert "connection refused" in response.content.decode()


# --- the rules the shell holds ----------------------------------------------------


def test_anonymous_visitors_are_sent_to_the_login(client):
    response = client.get(reverse("ui:asr"))

    assert response.status_code == 302
    assert response.url.startswith("/v2/auth/?next=")
    assert "asr" in response.url


def test_the_page_takes_no_post(client, staff, stub):
    client.force_login(staff)

    assert client.post(reverse("ui:asr")).status_code == 405


def test_the_page_has_no_script_and_no_speed_number(client, staff, stub):
    """A completion speed cannot be read from a queue index; the page must not imply one."""
    body = rendered(client, staff)
    low = body.lower()

    assert "<script" not in body
    # Was `assert "rate" not in low`, which was a proxy for "no speed number" and stopped
    # being one the moment the nav gained a link to Curate -- the word contains "rate".
    # A proxy that fails on a dictionary word teaches nothing; name the units instead.
    for unit in ("bitrate", "kb/s", "mb/s", "items/s", "items/sec"):
        assert unit not in low, f"the page implies a speed with {unit!r}"
    assert re.search(r"\beta\b", low) is None
    assert "throughput" not in low
    # Django reads `{# ... #}` as a comment on one line only; the same syntax wrapped across
    # two lines renders as text, and a page that shows its own source comments is a page
    # nobody reviewed. Pinned here rather than remembered.
    assert "{%" not in body
    assert "{#" not in body
    assert "#}" not in body


# --- the shaping itself, without a request ---------------------------------------


class TestTheShaping:
    def test_an_iso_stamp_with_a_z_is_utc(self):
        assert asrstatus.parse_stamp("2026-11-27T22:14:03Z") == datetime(
            2026, 11, 27, 22, 14, 3, tzinfo=timezone.utc
        )

    def test_a_naive_stamp_is_read_as_utc(self):
        """The index stores UTC and drops the offset; reading it as local time would
        shift every age by the server's offset."""
        assert asrstatus.parse_stamp("2026-11-27T22:14:03") == datetime(
            2026, 11, 27, 22, 14, 3, tzinfo=timezone.utc
        )

    def test_a_min_agg_in_epoch_milliseconds_is_read(self):
        assert asrstatus.parse_stamp(int(NOW.timestamp() * 1000)) == NOW

    @pytest.mark.parametrize("raw", [None, "", "soon", "2026-13-45T99:99:99", "  "])
    def test_anything_that_is_not_a_stamp_is_none(self, raw):
        assert asrstatus.parse_stamp(raw) is None

    def test_the_age_is_computed_from_the_stamp(self):
        shaped = asrstatus.shape_queue(
            queue_reply(
                by_status={"requested": 1},
                total=1,
                waiting=iso(NOW - timedelta(hours=5, minutes=30)),
                waiting_id=VIDEO_ID,
            ),
            now=NOW,
        )

        assert shaped["oldest_requested"]["age_hours"] == 5.5
        assert shaped["oldest_requested"]["age"] == "5h 30m"
        assert shaped["oldest_requested"]["video_id"] == VIDEO_ID

    def test_a_claim_over_the_threshold_is_stale(self):
        shaped = asrstatus.shape_queue(
            queue_reply(
                by_status={"claimed": 2},
                total=2,
                claims=[
                    {
                        "youtube_id": STALE_ID,
                        "claimed_at": iso(NOW - timedelta(hours=2)),
                        "claimed_by": "gpu-2",
                    },
                    {
                        "youtube_id": VIDEO_ID,
                        "claimed_at": iso(NOW - timedelta(minutes=5)),
                    },
                ],
            ),
            now=NOW,
        )

        assert [claim["video_id"] for claim in shaped["stale_claims"]] == [STALE_ID]
        assert shaped["stale_claims"][0]["age_hours"] == 2.0

    def test_an_absent_bucket_is_zero_only_because_the_index_answered(self):
        shaped = asrstatus.shape_queue(
            queue_reply(by_status={"requested": 4}, total=4), now=NOW
        )

        assert shaped["counts"]["requested"] == 4
        assert shaped["counts"]["error"] == 0
        assert shaped["counts"]["claimed"] == 0

    def test_an_unreadable_row_stamp_is_counted_and_not_enriched(self):
        rows, unparsed = asrstatus.shape_rows(
            [
                {
                    "_id": VIDEO_ID,
                    "_source": {
                        "youtube_id": VIDEO_ID,
                        "status": "requested",
                        "requested_at": "nonsense",
                    },
                }
            ],
            NOW,
        )

        assert unparsed == 1
        assert rows[0]["when"] == "unknown"
        assert rows[0]["ago"] == "unknown"
        assert rows[0]["age_seconds"] is None

    def test_a_work_total_that_is_missing_is_unknown_not_zero(self):
        assert asrstatus.shape_work({"hits": {}})["count"] is None
        assert asrstatus.shape_work({})["count"] is None
        assert asrstatus.shape_work(work_reply(0))["count"] == 0

    def test_the_queue_total_that_is_missing_is_unknown_and_not_empty(self):
        shaped = asrstatus.shape_queue({"hits": {}, "aggregations": {}}, now=NOW)

        assert shaped["total"] is None
        assert shaped["empty"] is False
