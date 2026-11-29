"""The words screen, mounted from `ui/urls.py` at `words/`.

This module deliberately does NOT set `app_name`: it is one route inside the shell's `ui`
namespace, so its address is `ui:words` like every other page.
"""

from django.urls import path
from ui.views_words import WordsView

urlpatterns: list = [
    path("", WordsView.as_view(), name="words"),
]
