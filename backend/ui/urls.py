"""Routes for the shell. Mounted at /v2/, beside the SPA at /.

The audit at the bottom is not decoration. It runs when the app loads its URLconf, so a
route that grows a destructive verb fails the application rather than the operator.
"""

from django.urls import include, path
from ui import views
from ui.src import policy

app_name = "ui"

urlpatterns = [
    path("", views.HomeView.as_view(), name="home"),
    path("queue/", views.QueueView.as_view(), name="queue"),
    path("queue/auto/", views.QueueAutoView.as_view(), name="queue_auto"),
    path("video/<str:video_id>/", views.VideoView.as_view(), name="video"),
    path(
        "video/<str:video_id>/transcribe/",
        views.VideoTranscribeView.as_view(),
        name="video_transcribe",
    ),
    path("channel/<str:channel_id>/", views.ChannelView.as_view(), name="channel"),
    # One screen per package, each in its own module: the split exists so that two people
    # (or two agents) adding two screens cannot touch the same file.
    path("find/", include("ui.urls_find")),
    path("words/", include("ui.urls_words")),
    path("library/", include("ui.urls_library")),
    path("asr/", include("ui.urls_asr")),
    path("continue/", include("ui.urls_continue")),
    path("status/", include("ui.urls_status")),
    path("act/", include("ui.urls_gate")),
]

# Import-time, not test-time: the process refuses to start with a policy it cannot state.
URL_METHODS = policy.audit(urlpatterns, namespaced=app_name)
