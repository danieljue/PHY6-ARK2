"""Routes for maintenance: imports, metadata re-sync, backup -- work package SETTINGS-ACTIONS.

Mounted from `ui/urls.py`. This module deliberately does NOT set `app_name`: it lives inside
the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.

OWNERSHIP: SETTINGS-ACTIONS owns this file, the views it points at, its templates and its tests -- and
nothing else. Do not edit `ui/urls.py`, `ui/src/policy.py`, `ui/templates/ui/base.html`,
`ui/views.py` or `ui/src/catalog.py`: those belong to the shell and are shared by every
package. Route names are pinned by the nav and by `test_policy.py`; keep them.

Replace the placeholder with the real view. Every write route below was already declared in
the policy audit, so POST is permitted the moment it is implemented -- no policy edit needed.
"""

from django.urls import path
from ui.views_todo import TodoActionView, TodoView

urlpatterns = [
    path("maintenance/", TodoView.as_view(section="Maintenance"), name="settings_actions"),
    path("maintenance/imports/", TodoActionView.as_view(section="Process imports"), name="settings_imports"),
    path("maintenance/resync/", TodoActionView.as_view(section="Re-sync metadata"), name="settings_resync"),
    path("maintenance/backup/", TodoActionView.as_view(section="Back up the index"), name="settings_backup"),
]
