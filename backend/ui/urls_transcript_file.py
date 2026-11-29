"""Routes for the portable transcript download. Mounted from `ui/urls.py`.

This module deliberately does NOT set `app_name`: it is inside the shell's `ui` namespace,
so its routes are `ui:transcript_vtt` and friends, like every other page. The mount the
integrator adds to `ui/urls.py` is one line:

    path("", include("ui.urls_transcript_file")),

One pattern per format rather than one route with a format parameter: the extension is
part of the address (`.transcript.vtt`, not `?fmt=`), and a named pattern per format keeps
`reverse()` honest about which file a link promises. The `fmt` kwarg is validated against
`transcript_export.FORMATS` by the URL itself -- only the three spelled here can reach the
view.
"""

from django.urls import path
from ui.views_transcript_file import TranscriptFileView

urlpatterns = [
    path(
        "video/<str:video_id>/transcript.vtt",
        TranscriptFileView.as_view(),
        kwargs={"fmt": "vtt"},
        name="transcript_vtt",
    ),
    path(
        "video/<str:video_id>/transcript.srt",
        TranscriptFileView.as_view(),
        kwargs={"fmt": "srt"},
        name="transcript_srt",
    ),
    path(
        "video/<str:video_id>/transcript.txt",
        TranscriptFileView.as_view(),
        kwargs={"fmt": "txt"},
        name="transcript_txt",
    ),
]
