"""The curation preview: one address, one pattern (story: batch curation, read half).

Mounted from `ui/urls.py` at `curate/`. Like every other `urls_*.py` in this shell, it does
not set `app_name`: it lives inside the shell's `ui` namespace, so its route is `ui:curate`.
The integrator adds the include to `ui/urls.py`.
"""

from django.urls import path
from ui.views_curate import CurateApplyView, CurateView

urlpatterns: list = [
    path("", CurateView.as_view(), name="curate"),
    path("apply/", CurateApplyView.as_view(), name="curate_apply"),
]
