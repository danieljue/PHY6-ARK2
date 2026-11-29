"""The queue screen's Download now route.

Mounted from `ui/urls.py` at `queue/` (the integrator adds the include). This module
deliberately does NOT set `app_name`: it is inside the shell's `ui` namespace, so its
routes are `ui:<name>` like every other page. The POST route is named `queue_download`
and belongs in `ui.src.policy.ALLOWED_NON_SAFE` and in the closed route set.
"""

from django.urls import path
from ui.views_queue_actions import QueueDownloadView

urlpatterns = [
    path("dl/<str:video_id>/", QueueDownloadView.as_view(), name="queue_download"),
]
