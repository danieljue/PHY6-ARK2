"""all download API urls"""

from django.urls import path
from download import views

urlpatterns = [
    path("", views.DownloadApiListView.as_view(), name="api-download-list"),
    path(
        "aggs/",
        views.DownloadAggsApiView.as_view(),
        name="api-download-aggs",
    ),
    # before the <slug:video_id> route, which would otherwise swallow them
    path(
        "auto/",
        views.AutoDownloadApiView.as_view(),
        name="api-download-auto",
    ),
    path(
        "priority/",
        views.DownloadPriorityApiView.as_view(),
        name="api-download-priority",
    ),
    path(
        "priority/rules/",
        views.DownloadRuleApiView.as_view(),
        name="api-download-priority-rules",
    ),
    path(
        "priority/rules/apply/",
        views.DownloadRuleApplyApiView.as_view(),
        name="api-download-priority-rules-apply",
    ),
    path(
        "<slug:video_id>/",
        views.DownloadApiView.as_view(),
        name="api-download",
    ),
]
