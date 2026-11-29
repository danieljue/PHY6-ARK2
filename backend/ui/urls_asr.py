"""Transcription queue state for the operator (stories C1/C3).

Mounted from `ui/urls.py` at `asr/`. This module deliberately does NOT set `app_name`: it
is inside the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.
"""

from django.urls import path
from ui.views_asr import AsrView

urlpatterns: list = [
    path("", AsrView.as_view(), name="asr"),
]
