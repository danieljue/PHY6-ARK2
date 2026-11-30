"""`GET /v2/logs/` -- the durable log, read in the tail.

Mounted from `ui/urls.py` at `logs/` (the integrator's one-line include). This
module deliberately does NOT set `app_name`: it lives inside the shell's `ui`
namespace, so its route is `ui:logs` like every other page, exactly as
`urls_status` does.

One route, one verb, nothing written: `ui/src/policy.py` refuses a non-safe
method on a route it has not been told about, and a log viewer that could
answer POST would be able to write to a screen whose whole point is that it
cannot.
"""

from django.urls import path
from ui.views_logs import LogsView

urlpatterns: list = [
    path("", LogsView.as_view(), name="logs"),
]
