"""`GET /v2/integrity/` -- does the archive still match what it claims (P4).

Mounted from `ui/urls.py` at `integrity/` (the integrator's one-line include). This
module deliberately does NOT set `app_name`: it lives inside the shell's `ui` namespace,
so its route is `ui:integrity` like every other page, exactly as `urls_status` does.

One route, one verb. `ui/src/policy.py` refuses a non-safe method on a route it has not
been told about, and this page has nothing to allow: it reads the cluster and renders
what it read. GET-only also means it needs no policy entry -- but it does need an entry
in the closed route set, so that a route the audit does not know about cannot appear.
"""

from django.urls import path
from ui.views_integrity import IntegrityView

urlpatterns: list = [
    path("", IntegrityView.as_view(), name="integrity"),
]
