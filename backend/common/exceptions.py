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


def _ensure_error_key(response):
    """Give every error response an ``error`` member.

    DRF says ``{"detail": ...}`` for 401, 403 and its own 404s, while this app's views say
    ``{"error": ...}``. A client that checks only for ``error`` therefore reads every auth
    failure as success: the TubeArchivist Companion extension does exactly that, so a stale
    token made it paint a green "already downloaded" tick on every YouTube thumbnail while
    the archive had nothing. One key, on both, cannot be misread either way.
    """
    # Self-guarding: a successful body must never gain an error member. Relying on the caller
    # to filter by status meant a 200 could be rewritten into something that looks failed.
    if getattr(response, "status_code", 200) < 400:
        return response

    data = getattr(response, "data", None)
    if not isinstance(data, dict) or "error" in data:
        return response

    message = data.get("detail") or data.get("message") or "request failed"
    data["error"] = str(message)[:MAX_DETAIL]
    return response


def bad_request_logging_exception_handler(exc, context):
    """Log full request context on a 400, then return DRF's normal response."""
    response = exception_handler(exc, context)

    if response is None:
        return response

    # Applied to every error, not only 400: an unauthorised or missing-document response that
    # a client cannot recognise as an error is how the UI ends up claiming something it does
    # not have.
    if response.status_code >= 400:
        _ensure_error_key(response)

    if response.status_code != 400:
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
