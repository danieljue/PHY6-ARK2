"""The queue screen's write routes.

Mounted from `ui/urls.py` at `queue/` (the integrator adds the include). This module
deliberately does NOT set `app_name`: it is inside the shell's `ui` namespace, so its
routes are `ui:<name>` like every other page. Both POST routes -- `queue_download`
(one row) and `queue_bulk` (a selection, or a whole page) -- belong in
`ui.src.policy.ALLOWED_NON_SAFE` and in the closed route set.
"""

from django.urls import path
from ui.views_queue_actions import QueueBulkView, QueueDownloadView

urlpatterns = [
    path("dl/<str:video_id>/", QueueDownloadView.as_view(), name="queue_download"),
    path("bulk/", QueueBulkView.as_view(), name="queue_bulk"),
]
