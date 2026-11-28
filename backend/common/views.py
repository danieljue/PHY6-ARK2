"""all API views"""

import re

from appsettings.src.config import ReleaseVersion
from appsettings.src.reindex import ReindexProgress
from common.logs import tail_log
from common.serializers import (
    AsyncTaskResponseSerializer,
    ErrorResponseSerializer,
    NotificationQueryFilterSerializer,
    NotificationSerializer,
    PingSerializer,
    RefreshAddDataSerializer,
    RefreshAddQuerySerializer,
    RefreshQuerySerializer,
    RefreshResponseSerializer,
    WatchedDataSerializer,
)
from common.src import asrqueue, coverage, deepsearch, querybuild, queuestats
from common.src.es_connect import ElasticWrap
from common.src.phy6_budget import budget_state
from common.src.searching import CAPTION_CHOICES, SearchForm
from common.src.ta_redis import RedisArchivist
from common.src.watched import WatchState
from common.views_base import AdminOnly, AdminWriteOnly, ApiBaseView
from django.http import HttpResponse
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView
from task.tasks import check_reindex


class PingView(ApiBaseView):
    """resolves to /api/ping/
    GET: test your connection
    """

    @staticmethod
    @extend_schema(
        responses={200: OpenApiResponse(PingSerializer())},
    )
    def get(request):
        """get pong"""
        data = {
            "response": "pong",
            "user": request.user.id,
            "version": ReleaseVersion().get_local_version(),
            "ta_update": ReleaseVersion().get_update(),
        }
        serializer = PingSerializer(data)
        return Response(serializer.data)


class RefreshView(ApiBaseView):
    """resolves to /api/refresh/
    GET: get refresh progress
    POST: start a manual refresh task
    """

    permission_classes = [AdminOnly]

    @extend_schema(
        responses={
            200: OpenApiResponse(RefreshResponseSerializer()),
            400: OpenApiResponse(ErrorResponseSerializer(), description="Bad request"),
        },
        parameters=[RefreshQuerySerializer()],
    )
    def get(self, request):
        """get refresh status"""
        query_serializer = RefreshQuerySerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        validated_query = query_serializer.validated_data
        request_type = validated_query.get("type")
        request_id = validated_query.get("id")

        if request_id and not request_type:
            error = ErrorResponseSerializer({"error": "specified id also needs type"})
            return Response(error.data, status=400)

        try:
            progress = ReindexProgress(
                request_type=request_type, request_id=request_id
            ).get_progress()
        except ValueError:
            error = ErrorResponseSerializer({"error": "bad request"})
            return Response(error.data, status=400)

        response_serializer = RefreshResponseSerializer(progress)

        return Response(response_serializer.data)

    @extend_schema(
        request=RefreshAddDataSerializer(),
        responses={
            200: OpenApiResponse(AsyncTaskResponseSerializer()),
        },
        parameters=[RefreshAddQuerySerializer()],
    )
    def post(self, request):
        """add to reindex queue"""
        query_serializer = RefreshAddQuerySerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        validated_query = query_serializer.validated_data

        data_serializer = RefreshAddDataSerializer(data=request.data)
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data

        extract_videos = validated_query.get("extract_videos")
        task = check_reindex.delay(data=validated_data, extract_videos=extract_videos)
        message = {
            "message": "reindex task started",
            "task_id": task.id,
        }
        serializer = AsyncTaskResponseSerializer(message)

        return Response(serializer.data)


#: An id that may be placed in an Elasticsearch path segment or a pipeline name.
#: Elasticsearch resolves ``..`` segments, so the alphabet is what stands between an
#: id and the path next to it. ``@`` is allowed for channel handles.
WATCH_ID_SAFE = re.compile(r"[A-Za-z0-9_@-]{1,64}")


class WatchedView(ApiBaseView):
    """resolves to /api/watched/
    POST: change watched state of video, channel or playlist
    """

    @extend_schema(
        request=WatchedDataSerializer(),
        responses={
            200: OpenApiResponse(WatchedDataSerializer()),
            400: OpenApiResponse(ErrorResponseSerializer(), description="Bad request"),
        },
    )
    def post(self, request):
        """change watched state"""
        data_serializer = WatchedDataSerializer(data=request.data)
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data
        youtube_id = validated_data.get("id")
        is_watched = validated_data.get("is_watched")

        if not youtube_id or is_watched is None:
            error = ErrorResponseSerializer({"error": "missing id or is_watched"})
            return Response(error.data, status=400)

        # The id is concatenated into Elasticsearch paths and a pipeline name, and
        # Elasticsearch resolves dot segments, so only the alphabet an id can contain
        # is accepted. The type check (video/channel/playlist) still happens below.
        if not WATCH_ID_SAFE.fullmatch(youtube_id):
            return Response({"message": f"invalid id: {youtube_id}"}, status=400)

        try:
            WatchState(youtube_id, is_watched, request.user.id).change()
        except ValueError as error:
            return Response({"error": str(error)}, status=502)

        return Response(data_serializer.data)


class SearchView(ApiBaseView):
    """resolves to /api/search/
    GET: run a search with the string in the ?query parameter
    """

    @staticmethod
    def get(request):
        """handle get request
        search through all indexes"""
        search_query = request.GET.get("query", None)
        if search_query is None:
            return Response({"message": "no search query specified"}, status=400)
        if not search_query.strip():
            # An empty box is a refusal, not a search for everything: the parser has no
            # words to map and the query builder would emit a body ES rejects.
            return Response({"message": "search query is empty"}, status=400)

        captions = (request.GET.get("captions") or "").strip().lower() or None
        if captions and captions not in CAPTION_CHOICES:
            return Response(
                {"message": f"captions must be one of {list(CAPTION_CHOICES)}"},
                status=400,
            )

        search_results = SearchForm().multi_search(search_query, captions=captions)
        return Response(search_results)


class NotificationView(ApiBaseView):
    """resolves to /api/notification/
    GET: returns a list of notifications
    filter query to filter messages by group
    """

    valid_filters = ["download", "settings", "channel"]

    @extend_schema(
        responses={
            200: OpenApiResponse(NotificationSerializer(many=True)),
        },
        parameters=[NotificationQueryFilterSerializer],
    )
    def get(self, request):
        """get all notifications"""
        query_serializer = NotificationQueryFilterSerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        validated_query = query_serializer.validated_data
        filter_by = validated_query.get("filter")

        query = "message"
        if filter_by in self.valid_filters:
            query = f"{query}:{filter_by}"

        notifications = RedisArchivist().list_items(query)
        response_serializer = NotificationSerializer(notifications, many=True)

        return Response(response_serializer.data)


class HealthCheck(APIView):
    """health check view, no auth needed"""

    def get(self, request):
        """health check, no auth needed"""
        return Response("OK", status=200)


class DiskBudgetView(ApiBaseView):
    """PHY6: GET /api/disk/ - free space on the media filesystem and the floors.

    Space is the binding constraint on this archive (ES flips every index read-only at
    its flood stage), and nothing on the API exposed it -- so an operator or an agent
    had to shell into the host to answer "can I download today?". The numbers come
    from budget_state(), the same function download_pending consults before it starts,
    so the answer here is the answer the guard will use.
    """
    # Every other queue endpoint is AdminOnly; inheriting IsAuthenticated here let a
    # reader account write into the work queue this fork exists to serve.
    permission_classes = [AdminOnly]


    @extend_schema(
        responses={200: OpenApiResponse(description="disk budget state")},
    )
    def get(self, request):
        """free/total bytes, floors, and whether downloads are allowed"""
        # pylint: disable=unused-argument
        return Response(budget_state())


class LogTailView(ApiBaseView):
    """PHY6: GET /api/logs/?lines=N returns the tail of the durable log file.

    Admin-only: the log is a debugging surface, not a reading room. It carries cluster
    errors, full request paths and tracebacks, and a reader account has no business
    seeing any of that. The viewer page authenticates with the same session, so this
    costs the operator nothing.

    There is deliberately no path parameter: the only file reachable here is the one
    set by TA_LOG_FILE.
    """

    permission_classes = [AdminOnly]

    def get(self, request):
        """return the last N lines as text/plain"""
        try:
            num_lines = int(request.GET.get("lines", 300))
        except (TypeError, ValueError):
            num_lines = 300
        num_lines = max(50, min(num_lines, 2000))

        response = HttpResponse(
            tail_log(num_lines), content_type="text/plain; charset=utf-8"
        )
        response["Cache-Control"] = "no-store"
        return response


# --- PHY6 deep search: what was said, and what was said about it ---------------

#: An identifier that may be placed in an Elasticsearch path segment unchanged. YouTube
#: ids are 11 characters of this alphabet; the bound is generous so nothing legitimate
#: is refused, and the alphabet is what keeps a slash or a dot segment out of the path.
ES_ID_SAFE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _bounded(request, name, default, low, high):
    """Read an int query param inside [low, high], falling back on anything odd."""
    try:
        value = int(request.GET.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(low, min(value, high))


def _truthy(request, name):
    return (request.GET.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _seconds(request, name):
    """A time offset in seconds, or None. Raises ValueError on anything unparsable.

    ``from=abc`` used to travel into the transcript assembler as a string and come back
    as a 500; a parameter that cannot be read is the caller's error, not the server's.
    """
    raw = (request.GET.get(name) or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds, got {raw!r}") from None


class SaidView(ApiBaseView):
    """GET /api/said/?q=how do I set valve lash

    Searches the caption index and returns the moments, best first, each with
    ``start_seconds`` and a ``link`` that opens the player there. The relaxation ladder
    is explicit: the response says whether the hits came from a phrase match, all the
    words, or only some of them, so a loose answer never looks like a strict one.
    """

    @extend_schema(
        responses={200: OpenApiResponse(description="caption hits with timestamps")},
    )
    def get(self, request):
        """search captions, return timestamps and deep links"""
        text = (request.GET.get("q") or "").strip()
        if not text:
            return Response({"message": "no q specified"}, status=400)

        lang = request.GET.get("lang") or None
        video_id = request.GET.get("video") or None
        channel_id = request.GET.get("channel") or None
        limit = _bounded(request, "limit", 20, 1, 100)

        relax = (request.GET.get("relax") or "").strip() or None
        if relax and relax not in deepsearch.RELAXATIONS:
            return Response(
                {"message": f"relax must be one of {list(deepsearch.RELAXATIONS)}"},
                status=400,
            )
        ladder = [relax] if relax else list(deepsearch.RELAXATIONS)

        used = None
        data = {}
        hits = []
        for rung in ladder:
            query = deepsearch.said_query(
                text,
                rung,
                lang=lang,
                video_id=video_id,
                channel_id=channel_id,
                size=max(limit * 4, 40),
            )
            data, status = ElasticWrap("ta_subtitle/_search").get(
                data=query, timeout=30
            )
            if status != 200:
                return Response(
                    {"error": "caption search failed", "status": status}, status=502
                )
            hits = ((data.get("hits") or {}).get("hits")) or []
            used = rung
            if hits:
                break

        shaped = deepsearch.collapse_fragments(
            [
                deepsearch.shape_said_hit(
                    h.get("_source") or {}, h.get("_score"), query=text
                )
                for h in hits
            ]
        )[:limit]

        total = (data.get("hits") or {}).get("total") or {}
        total_value = total.get("value") if isinstance(total, dict) else total

        return Response(
            {
                "query": text,
                "relaxation": used,
                "count": len(shaped),
                "total_fragments": total_value or 0,
                "hits": shaped,
            }
        )


class CommentsSearchView(ApiBaseView):
    """GET /api/comments/search/?q=carburetor&min_likes=10

    Elasticsearch finds the candidate videos; the exact per-comment match is finished
    in Python because ``comment_comments`` is an object, not nested -- an ES filter on
    author and text can otherwise match two different comments in the same thread.
    """

    @extend_schema(
        responses={200: OpenApiResponse(description="comment hits with video titles")},
    )
    def get(self, request):
        """search comments by text/author, ranked by likes"""
        text = (request.GET.get("q") or "").strip()
        author = (request.GET.get("author") or "").strip() or None
        if not text and not author:
            return Response({"message": "need q or author"}, status=400)

        video_id = request.GET.get("video") or None
        uploader_only = _truthy(request, "uploader")
        min_likes = _bounded(request, "min_likes", 0, 0, 10**7)
        limit = _bounded(request, "limit", 20, 1, 100)
        scan = _bounded(request, "videos", 40, 1, 200)

        body = deepsearch.comments_query(
            text,
            author=author,
            video_id=video_id,
            uploader_only=uploader_only,
            size=scan,
        )
        data, status = ElasticWrap("ta_comment/_search").get(data=body, timeout=30)
        if status != 200:
            return Response(
                {"error": "comment search failed", "status": status}, status=502
            )

        docs = ((data.get("hits") or {}).get("hits")) or []
        found = []
        for doc in docs:
            source = doc.get("_source") or {}
            for comment in deepsearch.select_comments(
                source.get("comment_comments"),
                text=text or None,
                author=author,
                uploader_only=uploader_only,
                min_likes=min_likes,
                limit=limit,
            ):
                comment["youtube_id"] = source.get("youtube_id")
                comment["link"] = deepsearch.player_link(source.get("youtube_id"))
                found.append(comment)

        found.sort(key=lambda c: c["likes"], reverse=True)
        found = found[:limit]

        titles = {}
        ids = sorted({f["youtube_id"] for f in found if f.get("youtube_id")})
        if ids:
            mget, m_status = ElasticWrap("ta_video/_mget").get(
                data={"ids": ids}, timeout=15
            )
            if m_status == 200:
                for hit in mget.get("docs") or []:
                    if hit.get("found"):
                        titles[hit.get("_id")] = (hit.get("_source") or {}).get("title")
        for comment in found:
            comment["title"] = titles.get(comment.get("youtube_id"))

        return Response(
            {
                "query": text or None,
                "author": author,
                "scanned_videos": len(docs),
                "count": len(found),
                "hits": found,
            }
        )


class TranscriptView(ApiBaseView):
    """GET /api/transcript/?video=<id>[&from=<sec>][&to=<sec>][&max_chars=N]

    The caption track for one video, in order, with a stamp on every fragment. This is
    the input for summarising or extracting from a video without watching it -- and it
    is bounded by max_chars because a three-hour stream will happily return 40k words.
    """

    @extend_schema(responses={200: OpenApiResponse(description="ordered transcript")})
    def get(self, request):
        """full captions for one video, bounded and windowed"""
        video_id = (request.GET.get("video") or "").strip()
        if not video_id:
            return Response({"message": "no video specified"}, status=400)
        if not ES_ID_SAFE.fullmatch(video_id):
            return Response({"message": "video is not an identifier"}, status=400)

        max_chars = _bounded(request, "max_chars", 40000, 1000, 200000)

        try:
            start = _seconds(request, "from")
            end = _seconds(request, "to")
        except ValueError as error:
            return Response({"message": str(error)}, status=400)

        # NOT ?format= -- DRF reserves that name for renderer selection and answers 404
        # before the view ever runs.
        export = (request.GET.get("export") or "").strip().lower()
        if export and export not in ("vtt", "srt", "txt"):
            return Response({"message": "export must be vtt, srt or txt"}, status=400)

        body = deepsearch.transcript_query(video_id, size=1000)
        data, status = ElasticWrap("ta_subtitle/_search").get(data=body, timeout=30)
        if status != 200:
            return Response(
                {"error": "transcript search failed", "status": status}, status=502
            )

        hits = ((data.get("hits") or {}).get("hits")) or []
        fragments = [h.get("_source") or {} for h in hits]

        if export:
            # A download, not a page: the browser saves it and never navigates.
            if not fragments:
                return Response({"message": "no transcript for this video"}, status=404)
            payload = deepsearch.export_cues(fragments, fmt=export)
            response = HttpResponse(payload, content_type="text/plain; charset=utf-8")
            response["Content-Disposition"] = (
                f'attachment; filename="{video_id}.{export}"'
            )
            return response

        assembled = deepsearch.assemble_transcript(
            fragments, start=start, end=end, max_chars=max_chars
        )
        first = fragments[0] if fragments else {}

        return Response(
            {
                "video_id": video_id,
                "title": first.get("title"),
                "channel": first.get("subtitle_channel"),
                "lang": first.get("subtitle_lang"),
                "caption_source": first.get("subtitle_source"),
                "fragments": len(fragments),
                **assembled,
            }
        )


class QueryView(ApiBaseView):
    """POST /api/query/ -- compose a query over the video index.

    Filters, aggregations and sorting over the fields that actually exist (see
    common/src/querybuild.py for the whitelists). The response echoes the Elasticsearch
    body that ran, so a caller can see what their spec became instead of guessing.

    What it will not do: scripts, index wildcards, unlimited pages, or a bare unfiltered
    scan -- an unfiltered request is only allowed when it is an aggregation.
    """

    @extend_schema(
        responses={
            200: OpenApiResponse(
                description="hits plus aggregations plus the query run"
            ),
            400: OpenApiResponse(description="the spec was refused, and why"),
        },
    )
    def post(self, request):
        """compose a query over ta_video"""
        spec = request.data if isinstance(request.data, dict) else {}
        try:
            body = querybuild.build_query(spec)
        except querybuild.QueryError as exc:
            return Response({"error": "bad-query", "detail": str(exc)}, status=400)

        data, status = ElasticWrap("ta_video/_search").post(body, timeout=60)
        if status != 200:
            return Response(
                {"error": "query failed", "status": status, "query_executed": body},
                status=502,
            )

        base_url = request.build_absolute_uri("/")
        return Response(
            querybuild.shape_response(data, base_url, body, raw=bool(spec.get("raw")))
        )


class CoverageView(ApiBaseView):
    """GET /api/coverage/?channel=<channel_id>

    How much of the archive a phrase search can actually reach: videos with a caption
    track, videos without one, and which kind of track the captioned ones have. A
    channel that looks complete in the UI may be a third silent, and nothing else says
    so.

    ``percent`` is caption coverage, not quality -- an auto-caption and a hand-checked
    transcript both count, and ``by_source`` is how you tell them apart.
    """

    @extend_schema(
        responses={200: OpenApiResponse(description="caption coverage counts")},
    )
    def get(self, request):
        """caption coverage for the archive or one channel"""
        channel_id = (request.GET.get("channel") or "").strip() or None
        channel_name = (request.GET.get("name") or "").strip() or None
        try:
            return Response(
                coverage.fetch_coverage(
                    channel_id=channel_id, channel_name=channel_name
                )
            )
        except RuntimeError as error:
            return Response({"error": str(error)}, status=502)


class TranscribeView(ApiBaseView):
    """GET|POST /api/transcribe/

    The browser cannot run whisper and the GPUs are not reachable from here, so this
    writes a request into ``ta_asr_queue`` and the transcription tool drains it.

    POST {"video_id": "..."} asks for one video. It refuses a video that already has a
    caption track: the archive is not going to spend GPU hours replacing captions it
    already has, and a 200 here would promise work that will never happen.
    """
    # Every other queue endpoint is AdminOnly; inheriting IsAuthenticated here let a
    # reader account write into the work queue this fork exists to serve.
    permission_classes = [AdminWriteOnly]


    @extend_schema(
        responses={
            200: OpenApiResponse(description="the request was recorded"),
            400: OpenApiResponse(description="no video_id"),
            404: OpenApiResponse(description="no such video"),
            409: OpenApiResponse(description="video already has a caption track"),
        },
    )
    def post(self, request):
        """ask the GPU queue to transcribe one video"""
        video_id = (request.data.get("video_id") or "").strip()
        if not video_id:
            return Response({"message": "no video_id specified"}, status=400)
        if not ES_ID_SAFE.fullmatch(video_id):
            return Response({"message": "video_id is not an identifier"}, status=400)

        data, status = ElasticWrap(f"ta_video/_doc/{video_id}").get()
        if status != 200:
            return Response({"message": "no such video"}, status=404)

        video = (data or {}).get("_source") or {}
        if video.get("subtitles"):
            return Response(
                {
                    "message": "video already has a caption track",
                    "subtitles": [
                        {"lang": track.get("lang"), "source": track.get("source")}
                        for track in video.get("subtitles") or []
                    ],
                },
                status=409,
            )

        try:
            result = asrqueue.request_transcription(video, requested_by="ui")
        except (ValueError, RuntimeError) as error:
            return Response({"error": str(error)}, status=502)

        return Response(result)

    @extend_schema(
        responses={
            200: OpenApiResponse(description="waiting requests, or one video's state")
        }
    )
    def get(self, request):
        """what is waiting to be transcribed, or where one video stands

        ``?video_id=`` asks about a single video: whether the caption track exists now,
        whether a request is waiting or claimed, or that nobody ever asked. Without it,
        this lists the queue, which is what the transcription workers drain.
        """
        video_id = (request.query_params.get("video_id") or "").strip()
        if video_id:
            if not ES_ID_SAFE.fullmatch(video_id):
                return Response(
                    {"message": "video_id is not an identifier"}, status=400
                )
            return Response(asrqueue.video_state(video_id))

        limit = _bounded(request, "limit", 50, 1, 200)
        try:
            return Response(asrqueue.pending(limit=limit))
        except RuntimeError as error:
            return Response({"error": str(error)}, status=502)


class QueueStatsView(ApiBaseView):
    """GET /api/queue/stats/

    The download queue at archive scale: how much is waiting, how much was promoted on
    purpose, which channels dominate the backlog, and which rules did the promoting.
    Paging 240,000 rows tells you none of that.
    """
    # Every other queue endpoint is AdminOnly; inheriting IsAuthenticated here let a
    # reader account write into the work queue this fork exists to serve.
    permission_classes = [AdminOnly]


    @extend_schema(
        responses={200: OpenApiResponse(description="queue aggregates and rules")}
    )
    def get(self, request):
        """aggregate the download queue"""
        try:
            return Response(queuestats.fetch_stats())
        except RuntimeError as error:
            return Response({"error": str(error)}, status=502)


class QueuePacingView(ApiBaseView):
    """GET /api/queue/pacing/

    The hourly allowance and the YouTube gate, for the Download page. Separate from the
    stats endpoint on purpose: pacing lives in redis and the stats live in elasticsearch,
    and one being unhappy should not blank the other.
    """
    # Every other queue endpoint is AdminOnly; inheriting IsAuthenticated here let a
    # reader account write into the work queue this fork exists to serve.
    permission_classes = [AdminOnly]


    @extend_schema(
        responses={200: OpenApiResponse(description="ceiling and gate state")}
    )
    def get(self, request):
        """current pacing state"""
        return Response(queuestats.pacing())
