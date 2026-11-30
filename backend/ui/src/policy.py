"""What the shell is allowed to do, expressed as a list that can be checked.

The operator's condition for building this UI was "extra security around preventing
accidental deletions". A policy paragraph does not satisfy that; a check that fails the
build does. This module holds the one fact that check reads: which HTTP methods each
route of the new shell accepts.

The list is deliberately a closed set rather than a rule. `POST /v2/queue/auto/` is the
scheduler switch -- a state change, but not a destructive one: it cannot lose a row, a
file or a byte. Everything else is `GET`/`HEAD`/`OPTIONS` unless it is named in one of the
two lists below, and the difference between them is the point:

* `ALLOWED_NON_SAFE` -- state changes that cannot destroy anything. Adding a route here
  says "this cannot lose a byte", and a reviewer can hold that claim against the view.
* `GATED_NON_SAFE` -- the routes that *do* remove something. `POST` is allowed only when
  the module defining the view imports the gate (`ui.src.destructive`), which is checked
  below rather than trusted. A gated route whose view forgot the gate fails the
  application at URLconf import, so the failure is a process that will not start instead
  of a delete endpoint that quietly exists.

Why bother, when the shell's only removals are two pages a person has to ask for twice?
Because "no other delete button" is a property of today's template, and a template is
edited by whoever is in a hurry. A route audit is a property of the application.
"""

from __future__ import annotations

import sys

from ui.src import destructive

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# route name -> the non-safe methods it may answer to.
# Read it as: the complete list of state changes this UI can make that destroy nothing.
ALLOWED_NON_SAFE = {
    # The scheduler switch. A state change that cannot lose a row, a file or a byte.
    "ui:queue_auto": frozenset({"POST"}),
    # Ask the GPU tool for a transcript: writes one row into ta_asr_queue through
    # common.src.asrqueue, the same module the API uses. Additive -- it asks for work and
    # cannot destroy anything -- so it is here rather than behind the confirmation gate.
    "ui:video_transcribe": frozenset({"POST"}),
    # Start a grab for one queue row, with the automatic switch OFF. Two additive writes:
    # the row's status back to pending, then one force=True dispatch of the same task the
    # API's Start uses. It asks for work; it cannot lose a row, a file or a byte -- and it
    # calls the read-only seatbelt first, because it does touch the network and the disk.
    "ui:queue_download": frozenset({"POST"}),
    # Act on a selection of queue rows (or on one whole page of them): a priority
    # stamp back, and for the "download" gesture the ticked rows set pending plus one
    # forced dispatch of the task the API already starts. Additive writes to the
    # download queue -- it cannot lose a row, a file or a byte -- and it calls the
    # read-only seatbelt first, because it does touch the network and the disk.
    "ui:queue_bulk": frozenset({"POST"}),
    # The transcript pipeline's settings. Writes three caption keys in the existing config
    # document that the downloader reads per video; no new keys, nothing removed.
    "ui:asr_settings": frozenset({"POST"}),
    # Signing in and out: a session write, never a data write. Declared here so the login
    # screen can be built without editing the audit -- which is the point of declaring the
    # route set up front rather than growing it one page at a time.
    "ui:login": frozenset({"POST"}),
    "ui:logout": frozenset({"POST"}),
    # Settings read and rewrite the app's own configuration document. Same keys the API
    # already writes; nothing is removed, nothing on disk is touched.
    "ui:settings_app": frozenset({"POST"}),
    "ui:settings_user": frozenset({"POST"}),
    "ui:settings_schedule": frozenset({"POST"}),
    # Maintenance asks for work that ADDS output: create job records from the import
    # folders, re-read metadata from the index, write a backup file. None of these removes a
    # row, a file or a byte, which is why they are here and not behind the confirmation gate.
    "ui:settings_imports": frozenset({"POST"}),
    "ui:settings_resync": frozenset({"POST"}),
    "ui:settings_backup": frozenset({"POST"}),
}

# route name -> the non-safe methods it may answer to, but ONLY because the view calls
# `ui.src.destructive.require_confirmation` before it does anything. These are the first
# real removals: a queue row marked ignore, an archived video quarantined and unindexed.
# Kept apart from ALLOWED_NON_SAFE on purpose -- "cannot lose a byte" and "may lose one,
# behind a confirmation" are not the same claim, and a list that mixes them stops being read.
GATED_NON_SAFE = {
    "ui:gate_ignore": frozenset({"POST"}),
    "ui:gate_delete": frozenset({"POST"}),
    # Quarantines media: it does not destroy a byte, but it does take files out of the
    # library, so it carries the same confirmation requirement as the two above. POST, not
    # GET -- a link that moves files can be fired by a prefetcher, a link scanner or a
    # curious curl, and "I only looked at the page" is not a defence for a media move.
    "ui:curate_apply": frozenset({"POST"}),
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


def imports_the_gate(view) -> bool:
    """Whether the module defining this view holds a reference to the confirmation gate.

    A class is audited through the module that defines it, because a module-level import is
    what an import *does*: it leaves a name behind. Both styles count --
    `from ui.src.destructive import require_confirmation` leaves the function,
    `from ui.src import destructive` leaves the module -- since neither is a better signal
    than the other. What this cannot prove is that the call is on the right line; what it
    does prove is that the module knows the gate exists, which is precisely what is missing
    when a POST view is copied and the parts nobody understands are trimmed away.
    """
    handler = getattr(view, "view_class", None) or view
    module = sys.modules.get(getattr(handler, "__module__", "") or "")
    if module is None:  # a view from a module the process never imported: not provable
        return False
    imported = getattr(module, "require_confirmation", None)
    if imported is destructive.require_confirmation:
        return True
    return getattr(module, "destructive", None) is destructive


def _routes(patterns, namespaced: str):
    """(route, view) for every pattern, descending into `include()`s.

    The shell started as one flat URLconf and is now one module per screen. An audit that
    silently skipped what it could not see would be worse than no audit at all: it would
    report a clean sheet for routes it never looked at, which is exactly the failure mode
    this module exists to make impossible.
    """
    for pattern in patterns:
        children = getattr(pattern, "url_patterns", None)
        if children is not None:  # an include(): routes in the same namespace
            yield from _routes(children, namespaced)
            continue
        view = getattr(pattern, "callback", None)
        if view is None:  # a bare pattern with no view: nothing a request can reach
            continue
        route = (
            f"{namespaced}:{pattern.name}"
            if getattr(pattern, "name", None)
            else str(pattern.pattern)
        )
        yield route, view


def audit(urlpatterns, namespaced: str = "ui") -> list:
    """Return [(route, methods)] and raise on anything the policy does not allow.

    Raises rather than warns: a warning in a web server's log is read by nobody, and
    the failure this guards against is silent by nature.
    """
    report = []
    for route, view in _routes(urlpatterns, namespaced):
        methods = methods_of(view)
        allowed = set(SAFE_METHODS) | set(ALLOWED_NON_SAFE.get(route, frozenset()))

        gated = GATED_NON_SAFE.get(route)
        if gated is not None:
            if not imports_the_gate(view):
                raise PolicyViolation(
                    f"{route} is listed in GATED_NON_SAFE, but the module that defines it "
                    "does not import ui.src.destructive, so nothing proves it calls "
                    "require_confirmation before it acts. A destroying route must go "
                    "through the gate, or it must not exist."
                )
            allowed |= set(gated)

        extra = methods - allowed
        if extra:
            raise PolicyViolation(
                f"{route} answers {sorted(extra)}, which the shell's policy does not allow. "
                "A destructive action belongs behind ui.src.destructive.require_confirmation, "
                "and the route belongs in ALLOWED_NON_SAFE only if it is not destructive."
            )
        report.append((route, sorted(methods)))
    return report
