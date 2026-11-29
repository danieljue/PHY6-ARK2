"""`/v2/settings/dashboard/` and `/v2/settings/schedule/`: what the archive has, and
what it will tell you about itself. Work package SETTINGS-OPS.

The dashboard makes the same bargain the status console (`ui/views_status.py`) made:
every number is one named read, a read that fails is named beside the row instead of
shown as 0, and `unknown` is what a number that could not be read prints. The reads
are live at page load, and the page says so -- staleness here is bounded by the
reload, so each row's freshness line says exactly that. The one point-in-time fact,
the last successful download, carries its own age, because its staleness is a
property of the archive, not of the page.

The schedule page writes the same document the API's notification endpoints write
(`ta_config/_doc/notify`, through `ui.src.apprise`), the same way: one key per task,
a list of URLs. The test-send action calls the transport in `ui.src.apprise`, which
is the only place the network is touched -- so a test can stub `transport()` and no
test ever sends a real message. Its answer is always a sentence: sent, refused as
malformed, not sent, or the error the transport raised. A silent no-op is the one
failure this page must never have.

`http_method_names` is what `ui.src.policy` audits at URLconf import: the dashboard
answers GET/HEAD/OPTIONS, the schedule page adds POST, which the audit already
allow-lists as `ui:settings_schedule`.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timezone

from common.src import queuestats
from common.src.es_connect import ElasticWrap
from common.src.sidecar import MEDIA_ROOT
from django.contrib import messages
from django.http import HttpResponseBadRequest, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone as dj_timezone
from ui.src import apprise as apprise_config
from ui.src import seatbelt, status
from ui.views import ShellView

logger = logging.getLogger(__name__)

DASHBOARD_TEMPLATE = "ui/settings/ops/dashboard.html"
SCHEDULE_TEMPLATE = "ui/settings/ops/schedule.html"

#: The audit action for this route's writes, and the words the 503 carries.
ACTION = "ui.settings_schedule"

#: The download-queue read reuses `queuestats`, exactly as `ui/views_status.py` does.
QUEUE_INDEX = queuestats.QUEUE_INDEX
#: The archive volume whose disk usage this page measures.
ARCHIVE_ROOT = MEDIA_ROOT
#: The index whose on-disk store size this page reports.
SIZED_INDEX = "ta_video"


def count_response(index):
    """One read: how many documents one index holds."""
    return ElasticWrap(f"{index}/_count").get(timeout=5)


def stats_response(index):
    """One read: one index's store size, from the stats API."""
    return ElasticWrap(f"{index}/_stats").get(timeout=5)


def queue_response():
    """One read: the download queue's status aggregation, shaped by queuestats."""
    return ElasticWrap(f"{QUEUE_INDEX}/_search").get(
        data=queuestats.stats_body(), timeout=30
    )


def last_download_response():
    """One read: the newest downloaded video, by the download stamp it carries."""
    body = {
        "size": 1,
        "query": {"bool": {"filter": [{"exists": {"field": "date_downloaded"}}]}},
        "sort": [{"date_downloaded": {"order": "desc"}}],
        "_source": ["youtube_id", "title", "date_downloaded"],
    }
    return ElasticWrap(f"{SIZED_INDEX}/_search").get(data=body, timeout=5)


def disk_usage():
    """One read: the archive volume's capacity. Raises OSError when unreachable."""
    return shutil.disk_usage(ARCHIVE_ROOT)


def _read(label: str, fetch, *args):
    """Run one read and, if it fails, say which one broke. Returns (data, failure)."""
    try:
        data, code = fetch(*args)
    except Exception as error:  # a stalled cluster, a dead mount, a non-JSON body
        logger.warning(f"[ui] settings dashboard: {label} read failed: {error}")
        return None, f"The {label} read failed: {error}"
    if code != 200:
        logger.warning(f"[ui] settings dashboard: {label} read failed (status {code})")
        return None, f"The {label} read failed (status {code})"
    return data, None


def _human_size(nbytes: int) -> str:
    """A byte count as a person reads it: 1024-based, one decimal from a GB up."""
    units = (
        (1, "B"),
        (1024, "KB"),
        (1024**2, "MB"),
        (1024**3, "GB"),
        (1024**4, "TB"),
    )
    factor, name = units[0]
    for unit_factor, unit_name in units:
        if nbytes >= unit_factor:
            factor, name = unit_factor, unit_name
    value = nbytes / factor
    if factor >= 1024**3:
        return f"{value:.1f} {name}"
    return f"{value:.0f} {name}"


def _store_size(data) -> int | None:
    """The store size in a `_stats` answer, or None when the answer carries none."""
    stats = (data or {}).get("_all") or {}
    store = (stats.get("total") or stats.get("primaries") or {}).get("store") or {}
    size = store.get("size_in_bytes")
    if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
        return size
    return None


def _last_download(data, now) -> dict | None:
    """The newest downloaded video, as a row -- or None when the read has no hit."""
    hits = ((data or {}).get("hits") or {}).get("hits") or []
    if not hits:
        return None
    source = hits[0].get("_source") or {}
    stamp = source.get("date_downloaded")
    try:
        downloaded = datetime.fromtimestamp(int(stamp), tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return {"title": source.get("title") or "", "age": status.UNKNOWN}
    age = status.age_words((now - downloaded).total_seconds())
    return {"title": source.get("title") or "", "age": age}


def _row(label: str, text: str, source: str, failure: str | None) -> dict:
    """One dashboard row: what it is, its number or `unknown`, where it came from."""
    return {
        "label": label,
        "text": status.UNKNOWN if text is None else text,
        "source": source,
        "failure": failure,
    }


class DashboardView(ShellView):
    """The stats dashboard. Staff only, GET only, every read named if it fails."""

    http_method_names = ["get", "head", "options"]

    def get(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can read the archive's numbers"
            )

        failures: list[str] = []
        now = dj_timezone.now()

        # -- counts: one `_count` per index, zero only when the cluster said zero ----
        video_count, video_failure = self._count("ta_video")
        subtitle_count, subtitle_failure = self._count("ta_subtitle")
        failures += [f for f in (video_failure, subtitle_failure) if f]

        # -- the download queue, through the same shaping the API endpoint uses ------
        queue_data, queue_failure = _read("download queue depth", queue_response)
        if queue_failure:
            failures.append(queue_failure)
        queue = status.queue_depth(queue_data) if queue_data is not None else None

        # -- the ASR queue, one count, zero only when the cluster said zero ----------
        asr_count, asr_failure = self._count("ta_asr_queue")
        if asr_failure:
            failures.append(asr_failure)

        # -- index size, from the stats API ------------------------------------------
        size_data, size_failure = _read(
            "index size (ta_video/_stats)", stats_response, SIZED_INDEX
        )
        if size_failure:
            failures.append(size_failure)
        size_bytes = _store_size(size_data) if size_data is not None else None
        size_text = _human_size(size_bytes) if size_bytes is not None else None

        # -- disk, from the volume the media files sit on -----------------------------
        try:
            usage = disk_usage()
        except OSError as error:
            usage = None
            disk_failure = f"The archive volume read ({ARCHIVE_ROOT}) failed: {error}"
            failures.append(disk_failure)
        else:
            disk_failure = None

        # -- last successful download, a point-in-time fact with its own age ----------
        last_data, last_failure = _read(
            "last download (ta_video)", last_download_response
        )
        if last_failure:
            failures.append(last_failure)
        last = _last_download(last_data, now) if last_data is not None else None

        read_at = now.strftime("%Y-%m-%d %H:%M:%S")
        rows = [
            _row(
                "Videos in the archive",
                None if video_count is None else f"{video_count:,}",
                "Elasticsearch index ta_video, count of documents",
                video_failure,
            ),
            _row(
                "Subtitle documents",
                None if subtitle_count is None else f"{subtitle_count:,}",
                "Elasticsearch index ta_subtitle, count of documents",
                subtitle_failure,
            ),
            _row(
                f"Index size ({SIZED_INDEX})",
                size_text,
                f"Elasticsearch {SIZED_INDEX}/_stats, store size in bytes",
                size_failure,
            ),
            _row(
                "Archive disk used / free",
                (
                    f"{_human_size(usage.used)} used / {_human_size(usage.free)} free"
                    if usage
                    else None
                ),
                f"the operating system's report of the volume {ARCHIVE_ROOT}",
                disk_failure,
            ),
            _row(
                "ASR queue depth",
                None if asr_count is None else f"{asr_count:,}",
                "Elasticsearch index ta_asr_queue, count of documents",
                asr_failure,
            ),
            _row(
                "Download queue depth",
                (
                    f"{queue['total']:,} rows, {queue['pending']:,} pending"
                    if queue
                    else None
                ),
                "common.src.queuestats over ta_download, the same shaping the "
                "queue-status API uses",
                queue_failure,
            ),
            _row(
                "Last successful download",
                f"{last['age']} ({last['title']})" if last else None,
                "Elasticsearch ta_video, newest date_downloaded",
                last_failure,
            ),
        ]

        response = render(
            request,
            DASHBOARD_TEMPLATE,
            {
                "rows": rows,
                "failures": failures,
                "read_at": read_at,
                "archive_root": ARCHIVE_ROOT,
                "last_age": last["age"] if last else None,
            },
        )
        if failures:
            # What could be read is shown; what could not is named; the status code
            # says one of the reads refused. The page still renders.
            response.status_code = 503
        return response

    @staticmethod
    def _count(index: str):
        """(count or None, failure or None) for one index, `views_status`'s rule.

        A 404 carrying `index_not_found_exception` is an empty index -- the archive
        has never written a document of that kind -- so zero is the honest answer.
        Any other non-200 is a refusal named after this index.
        """
        from common.src.es_connect import INDEX_MISSING_ERROR

        try:
            data, code = count_response(index)
        except Exception as error:
            logger.warning(
                f"[ui] settings dashboard: {index} count read failed: {error}"
            )
            return None, f"The {index} count read failed: {error}"
        if code == 404 and INDEX_MISSING_ERROR in str(data):
            return 0, None
        if code != 200:
            logger.warning(
                f"[ui] settings dashboard: {index} count read failed (status {code})"
            )
            return None, f"The {index} count read failed (status {code})"
        return status.count_of(data), None


class ScheduleView(ShellView):
    """Notification scheduling: the URLs per event, quiet hours, and a test send.

    Staff only. GET renders; POST does one of two things, chosen by the `action`
    field the form carries: save, which rewrites the notify document's per-task keys
    and the quiet-hours key, or test, which sends one message and reports the
    transport's answer as a sentence -- never silence.
    """

    http_method_names = ["get", "head", "options", "post"]

    def get(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can read the scheduling settings"
            )
        return self._page(request)

    def post(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can change the scheduling settings"
            )

        wanted = (request.POST.get("action") or "save").strip()
        if wanted == "test":
            return self._test(request)
        if wanted != "save":
            messages.error(
                request, f"That form asked for an unknown action {wanted!r}."
            )
            return redirect("ui:settings_schedule")

        # The seatbelt is the first thing a save meets, so read-only mode blocks the
        # write before the values are even looked at.
        if seatbelt.read_only():
            return seatbelt.refuse(request, ACTION, {"form": "settings_schedule"})

        refusals, per_task, quiet = self._coerce(request.POST)
        if refusals:
            return HttpResponseBadRequest("; ".join(refusals))

        saved = []
        for name, urls in per_task.items():
            if not apprise_config.save_urls(name, urls):
                messages.error(
                    request,
                    f"The URL list for {name} could not be written; nothing "
                    "else is guaranteed.",
                )
                return self._page(request)
            saved.append(name)
        apprise_config.save_quiet_hours(quiet)
        messages.success(
            request,
            "Notification settings saved for: " + ", ".join(saved) + ".",
        )
        return redirect("ui:settings_schedule")

    @staticmethod
    def _coerce(post) -> tuple[list[str], dict[str, list[str]], str | None]:
        """A POST into per-task URL lists and a quiet-hours span, or refusals."""
        refusals: list[str] = []
        per_task: dict[str, list[str]] = {}
        for event in apprise_config.events():
            urls, refusal = apprise_config.parse_urls(
                post.get(f"urls:{event['name']}") or ""
            )
            if refusal:
                refusals.append(f"{event['title']}: {refusal}")
            else:
                per_task[event["name"]] = urls
        quiet, quiet_refusal = apprise_config.parse_quiet_hours(post.get("quiet_hours"))
        if quiet_refusal:
            refusals.append(quiet_refusal)
        return refusals, per_task, quiet

    @staticmethod
    def _test(request):
        """Send one test message and say, as a sentence, exactly what happened."""
        url = (request.POST.get("test_url") or "").strip()
        sent, sentence = apprise_config.test_send(url)
        if sent:
            messages.success(request, sentence)
        else:
            messages.error(request, sentence)
        return render(
            request,
            SCHEDULE_TEMPLATE,
            ScheduleView._context(test_url=url),
        )

    def _page(self, request):
        """The settings form, with what is currently configured."""
        return render(request, SCHEDULE_TEMPLATE, self._context())

    @staticmethod
    def _context(test_url: str | None = None) -> dict:
        stored = apprise_config.load_urls()
        events = []
        for event in apprise_config.events():
            events.append(
                {
                    "name": event["name"],
                    "title": event["title"],
                    "urls": "\n".join(stored.get(event["name"], [])),
                }
            )
        quiet = apprise_config.quiet_stored()
        if quiet is None:
            quiet_state = "unknown"
        elif apprise_config.quiet_active(quiet):
            quiet_state = "active"
        else:
            quiet_state = "inactive"
        return {
            "events": events,
            "quiet_hours": quiet if quiet is not None else "",
            "quiet_unknown": quiet is None,
            "quiet_state": quiet_state,
            "notify_path": apprise_config.NOTIFY_PATH,
            "quiet_key": apprise_config.QUIET_KEY,
            "test_url": test_url or "",
        }
