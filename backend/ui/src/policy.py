"""What the shell is allowed to do, expressed as a list that can be checked.

The operator's condition for building this UI was "extra security around preventing
accidental deletions". A policy paragraph does not satisfy that; a check that fails the
build does. This module holds the one fact that check reads: which HTTP methods each
route of the new shell accepts.

The list is deliberately a closed set rather than a rule. `POST /v2/queue/auto/` is the
scheduler switch -- a state change, but not a destructive one: it cannot lose a row, a
file or a byte. Everything else is `GET`/`HEAD`/`OPTIONS`. When the shell eventually
grows a delete, it will not appear here: it has to go through
`ui.src.destructive.require_confirmation`, and adding a route to this allow-list means
editing a file whose whole job is to say "these are the only state changes".

Why bother, when the shell simply has no delete button yet? Because "no delete button"
is a property of today's template, and a template is edited by whoever is in a hurry.
A route audit is a property of the application.
"""

from __future__ import annotations

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# route name -> the non-safe methods it may answer to.
# Read it as: the complete list of ways this UI can change anything.
ALLOWED_NON_SAFE = {
    # The scheduler switch. A state change that cannot lose a row, a file or a byte.
    "ui:queue_auto": frozenset({"POST"}),
    # Ask the GPU tool for a transcript: writes one row into ta_asr_queue through
    # common.src.asrqueue, the same module the API uses. Additive -- it asks for work and
    # cannot destroy anything -- so it is here rather than behind the confirmation gate.
    "ui:video_transcribe": frozenset({"POST"}),
}


class PolicyViolation(RuntimeError):
    """A route accepts a method the policy does not have a place for."""


def route_names(pattern) -> list:
    """Every name a URL pattern can be addressed by, including namespaced ones."""
    names = []
    if getattr(pattern, "name", None):
        names.append(pattern.name)
    return names


def methods_of(view) -> frozenset:
    """The methods a view class will actually answer, upper-cased.

    Django's `View.http_method_names` includes every method by *default*, so a view that
    never sets it advertises DELETE and PUT even though `dispatch` would 405. Reading the
    attribute alone would therefore pass a view that is safe and fail one that is not,
    for the wrong reason -- so a missing attribute is treated as "answers everything",
    which is the conservative reading.
    """
    handler = getattr(view, "view_class", None) or view
    declared = getattr(handler, "http_method_names", None)
    if not declared:
        return frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
    return frozenset(method.upper() for method in declared)


def audit(urlpatterns, namespaced: str = "ui") -> list:
    """Return [(route, methods)] and raise on anything the policy does not allow.

    Raises rather than warns: a warning in a web server's log is read by nobody, and
    the failure this guards against is silent by nature.
    """
    report = []
    for pattern in urlpatterns:
        view = pattern.callback
        methods = methods_of(view)
        route = (
            f"{namespaced}:{pattern.name}"
            if getattr(pattern, "name", None)
            else str(pattern.pattern)
        )
        allowed = set(SAFE_METHODS) | set(ALLOWED_NON_SAFE.get(route, frozenset()))
        extra = methods - allowed
        if extra:
            raise PolicyViolation(
                f"{route} answers {sorted(extra)}, which the shell's policy does not allow. "
                "A destructive action belongs behind ui.src.destructive.require_confirmation, "
                "and the route belongs in ALLOWED_NON_SAFE only if it is not destructive."
            )
        report.append((route, sorted(methods)))
    return report
