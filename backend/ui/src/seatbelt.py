"""The read-only seatbelt: one flag that stops every removal before anything else runs.

`TA_UI_READ_ONLY=1` in the environment turns the shell's destructive half off without
taking the pages away: the four gate routes still exist, the two previews still render, the
two confirmations answer 503 naming the flag, and every read page -- the status console
included -- still answers. What stops is the effect.

Why the routes and not the templates: a hidden button is a promise about today's HTML. The
check lives in `_GateView.stopped`, which every POST calls before the confirmation token is
even looked at, so a request carrying no token and a request carrying a real one get the
same refusal for the same reason -- and the line the audit writes says which flag did it.

Why the flag is read on every call rather than captured at import: a test has to be able to
set it in-process, and an operator debugging a container should get the truth rather than
the environment the worker started with. In production the environment is still what
changes, and that needs a restart, which is the whole point of an environment variable.

Why the fall-through is "writable": `0`, `no`, `off`, `false`, an empty value and anything
unparsable all leave the shell working normally. A safety switch that silently *enables*
destruction because of a typo is worse than one that silently disables it, so only the words
that plainly mean on are on.
"""

from __future__ import annotations

import os

from django.http import HttpResponse
from ui.src import destructive

#: The variable, named once. Every sentence and every audit line quotes this constant, so
#: the flag an operator is told about is the flag that was read.
FLAG = "TA_UI_READ_ONLY"

#: What "on" means here, case- and whitespace-insensitive.
TRUE_WORDS = frozenset({"1", "true", "yes", "on"})

#: The one sentence a refused request gets, wherever it came from.
SENTENCE = (
    "This archive is in read-only mode (TA_UI_READ_ONLY); the action was not performed."
)

#: The action recorded when a caller does not say which effect it was attempting.
DEFAULT_ACTION = "ui.read-only"


def read_only() -> bool:
    """Is the flag on right now? Read per call, so nothing is captured at import."""
    return (os.environ.get(FLAG) or "").strip().lower() in TRUE_WORDS


def refuse(request, action: str = DEFAULT_ACTION, payload=None) -> HttpResponse:
    """Write one audit line naming the flag, and answer 503 with the sentence.

    Refusals are audited for the same reason the gate audits its own: an attempt that did
    not happen is evidence about a person, a script or a stale browser tab, and it is the
    line nobody writes when the mechanism is a bare endpoint.
    """
    destructive.audit(
        request,
        action,
        payload if payload is not None else {},
        outcome="refused",
        detail=f"read-only mode: {FLAG} is set, so the action was not performed",
    )
    return HttpResponse(SENTENCE, status=503, content_type="text/plain; charset=utf-8")
