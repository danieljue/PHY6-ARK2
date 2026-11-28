"""download serializers"""

# pylint: disable=abstract-method

from common.serializers import PaginationSerializer, ValidateUnknownFieldsMixin
from rest_framework import serializers
from video.src.constants import VideoTypeEnum


class DownloadItemSerializer(serializers.Serializer):
    """serialize download item"""

    auto_start = serializers.BooleanField(required=False)
    channel_id = serializers.CharField()
    channel_indexed = serializers.BooleanField()
    channel_name = serializers.CharField()
    duration = serializers.CharField()
    # numeric twin of ``duration`` (which is a display label): length ordering
    # needs a number, and surfacing it makes the sort verifiable from the API.
    dur_seconds = serializers.IntegerField(required=False, allow_null=True)
    # surfaced so the queue can show *why* a row sits where it does: an
    # operator bump is epoch-millis (>= BUMP_FLOOR), a keyword rule is a small
    # int.  Without this the new sort order is unverifiable from the API.
    dl_priority = serializers.IntegerField(required=False, allow_null=True)
    message = serializers.CharField(required=False)
    published = serializers.CharField(allow_null=True)
    status = serializers.ChoiceField(choices=["pending", "ignore"], required=False)
    timestamp = serializers.IntegerField(allow_null=True)
    title = serializers.CharField()
    vid_thumb_url = serializers.CharField(allow_null=True)
    vid_type = serializers.ChoiceField(choices=VideoTypeEnum.values())
    youtube_id = serializers.CharField()
    _index = serializers.CharField(required=False)
    _score = serializers.IntegerField(required=False)


class DownloadListSerializer(serializers.Serializer):
    """serialize download list"""

    data = DownloadItemSerializer(many=True)
    paginate = PaginationSerializer()


class DownloadListQuerySerializer(ValidateUnknownFieldsMixin, serializers.Serializer):
    """serialize query params for download list"""

    filter = serializers.ChoiceField(choices=["pending", "ignore"], required=False)
    vid_type = serializers.ChoiceField(
        choices=VideoTypeEnum.values_known(), required=False
    )
    channel = serializers.CharField(required=False, help_text="channel ID")
    page = serializers.IntegerField(required=False, min_value=1)
    q = serializers.CharField(required=False, help_text="Search Query")
    error = serializers.BooleanField(required=False, allow_null=True)
    # The whitelist below is closed on purpose: every value maps to a concrete
    # ``sort`` clause in views.QUEUE_SORTS, so an unknown value is a 400 instead
    # of an ES error. Each order answers a real question - what was added last,
    # what a channel published last, what the strategy will take next.
    sort = serializers.ChoiceField(
        choices=[
            "queue",
            "priority",
            "added-newest",
            "added-oldest",
            "published-newest",
            "published-oldest",
            "title",
            "channel",
            "length-longest",
            "length-shortest",
        ],
        required=False,
        help_text="Sort order, defaults to queue (auto first, then oldest added)",
    )


class DownloadListQueueDeleteQuerySerializer(serializers.Serializer):
    """serialize bulk delete download queue query string"""

    filter = serializers.ChoiceField(choices=["pending", "ignore"])
    channel = serializers.CharField(required=False, help_text="channel ID")
    vid_type = serializers.ChoiceField(
        choices=VideoTypeEnum.values_known(), required=False
    )


class AddDownloadItemSerializer(serializers.Serializer):
    """serialize single item to add"""

    youtube_id = serializers.CharField()
    status = serializers.ChoiceField(choices=["pending", "ignore-force"])


class AddToDownloadListSerializer(serializers.Serializer):
    """serialize add to download queue data"""

    data = AddDownloadItemSerializer(many=True)


class AddToDownloadQuerySerializer(serializers.Serializer):
    """add to queue query serializer"""

    autostart = serializers.BooleanField(required=False)
    flat = serializers.BooleanField(required=False)
    force = serializers.BooleanField(required=False)


class BulkUpdateDowloadQuerySerializer(serializers.Serializer):
    """serialize bulk update query"""

    filter = serializers.ChoiceField(choices=["pending", "ignore", "priority"])
    channel = serializers.CharField(required=False)
    vid_type = serializers.ChoiceField(
        choices=VideoTypeEnum.values_known(), required=False
    )
    error = serializers.BooleanField(required=False, allow_null=True)


class BulkUpdateDowloadDataSerializer(serializers.Serializer):
    """serialize data"""

    status = serializers.ChoiceField(
        choices=["pending", "ignore", "priority", "clear_error"]
    )


class DownloadQueueItemUpdateSerializer(serializers.Serializer):
    """update single download queue item"""

    status = serializers.ChoiceField(
        choices=["pending", "ignore", "ignore-force", "priority"]
    )


class QueuePriorityQuerySerializer(serializers.Serializer):
    """which slice of the queue a priority action applies to

    ``q`` is the same free-text query the list endpoint uses, so a bump can be
    scoped exactly to what the operator is looking at: filter by channel, type
    or keyword in the UI, then promote that filtered set.
    """

    action = serializers.ChoiceField(
        choices=["top", "set", "clear"],
        help_text="top: move to the front, set: explicit value, clear: back to strategy order",
    )
    ids = serializers.ListField(
        child=serializers.CharField(),
        required=False,
        help_text="explicit youtube ids, wins over the filter fields",
    )
    q = serializers.CharField(required=False, help_text="Search Query")
    channel = serializers.CharField(required=False, help_text="channel ID")
    vid_type = serializers.ChoiceField(
        choices=VideoTypeEnum.values_known(), required=False
    )
    filter = serializers.ChoiceField(
        choices=["pending", "ignore", "all"], required=False, default="pending"
    )
    # The operator asked for "move this page to the top", not "move all 242k
    # pending rows to the top". `page` therefore resolves the slice through the
    # SAME query and sort as the list endpoint and bumps the ids it returns, so
    # what gets promoted is exactly what was on screen.
    page = serializers.IntegerField(
        required=False,
        help_text="move only this page of the filtered queue (1-based)",
    )
    page_size = serializers.IntegerField(
        required=False,
        help_text="page size to slice with; defaults to the viewer's page_size setting",
    )
    sort = serializers.ChoiceField(
        choices=[
            "queue",
            "priority",
            "added-newest",
            "added-oldest",
            "published-newest",
            "published-oldest",
            "title",
            "channel",
            "length-longest",
            "length-shortest",
        ],
        required=False,
        help_text="order the page is sliced in; must match the list view's sort",
    )
    error = serializers.BooleanField(
        required=False,
        allow_null=True,
        help_text="match the list view's error filter so page rows line up",
    )
    value = serializers.IntegerField(
        required=False, allow_null=True, help_text="explicit priority value"
    )
    auto_start = serializers.BooleanField(
        required=False,
        default=True,
        help_text="promoted items should be downloaded automatically",
    )


class QueueRuleSerializer(serializers.Serializer):
    """one keyword priority rule"""

    id = serializers.CharField(required=False)
    label = serializers.CharField(required=False, allow_blank=True)
    field = serializers.ChoiceField(choices=["title", "channel_name", "youtube_id"])
    match = serializers.ChoiceField(
        choices=["phrase", "all_words", "regex"], required=False, default="phrase"
    )
    value = serializers.CharField()
    priority = serializers.IntegerField(required=False, default=100)
    enabled = serializers.BooleanField(required=False, default=True)


class DownloadAggBucketSerializer(serializers.Serializer):
    """serialize bucket"""

    key = serializers.ListField(child=serializers.CharField())
    key_as_string = serializers.CharField()
    doc_count = serializers.IntegerField()


class DownloadAggsSerializer(serializers.Serializer):
    """serialize download channel bucket aggregations"""

    doc_count_error_upper_bound = serializers.IntegerField()
    sum_other_doc_count = serializers.IntegerField()
    buckets = DownloadAggBucketSerializer(many=True)


class AutoDownloadSerializer(serializers.Serializer):
    """the scheduler switch

    ``enabled`` is required and strictly boolean: a missing key would otherwise read as
    "leave it alone" on a PUT that RESUME happens to send without a value, and the
    switch would answer 200 while doing nothing.
    """

    enabled = serializers.BooleanField()
