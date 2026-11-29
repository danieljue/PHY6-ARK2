"""Search across the archive (story B2).

Mounted from `ui/urls.py` at `find/`. This module deliberately does NOT set `app_name`: it
is inside the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.
"""

from django.urls import path
from ui.views_find import FindView

urlpatterns = [
    path("", FindView.as_view(), name="find"),
]
