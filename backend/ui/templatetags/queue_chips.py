"""Tags for the queue screen's chips and row actions.

Glue only: every query string is built in `ui.views_queue_actions`, where it can be
tested. A template that does querystring arithmetic cannot be, and the operator's
complaint was the screen this replaces.
"""

from django import template
from ui.views_queue_actions import (
    ERROR_OPTIONS,
    FILTER_OPTIONS,
    chip_list,
)
from ui.views_queue_actions import download_action_url as build_action_url

register = template.Library()


@register.simple_tag
def filter_chips(params):
    """The status filter as one anchor per option."""
    return chip_list(params, "filter", FILTER_OPTIONS)


@register.simple_tag
def sort_chips(params):
    """The sort order as one anchor per option."""
    from ui.views import SORTS  # noqa: PLC0415 - avoid a view import at app load

    return chip_list(params, "sort", [(sort, sort) for sort in SORTS])


@register.simple_tag
def error_chips(params):
    """The error filter as one anchor per option."""
    return chip_list(params, "error", ERROR_OPTIONS)


@register.simple_tag
def download_action_url(video_id):
    """The POST address for one row's Download now."""
    return build_action_url(video_id)
