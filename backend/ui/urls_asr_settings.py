"""Settings for the transcript pipeline.

Mounted from `ui/urls.py` at `asr/`, so the route is `/v2/asr/settings/`. This module
deliberately does NOT set `app_name`: it is inside the shell's `ui` namespace, so its
routes are `ui:<name>` like every other page.

One route, one method change: `asr_settings` answers POST to write the three caption
knobs, and the policy audit refuses to load the shell until `ui:asr_settings` is in
`ALLOWED_NON_SAFE` -- which is correct, because the write goes through
`ui.src.seatbelt` first and cannot lose a byte.
"""

from django.urls import path
from ui.views_asr_settings import AsrSettingsView

urlpatterns: list = [
    path("settings/", AsrSettingsView.as_view(), name="asr_settings"),
]
