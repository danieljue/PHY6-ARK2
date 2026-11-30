"""Template tags for the queue's live progress snapshot.

The snapshot is read once per page render and stashed on the request, so the
rows table and the rail card both read the same answer without a second Redis
scan. The endpoint is resolved here, not in a template: the reverse falls back
to the literal path when the URL module is not wired into the URLconf yet, so a
page never fails to render over an unwired address.
"""

from django import template
from django.urls import NoReverseMatch, reverse
from ui.src import live

register = template.Library()

_FALLBACK_ENDPOINT = "/v2/queue/live/"


@register.simple_tag
def live_endpoint() -> str:
    try:
        return reverse("ui:queue_live")
    except NoReverseMatch:
        return _FALLBACK_ENDPOINT


@register.simple_tag(takes_context=True)
def live_snapshot(context) -> dict:
    """The live records, read once and stashed on the request."""
    request = context.get("request")
    if request is not None:
        stashed = getattr(request, "_live_snapshot", None)
        if stashed is not None:
            return stashed
    snapshot = live.active()
    if request is not None:
        setattr(request, "_live_snapshot", snapshot)
    return snapshot


@register.filter
def live_of(by_id: dict, youtube_id: str):
    """The record for one row, or nothing: no record means the template renders
    no bar at all."""
    return (by_id or {}).get(youtube_id)
