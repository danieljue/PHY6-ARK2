"""Routes for application and per-user settings -- work package SETTINGS-APP.

Mounted from `ui/urls.py`. This module deliberately does NOT set `app_name`: it lives inside
the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.

OWNERSHIP: SETTINGS-APP owns this file, the views it points at, its templates and its tests -- and
nothing else. Do not edit `ui/urls.py`, `ui/src/policy.py`, `ui/templates/ui/base.html`,
`ui/views.py` or `ui/src/catalog.py`: those belong to the shell and are shared by every
package. Route names are pinned by the nav and by `test_policy.py`; keep them.

Replace the placeholder with the real view. Every write route below was already declared in
the policy audit, so POST is permitted the moment it is implemented -- no policy edit needed.
"""

from django.urls import path
from ui.views_todo import TodoWritableView

urlpatterns = [
    path("", TodoWritableView.as_view(section="Application settings"), name="settings_app"),
    path("user/", TodoWritableView.as_view(section="Your settings"), name="settings_user"),
]
