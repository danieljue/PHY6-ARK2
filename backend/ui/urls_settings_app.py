"""Routes for application and per-user settings -- work package SETTINGS-APP.

Mounted from `ui/urls.py`. This module deliberately does NOT set `app_name`: it lives inside
the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.

OWNERSHIP: SETTINGS-APP owns this file, the views it points at, its templates and its tests -- and
nothing else. Do not edit `ui/urls.py`, `ui/src/policy.py`, `ui/templates/ui/base.html`,
`ui/views.py` or `ui/src/catalog.py`: those belong to the shell and are shared by every
package. Route names are pinned by the nav and by `test_policy.py`; keep them.

Both routes answer POST, which the policy audit already allows (`ui:settings_app` and
`ui:settings_user` are in `ALLOWED_NON_SAFE`): the writes go through `ui.src.seatbelt`
first and rewrite existing keys in existing documents, removing nothing.
"""

from django.urls import path
from ui.views_settings_app import AppSettingsView, UserSettingsView

urlpatterns = [
    path("", AppSettingsView.as_view(), name="settings_app"),
    path("user/", UserSettingsView.as_view(), name="settings_user"),
]
