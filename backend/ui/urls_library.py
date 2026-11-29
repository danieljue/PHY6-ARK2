"""The channel index: what is here and what has no words (story B1/B3).

Mounted from `ui/urls.py` at `library/`. This module deliberately does NOT set `app_name`: it
is inside the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.
"""

from django.urls import path
from ui.views_library import LibraryView

urlpatterns: list = [
    path("", LibraryView.as_view(), name="library"),
]
