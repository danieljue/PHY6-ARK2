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
    # The download route lives in its own module so a package could add it without owning
    # views.py; it defines `dl/<video_id>/`, i.e. /v2/queue/dl/<id>/.
    path("queue/", include("ui.urls_queue_actions")),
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
    path("asr/", include("ui.urls_asr_settings")),
    path("continue/", include("ui.urls_continue")),
    path("status/", include("ui.urls_status")),
    path("logs/", include("ui.urls_logs")),
    path("integrity/", include("ui.urls_integrity")),
    path("posture/", include("ui.urls_posture")),
    path("curate/", include("ui.urls_curate")),
    # The screens that make this shell complete rather than a companion to the SPA. Each is
    # its own module for the usual reason: a package owns files, never a shared one.
    path("auth/", include("ui.urls_auth")),
    path("channels/", include("ui.urls_channels")),
    path("playlists/", include("ui.urls_playlists")),
    path("settings/", include("ui.urls_settings_app")),
    path("settings/", include("ui.urls_settings_ops")),
    path("settings/", include("ui.urls_settings_actions")),
    path("", include("ui.urls_transcript_file")),
    path("thumb/", include("ui.urls_thumbs")),
    path("act/", include("ui.urls_gate")),
]

# Import-time, not test-time: the process refuses to start with a policy it cannot state.
URL_METHODS = policy.audit(urlpatterns, namespaced=app_name)
