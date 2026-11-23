"""PHY6: make a Bad Request attributable.

Why this exists
---------------
Django's ``django.request`` logger records only ``request.path`` on a 400, so a
client polling an endpoint with invalid query parameters produces a wall of::

    WARNING django.request Bad Request: /api/download/

with the query string - the only thing that identifies the offending parameter -
thrown away. That is exactly how 529 untraceable 400s piled up in the in-UI log
and could not be traced back to a caller.

This handler logs the full path (query string included), the caller's
User-Agent, and DRF's validation detail before returning DRF's response
unchanged. It never alters the status code or the response body.
"""

import logging

from rest_framework.views import exception_handler

logger = logging.getLogger("phy6.badrequest")

# Validation detail is normally a few short field errors. Cap it so a client
# that pastes a large value into a query param cannot rotate the log.
MAX_DETAIL = 300


def bad_request_logging_exception_handler(exc, context):
    """Log full request context on a 400, then return DRF's normal response."""
    response = exception_handler(exc, context)

    if response is None or response.status_code != 400:
        return response

    request = context.get("request")
    if request is None:
        return response

    try:
        detail = str(getattr(response, "data", ""))[:MAX_DETAIL]
    except Exception:  # pylint: disable=broad-except
        # Logging must never be the thing that breaks a response.
        detail = "(unavailable)"

    logger.warning(
        "BadRequest %s %s ua=%r detail=%s",
        request.method,
        request.get_full_path(),
        request.META.get("HTTP_USER_AGENT", "-"),
        detail,
    )

    return response
