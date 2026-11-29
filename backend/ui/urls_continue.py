"""Half-finished videos (story A6).

Mounted from `ui/urls.py` at `continue/`. This module deliberately does NOT set `app_name`: it
is inside the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.
"""

from django.urls import path
from ui.views_continue import ContinueView

urlpatterns: list = [
    path("", ContinueView.as_view(), name="continue"),
]
