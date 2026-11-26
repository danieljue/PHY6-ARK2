"""all api urls"""

from common import views
from django.urls import path

urlpatterns = [
    path("ping/", views.PingView.as_view(), name="ping"),
    # PHY6: tail of the durable log file, consumed by the /logs/ viewer page
    path("logs/", views.LogTailView.as_view(), name="api-logs"),
    path(
        "refresh/",
        views.RefreshView.as_view(),
        name="api-refresh",
    ),
    path(
        "watched/",
        views.WatchedView.as_view(),
        name="api-watched",
    ),
    path(
        "search/",
        views.SearchView.as_view(),
        name="api-search",
    ),
    path(
        "notification/",
        views.NotificationView.as_view(),
        name="api-notification",
    ),
    path(
        "health/",
        views.HealthCheck.as_view(),
        name="api-health",
    ),
    # PHY6: free space on the media filesystem, the floors, and whether a download may
    # start -- the number that decides everything on a 95 %-full archive
    path(
        "disk/",
        views.DiskBudgetView.as_view(),
        name="api-disk",
    ),
    # PHY6: deep search -- captions with timestamps, and comments by text/author
    path("said/", views.SaidView.as_view(), name="api-said"),
    path(
        "comments/search/",
        views.CommentsSearchView.as_view(),
        name="api-comments-search",
    ),
    # PHY6: the full caption track for one video, ordered and bounded
    path("transcript/", views.TranscriptView.as_view(), name="api-transcript"),
    # PHY6: compose a query over the video index
    path("query/", views.QueryView.as_view(), name="api-query"),
    # PHY6: caption coverage -- how much of the archive a phrase search can reach
    path("coverage/", views.CoverageView.as_view(), name="api-coverage"),
    # PHY6: ask the GPU queue for a transcript (queued in ta_asr_queue)
    path("transcribe/", views.TranscribeView.as_view(), name="api-transcribe"),
    # PHY6: download queue aggregates -- 240k rows need a summary, not a list
    path("queue/stats/", views.QueueStatsView.as_view(), name="api-queue-stats"),
    path("queue/pacing/", views.QueuePacingView.as_view(), name="api-queue-pacing"),
]
