"""`GET /v2/posture/` -- the exposure screen (P4).

Mounted from `ui/urls.py` at `posture/` (the integrator's one-line include). This module
deliberately does NOT set `app_name`: it lives inside the shell's `ui` namespace, so its
route is `ui:posture` like every other page, exactly as `urls_status` does.

One route, one verb. `ui/src/policy.py` refuses a non-safe method on a route it has not
been told about, and this page has nothing to allow: it probes this process, the broker,
the cluster, and the media directory, and renders what it measured.
"""

from django.urls import path
from ui.views_posture import PostureView

urlpatterns: list = [
    path("", PostureView.as_view(), name="posture"),
]
