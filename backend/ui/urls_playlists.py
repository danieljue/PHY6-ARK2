"""Routes for playlists -- work package PLAYLISTS.

Mounted from `ui/urls.py`. This module deliberately does NOT set `app_name`: it lives inside
the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.

OWNERSHIP: PLAYLISTS owns this file, the views it points at, its templates and its tests -- and
nothing else. Do not edit `ui/urls.py`, `ui/src/policy.py`, `ui/templates/ui/base.html`,
`ui/views.py` or `ui/src/catalog.py`: those belong to the shell and are shared by every
package. Route names are pinned by the nav and by `test_policy.py`; keep them.

Both routes are read-only GETs, by decision (V2-MECE-PLAN): the shell browses playlists, it
does not create, rename, reorder or delete them.
"""

from django.urls import path
from ui.views_playlists import PlaylistView, PlaylistsView

urlpatterns = [
    path("", PlaylistsView.as_view(), name="playlists"),
    path("<str:playlist_id>/", PlaylistView.as_view(), name="playlist"),
]
