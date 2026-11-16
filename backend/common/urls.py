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
]
