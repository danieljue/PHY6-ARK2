"""all api urls"""

from common import views
from common import deep_views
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
    path("said/", deep_views.SaidView.as_view(), name="api-said"),
    path(
        "comments/search/",
        deep_views.CommentsSearchView.as_view(),
        name="api-comments-search",
    ),
]
