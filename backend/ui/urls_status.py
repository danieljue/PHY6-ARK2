"""`GET /v2/status/` -- the operator's console (P3).

Mounted from `ui/urls.py` at `status/` (the integrator's one-line include). This module
deliberately does NOT set `app_name`: it lives inside the shell's `ui` namespace, so its
route is `ui:status` like every other page, exactly as `urls_gate` does.

One route, one verb. `ui/src/policy.py` refuses a non-safe method on a route it has not been
told about, and this page has nothing to allow: it reads the cluster, the queue, redis and
the beat's own schedule, and renders them.
"""

from django.urls import path
from ui.views_status import StatusView

urlpatterns: list = [
    path("", StatusView.as_view(), name="status"),
]
