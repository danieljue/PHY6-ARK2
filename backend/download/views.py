"""all download API views"""

import logging
import re

from common.serializers import (
    AsyncTaskResponseSerializer,
    ErrorResponseSerializer,
)
from common.src.es_connect import ElasticWrap
from common.src.index_generic import Pagination
from common.views_base import AdminOnly, ApiBaseView
from download.serializers import (
    AddToDownloadListSerializer,
    AddToDownloadQuerySerializer,
    AutoDownloadSerializer,
    BulkUpdateDowloadDataSerializer,
    BulkUpdateDowloadQuerySerializer,
    DownloadAggsSerializer,
    DownloadItemSerializer,
    DownloadListQuerySerializer,
    DownloadListQueueDeleteQuerySerializer,
    DownloadListSerializer,
    DownloadQueueItemUpdateSerializer,
    QueuePriorityQuerySerializer,
    QueueRuleSerializer,
)
from download.src.auto import auto_download_enabled, set_auto_download
from download.src.priority import (
    BUMP_FLOOR,
    PriorityBump,
    QueueRules,
    describe_queue,
)
from download.src.queue_interact import PendingInteract
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.response import Response
from task.tasks import download_pending, extrac_dl
from user.src.user_config import DEFAULT_PAGE_SIZE, UserConfig

logger = logging.getLogger(__name__)

# --- queue search -----------------------------------------------------------
# Searching a channel name must find that channel's queued videos, so the search
# box is never a title-only prefix match. Four forms, in the order people reach
# for them:
#
#   andy ward          -> title OR channel name, every word, any order
#   channel:andy ward  -> channel name only
#   title:lathe        -> title only
#   id:dQw4w9WgXcQ     -> exact video id
#
# Cross-field AND is the expectation ("lathe tony" should find This Old Tony's
# lathe videos), so the default clause is a multi_match with operator=and
# instead of one phrase per field.
_FIELD_PREFIX = re.compile(r"^(channel|title|id):\s*(.+)$", re.IGNORECASE)
SEARCH_FIELDS = ["title^3", "channel_name^2"]


def _field_clause(fields, value):
    """match every word of ``value`` inside ``fields``, any word order"""
    return {
        "bool": {
            "should": [
                {
                    "multi_match": {
                        "query": value,
                        "fields": fields,
                        "operator": "and",
                        # cross_fields, not best_fields: measured on the live
                        # queue, "driveway powernation" (a title word plus a
                        # channel word) returns 9 docs with cross_fields and 0
                        # with best_fields, because best_fields demands every
                        # term inside one field. Searching a channel name plus a
                        # title word is the whole point of this change.
                        "type": "cross_fields",
                    }
                },
                # phrase hits rank above scattered ones, and a mid-word prefix
                # ("Math Sorc") still finds the channel
                {
                    "multi_match": {
                        "query": value,
                        "fields": fields,
                        "type": "phrase_prefix",
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


def queue_search_clause(raw):
    """turn one queue search string into one ES clause, or None if empty"""
    text = (raw or "").strip()
    if not text:
        return None

    match = _FIELD_PREFIX.match(text)
    if match:
        field, value = match.group(1).lower(), match.group(2).strip()
        if not value:
            return None
        if field == "channel":
            return _field_clause(["channel_name"], value)
        if field == "title":
            return _field_clause(["title"], value)
        return {"term": {"youtube_id": value}}

    return {
        "bool": {
            "should": [
                _field_clause(SEARCH_FIELDS, text),
                {"term": {"youtube_id": text}},
            ],
            "minimum_should_match": 1,
        }
    }


# --- queue order ------------------------------------------------------------
# ``queue`` reproduces the pre-existing order byte for byte (auto-start items
# first, then oldest added), so nothing that already worked changes. The date
# sorts are the ones the operator asked for: "what did this channel post
# newest?". ``missing: _last`` matters -- an item with an unknown publish date
# otherwise sorts as zero and buries real hits at the bottom of the list.
# A page-scoped bump resolves ids with the sort the operator is looking at, so
# every sort ends with ``youtube_id``: two rows that tie on every other key would
# otherwise come back in whatever order the shards felt like, and the bump would
# promote a slightly different page than the one on screen.
# unmapped_type, not just missing: a field that is absent from the mapping makes
# elasticsearch REJECT the sort (400 "No mapping found for [x] in order to sort on"),
# while a field that is present but null honours `missing`. dl_priority is created
# lazily by priority.ensure_mapping() and dur_seconds only when a row with a duration
# is indexed, so both can be absent on a fresh queue -- which used to mean a 500 on
# GET /api/download/?sort=priority rather than a sort order.
QUEUE_SORTS = {
    "queue": [
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    # what the download loop will actually do: explicit bumps first (largest
    # value wins), then anything a keyword rule promoted, then the strategy's
    # own order among the untouched rows.
    "priority": [
        {"dl_priority": {"order": "desc", "missing": "_last", "unmapped_type": "long"}},
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    # length ordering: a 12 hour lecture and a 40 second clip sort next to each
    # other otherwise, which makes "what can I fit in the next hour" impossible
    # to answer from the list. Rows with no reported length go last in both
    # directions instead of pretending to be 0 seconds long.
    "length-longest": [
        {"auto_start": {"order": "desc"}},
        {"dur_seconds": {"order": "desc", "missing": "_last", "unmapped_type": "long"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "length-shortest": [
        {"auto_start": {"order": "desc"}},
        {"dur_seconds": {"order": "asc", "missing": "_last", "unmapped_type": "long"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "added-newest": [
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "desc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "added-oldest": [
        {"auto_start": {"order": "desc"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "published-newest": [
        {"published": {"order": "desc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "published-oldest": [
        {"published": {"order": "asc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "title": [
        {"title.keyword": {"order": "asc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
    "channel": [
        {"channel_name.keyword": {"order": "asc", "missing": "_last"}},
        {"timestamp": {"order": "asc"}},
        {"youtube_id": {"order": "asc"}},
    ],
}


class DownloadApiListView(ApiBaseView):
    """resolves to /api/download/
    GET: returns latest videos in the download queue
    POST: add a list of videos to download queue
    DELETE: remove items based on query filter
    """

    search_base = "ta_download/_search/"
    valid_filter = ["pending", "ignore"]
    permission_classes = [AdminOnly]

    @extend_schema(
        responses={
            200: OpenApiResponse(DownloadListSerializer()),
        },
        parameters=[DownloadListQuerySerializer()],
    )
    def get(self, request):
        """get download queue list"""
        serializer = DownloadListQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        # Order is a closed whitelist from the serializer; the default is the
        # order this endpoint has always used.
        self.data.update({"sort": QUEUE_SORTS[validated_data.get("sort") or "queue"]})

        must_list = []
        query_filter = validated_data.get("filter")
        if query_filter:
            must_list.append({"term": {"status": {"value": query_filter}}})

        filter_channel = validated_data.get("channel")
        if filter_channel:
            must_list.append({"term": {"channel_id": {"value": filter_channel}}})

        vid_type_filter = validated_data.get("vid_type")
        if vid_type_filter:
            must_list.append({"term": {"vid_type": {"value": vid_type_filter}}})

        # title OR channel name (see queue_search_clause at the top)
        search_clause = queue_search_clause(validated_data.get("q"))
        if search_clause:
            must_list.append(search_clause)

        if validated_data.get("error") is not None:
            operator = "must" if validated_data["error"] else "must_not"
            must_list.append({"bool": {operator: [{"exists": {"field": "message"}}]}})

        self.data["query"] = {"bool": {"must": must_list}}

        self.get_document_list(request)
        serializer = DownloadListSerializer(self.response)

        return Response(serializer.data)

    @staticmethod
    @extend_schema(
        request=AddToDownloadListSerializer(),
        parameters=[AddToDownloadQuerySerializer()],
        responses={
            200: OpenApiResponse(
                AsyncTaskResponseSerializer(),
                description="New async task started",
            ),
            400: OpenApiResponse(ErrorResponseSerializer(), description="Bad request"),
        },
    )
    def post(request):
        """add list of videos to download queue"""
        data_serializer = AddToDownloadListSerializer(data=request.data)
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data

        query_serializer = AddToDownloadQuerySerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        validated_query = query_serializer.validated_data

        auto_start = validated_query.get("autostart")
        flat = validated_query.get("flat", False)
        force = validated_query.get("force", False)
        logger.info(f"auto_start: {auto_start}, flat: {flat}, force: {force}")
        to_add = validated_data["data"]

        pending = [i["youtube_id"] for i in to_add if i["status"] == "pending"]
        url_str = " ".join(pending)
        logger.info(f"url_str: {url_str}")
        task = extrac_dl.delay(url_str, auto_start=auto_start, flat=flat, force=force)

        message = {
            "message": "add to queue task started",
            "task_id": task.id,
        }
        response_serializer = AsyncTaskResponseSerializer(message)

        return Response(response_serializer.data)

    @staticmethod
    @extend_schema(
        request=BulkUpdateDowloadDataSerializer(),
        parameters=[BulkUpdateDowloadQuerySerializer()],
        responses={204: OpenApiResponse(description="Status updated")},
    )
    def patch(request):
        """bulk update status"""
        data_serializer = BulkUpdateDowloadDataSerializer(data=request.data)
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data

        new_status = validated_data["status"]

        query_serializer = BulkUpdateDowloadQuerySerializer(data=request.query_params)
        query_serializer.is_valid(raise_exception=True)
        validated_query = query_serializer.validated_data
        status_filter = validated_query.get("filter")

        PendingInteract(status=status_filter).update_bulk(
            channel_id=validated_query.get("channel"),
            vid_type=validated_query.get("vid_type"),
            new_status=validated_data["status"],
            error=validated_query.get("error"),
        )

        if new_status == "priority":
            download_pending.delay(auto_only=True)

        return Response(status=204)

    @extend_schema(
        parameters=[DownloadListQueueDeleteQuerySerializer()],
        responses={
            204: OpenApiResponse(description="Download items deleted"),
            400: OpenApiResponse(ErrorResponseSerializer(), description="Bad request"),
        },
    )
    def delete(self, request):
        """bulk delete download queue items by filter"""
        serializer = DownloadListQueueDeleteQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        validated_query = serializer.validated_data

        query_filter = validated_query["filter"]
        channel = validated_query.get("channel")
        vid_type = validated_query.get("vid_type")
        message = f"delete queue by status: {query_filter}"
        if channel:
            message += f" - filter by channel: {channel}"
        if vid_type:
            message += f" - filter by vid_type: {vid_type}"

        logger.info(message)
        PendingInteract(status=query_filter).delete_bulk(
            channel_id=channel, vid_type=vid_type
        )

        return Response(status=204)


class DownloadApiView(ApiBaseView):
    """resolves to /api/download/<video_id>/
    GET: returns metadata dict of an item in the download queue
    POST: update status of item to pending or ignore
    DELETE: forget from download queue
    """

    search_base = "ta_download/_doc/"
    valid_status = ["pending", "ignore", "ignore-force", "priority"]
    permission_classes = [AdminOnly]

    @extend_schema(
        responses={
            200: OpenApiResponse(DownloadItemSerializer()),
            404: OpenApiResponse(
                ErrorResponseSerializer(),
                description="Download item not found",
            ),
        },
    )
    def get(self, request, video_id):
        # pylint: disable=unused-argument
        """get download queue item"""
        self.get_document(video_id)
        if not self.response:
            error = ErrorResponseSerializer({"error": "Download item not found"})
            return Response(error.data, status=404)

        response_serializer = DownloadItemSerializer(self.response)

        return Response(response_serializer.data, status=self.status_code)

    @extend_schema(
        request=DownloadQueueItemUpdateSerializer(),
        responses={
            200: OpenApiResponse(
                DownloadQueueItemUpdateSerializer(),
                description="Download item update",
            ),
            400: OpenApiResponse(ErrorResponseSerializer(), description="Bad request"),
            404: OpenApiResponse(
                ErrorResponseSerializer(),
                description="Download item not found",
            ),
        },
    )
    def post(self, request, video_id):
        """post to video to change status"""
        data_serializer = DownloadQueueItemUpdateSerializer(data=request.data)
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data
        item_status = validated_data["status"]

        if item_status == "ignore-force":
            extrac_dl.delay(video_id, status="ignore")
            return Response(data_serializer.data)

        _, status_code = PendingInteract(video_id).get_item()
        if status_code == 404:
            error = ErrorResponseSerializer({"error": "Download item not found"})
            return Response(error.data, status=404)

        logger.info(f"{video_id}: change status to {item_status}")
        PendingInteract(video_id, item_status).update_status()
        if item_status == "priority":
            download_pending.delay(auto_only=True)

        return Response(data_serializer.data)

    @staticmethod
    @extend_schema(
        responses={
            204: OpenApiResponse(description="delete download item"),
            404: OpenApiResponse(
                ErrorResponseSerializer(),
                description="Download item not found",
            ),
        },
    )
    def delete(request, video_id):
        # pylint: disable=unused-argument
        """delete single video from queue"""
        logger.info(f"{video_id}: delete from queue")
        PendingInteract(video_id).delete_item()

        return Response(status=204)


class DownloadAggsApiView(ApiBaseView):
    """resolves to /api/download/aggs/
    GET: get download aggregations
    """

    permission_classes = [AdminOnly]
    search_base = "ta_download/_search"
    valid_filter_view = ["ignore", "pending"]

    @extend_schema(
        parameters=[DownloadListQueueDeleteQuerySerializer()],
        responses={
            200: OpenApiResponse(DownloadAggsSerializer()),
            400: OpenApiResponse(ErrorResponseSerializer(), description="bad request"),
        },
    )
    def get(self, request):
        """get aggs"""
        serializer = DownloadListQueueDeleteQuerySerializer(data=request.query_params)
        serializer.is_valid(raise_exception=True)
        validated_query = serializer.validated_data

        filter_view = validated_query.get("filter")
        if filter_view:
            if filter_view not in self.valid_filter_view:
                message = f"invalid filter: {filter_view}"
                return Response({"message": message}, status=400)

            self.data.update(
                {
                    "query": {"term": {"status": {"value": filter_view}}},
                }
            )

        self.data.update(
            {
                "aggs": {
                    "channel_downloads": {
                        "multi_terms": {
                            "size": 30,
                            "terms": [
                                {"field": "channel_name.keyword"},
                                {"field": "channel_id"},
                            ],
                            "order": {"_count": "desc"},
                        }
                    }
                }
            }
        )
        self.get_aggs()
        serializer = DownloadAggsSerializer(self.response["channel_downloads"])

        return Response(serializer.data)


# --- PHY6 explicit queue priority ------------------------------------------
# The queue had exactly one lever, ``status``. Order came entirely from the
# download strategy, and the only way to say "run these next" was to delete
# everything else. A bump adds an order without deleting anything:
#
#   top    -> stamp dl_priority with now (larger than any rule value, so an
#             explicit bump always outranks keyword rules) and mark the row as
#             an auto download, the same thing "download now" always did
#   set    -> an explicit value, for "rule 300 beats rule 100"
#   clear  -> dl_priority = 0, back to plain strategy order
#
# Every action accepts either an id list or the same filter fields as the list
# endpoint (channel / vid_type / q / filter), which is what makes "filter by
# keyword, then promote the filtered set" work.


def priority_query(validated_data: dict) -> dict:
    """es query for a bump/clear, mirroring the list endpoint's filters"""
    must_list = []
    status_filter = validated_data.get("filter") or "pending"
    if status_filter != "all":
        must_list.append({"term": {"status": {"value": status_filter}}})
    if validated_data.get("channel"):
        must_list.append({"term": {"channel_id": {"value": validated_data["channel"]}}})
    if validated_data.get("vid_type"):
        must_list.append({"term": {"vid_type": {"value": validated_data["vid_type"]}}})
    search_clause = queue_search_clause(validated_data.get("q"))
    if search_clause:
        must_list.append(search_clause)
    # must mirror the list view or a page-scoped bump promotes different rows
    # than the ones on screen
    if validated_data.get("error") is not None:
        operator = "must" if validated_data["error"] else "must_not"
        must_list.append({"bool": {operator: [{"exists": {"field": "message"}}]}})
    if not must_list:
        return {"match_all": {}}
    return {"bool": {"must": must_list}}


def priority_page_ids(request, validated_data: dict) -> tuple:
    """resolve exactly the rows one page of the queue is showing

    The list endpoint slices with the viewer's own ``page_size`` setting and the
    order picked in the sort dropdown. A page-scoped bump has to slice the same
    way or it promotes rows the operator never saw, so this reuses
    ``priority_query`` and ``QUEUE_SORTS``, varies only from/size, and asks ES
    for the ids alone instead of re-implementing the list's paging.

    Returns ``(ids, page, page_size, total_hits)`` and raises ``ValueError``
    with a message meant for the operator.
    """
    page = int(validated_data.get("page") or 1)
    if page < 1:
        raise ValueError("page must be 1 or greater")

    if validated_data.get("page_size"):
        page_size = int(validated_data["page_size"])
    else:
        # the viewer's own setting, i.e. whatever the list is actually paging
        # at; DEFAULT_PAGE_SIZE is UserConfigType's own default if it comes back unset
        page_size = int(
            UserConfig(request.user.id).get_value("page_size") or DEFAULT_PAGE_SIZE
        )
    if page_size < 1:
        raise ValueError("page_size must be 1 or greater")

    page_from = (page - 1) * page_size
    if page_from >= Pagination.MAX_RESULTS:
        raise ValueError(f"page exceeds the {Pagination.MAX_RESULTS}-result window")
    page_size = min(page_size, Pagination.MAX_RESULTS - page_from)

    search = {
        "query": priority_query(validated_data),
        "sort": QUEUE_SORTS[validated_data.get("sort") or "queue"],
        "from": page_from,
        "size": page_size,
        "_source": ["youtube_id"],
    }
    response, status = ElasticWrap("ta_download/_search/").get(
        data=search, print_error=False
    )
    if status != 200 or not isinstance(response, dict):
        raise ValueError(f"queue page lookup failed with status {status}")

    hits = (response.get("hits") or {}).get("hits") or []
    total_hits = ((response.get("hits") or {}).get("total") or {}).get("value", 0)
    ids = [hit.get("_source", {}).get("youtube_id") for hit in hits]

    return [i for i in ids if i], page, page_size, total_hits


class DownloadPriorityApiView(ApiBaseView):
    """resolves to /api/download/priority/
    POST: bump, set or clear the explicit priority of a queue slice
    """

    permission_classes = [AdminOnly]

    @extend_schema(
        request=QueuePriorityQuerySerializer(),
        responses={200: OpenApiResponse(description="updated count and tier totals")},
    )
    def post(self, request):
        """apply a priority action to ids or to a filtered slice"""
        serializer = QueuePriorityQuerySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data
        action = validated_data["action"]
        value = validated_data.get("value")
        bump = PriorityBump()

        if action == "set":
            if value is None:
                return Response({"message": "action set requires a value"}, status=400)
            if not 0 <= int(value) < BUMP_FLOOR:
                return Response(
                    {
                        "message": (
                            f"value must be 0..{BUMP_FLOOR - 1}; anything larger "
                            "would masquerade as an operator bump - use action 'top'"
                        )
                    },
                    status=400,
                )
            if int(value) == 0:
                # A priority of 0 is what an untouched row carries, and the download
                # loop reads it as "no opinion" -- so `set 0` used to stamp every
                # selected row and change nothing, while reporting them as updated.
                action = "clear"

        youtube_ids = validated_data.get("ids")
        page = validated_data.get("page")
        resolved_ids = []
        page_info = None
        if not youtube_ids and page:
            try:
                resolved_ids, page, page_size, total_hits = priority_page_ids(
                    request, validated_data
                )
            except ValueError as exc:
                return Response({"message": str(exc)}, status=400)
            if not resolved_ids:
                return Response(
                    {
                        "message": (
                            f"page {page} of this queue slice is empty - "
                            "nothing to move"
                        )
                    },
                    status=400,
                )
            page_info = {
                "page": page,
                "page_size": page_size,
                "total_hits": total_hits,
            }

        # A filter that selects the whole 242k-row queue is one click away from
        # "download everything". A bump therefore has to say WHICH rows it means:
        # the bare `filter=pending` default is not a scope. A page is a scope,
        # because those are the rows the operator is looking at. Clearing is
        # safe unscoped, because it can only remove ordering, never add work.
        scoped = bool(
            youtube_ids
            or resolved_ids
            or validated_data.get("q")
            or validated_data.get("channel")
            or validated_data.get("vid_type")
        )
        if not scoped and action in ("top", "set"):
            return Response(
                {
                    "message": (
                        "refusing to bump the entire queue: pass ids, page, q, "
                        "channel or vid_type"
                    )
                },
                status=400,
            )

        target_ids = youtube_ids or resolved_ids
        try:
            if target_ids:
                if action == "clear":
                    updated = bump.clear({"terms": {"youtube_id": target_ids}})
                else:
                    updated = bump.by_ids(
                        target_ids, value, validated_data.get("auto_start", True)
                    )
                if youtube_ids:
                    target = f"{len(target_ids)} selected"
                else:
                    target = f"page {page} ({len(target_ids)} rows)"
            else:
                query = priority_query(validated_data)
                if action == "clear":
                    updated = bump.clear(query)
                else:
                    updated = bump.by_query(
                        query, value, validated_data.get("auto_start", True)
                    )
                target = "filtered queue"
        except Exception as exc:  # pylint: disable=broad-except
            return Response({"message": f"priority update failed: {exc}"}, status=500)

        return Response(
            {
                "action": action,
                "target": target,
                "page": page_info,
                "updated": updated,
                # ES answers 200 for a partial run: a client that shows
                # "done" on a timed-out update_by_query is lying to the
                # operator, so the flag travels with the count
                "partial": bump.partial,
                "queue": describe_queue(),
            }
        )


class DownloadRuleApiView(ApiBaseView):
    """resolves to /api/download/priority/rules/
    GET: list keyword rules
    POST: create or replace a rule, then apply it
    DELETE: remove a rule
    """

    permission_classes = [AdminOnly]

    def get(self, request):
        """list rules, highest priority first"""
        rules = QueueRules()
        rules.ensure_index()
        return Response({"rules": rules.list_rules()})

    def post(self, request):
        """save a rule and re-evaluate the pending queue against it"""
        serializer = QueueRuleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        validated_data = serializer.validated_data

        rules = QueueRules()
        rules.ensure_index()
        try:
            rule_id = rules.save(validated_data, validated_data.get("id"))
        except ValueError as error:
            return Response({"message": str(error)}, status=400)

        # recompute, not apply: `_apply_rule` only ever RAISES a value, so
        # editing a rule's priority (or lowering it) would otherwise leave the
        # number the old version handed out in place forever.
        applied = rules.recompute()
        return Response(
            {
                "id": rule_id,
                "rules": rules.list_rules(),
                "applied": applied,
            }
        )

    def delete(self, request):
        """delete one rule by id"""
        rule_id = request.data.get("id") or request.query_params.get("id")
        if not rule_id:
            return Response({"message": "id required"}, status=400)
        rules = QueueRules()
        try:
            rules.delete(rule_id)
        except ValueError as error:
            # The id is part of an Elasticsearch path; a malformed one is a bad
            # request, not a server error.
            return Response({"message": str(error)}, status=400)
        # A deleted rule must stop having an effect: `_apply_rule` only ever
        # raises a priority, so without a recompute the value it handed out
        # would outlive the rule that justifies it.
        applied = rules.recompute()
        return Response(
            {"deleted": rule_id, "applied": applied, "queue": describe_queue()}
        )


class DownloadRuleApplyApiView(ApiBaseView):
    """resolves to /api/download/priority/rules/apply/
    POST: re-evaluate every rule across the pending queue
    """

    permission_classes = [AdminOnly]

    def post(self, request):
        """apply all enabled rules now"""
        applied = QueueRules().apply()
        return Response({"applied": applied, "queue": describe_queue()})


class AutoDownloadApiView(ApiBaseView):
    """resolves to /api/download/auto/
    GET: is the scheduler allowed to start downloads on its own?
    PUT: set that switch; enabling starts a run, because that is what the gesture means

    Kept separate from /api/appsettings/ on purpose: the switch is flipped from the
    Downloads page, often, and a full config round-trip is both slower and racy against
    anyone with the Settings page open. One key, one endpoint, one owner.
    """

    permission_classes = [AdminOnly]

    @extend_schema(
        responses={200: AutoDownloadSerializer()},
        description="automatic download switch state",
    )
    def get(self, request):
        """current state of the switch"""
        return Response({"enabled": auto_download_enabled()})

    @extend_schema(
        request=AutoDownloadSerializer(),
        responses={
            200: AutoDownloadSerializer(),
            400: OpenApiResponse(
                ErrorResponseSerializer(), description="enabled must be a boolean"
            ),
        },
        description="set the automatic download switch",
    )
    def put(self, request):
        """set the switch, and start a run when it is turned on"""
        serializer = AutoDownloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        enabled = serializer.validated_data["enabled"]

        try:
            set_auto_download(enabled)
        except (ValueError, KeyError, TypeError) as error:
            return Response(
                {"error": f"could not save the switch: {error}"}, status=400
            )

        started = None
        if enabled:
            # Turning it on is a request to resume, not merely to remember a preference.
            # `force` because the flag we just set is what would otherwise gate it.
            started = download_pending.delay(force=True).id

        return Response({"enabled": enabled, "started_task": started})
