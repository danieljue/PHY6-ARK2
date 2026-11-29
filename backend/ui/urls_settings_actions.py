"""Routes for maintenance: imports, metadata re-sync, backup -- work package SETTINGS-ACTIONS.

Mounted from `ui/urls.py`. This module deliberately does NOT set `app_name`: it lives inside
the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.

OWNERSHIP: SETTINGS-ACTIONS owns this file, its views, templates and tests, and nothing
else. Do not edit `ui/urls.py`, `ui/src/policy.py`, `ui/templates/ui/base.html`,
`ui/views.py` or `ui/src/catalog.py`: those belong to the shell and are shared by every
package. Route names are pinned by the nav and by `test_policy.py`; keep them.

Replace the placeholder with the real view. Every write route below was already declared in
the policy audit, so POST is permitted the moment it is implemented -- no policy edit needed.

The page is a GET; each action is a POST of its own route. Every POST route was already
declared additive in `ui/src/policy.py`'s ALLOWED_NON_SAFE, so POST is permitted without a
policy edit -- and none of these views may grow a method that audit does not name.
"""

from django.urls import path
from ui.views_settings_actions import (
    BackupActionView,
    ImportsActionView,
    MaintenanceView,
    ResyncActionView,
)

urlpatterns = [
    path("maintenance/", MaintenanceView.as_view(), name="settings_actions"),
    path("maintenance/imports/", ImportsActionView.as_view(), name="settings_imports"),
    path("maintenance/resync/", ResyncActionView.as_view(), name="settings_resync"),
    path("maintenance/backup/", BackupActionView.as_view(), name="settings_backup"),
]
