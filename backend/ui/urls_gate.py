"""Destructive actions, behind the confirmation gate (story B5).

Mounted from `ui/urls.py` at `act/`. This module deliberately does NOT set `app_name`: it is
inside the shell's `ui` namespace, so its routes are `ui:<name>` like every other page.

Two effects, four routes, and the pairing is the point: a preview that mints the token, and
a POST that will not act without it. `ui/src/policy.py` names both POSTs as gated, and it
refuses to load the app unless the view module actually imports the gate -- so the day
somebody writes a third POST here without `require_confirmation`, the process will not
start rather than accepting the request.
"""

from django.urls import path
from ui import views_gate

urlpatterns = [
    # The preview comes first so a reader sees the pair in the order they are used: look,
    # then confirm. Neither URL is reachable the other way round -- the preview is GET only
    # and the confirmation is POST only -- so a bookmark, a reload or a link preview cannot
    # perform anything.
    path(
        "ignore/<str:video_id>/preview/",
        views_gate.IgnorePreviewView.as_view(),
        name="gate_ignore_preview",
    ),
    path("ignore/<str:video_id>/", views_gate.IgnoreView.as_view(), name="gate_ignore"),
    path(
        "delete/<str:video_id>/preview/",
        views_gate.DeletePreviewView.as_view(),
        name="gate_delete_preview",
    ),
    path("delete/<str:video_id>/", views_gate.DeleteView.as_view(), name="gate_delete"),
]
