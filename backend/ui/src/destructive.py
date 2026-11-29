"""Deletion in the shell: two steps, expiring, audited, and impossible to do by accident.

Nothing in this module is called yet, and that is the point: P1 of the new UI is read-only
except for the scheduler switch. This is the gate P2 has to pass before the first row can
be removed from a queue, and it exists now so that the gate is not invented in a hurry by
whoever writes that button.

The shape of it, and why each part is there:

**Two steps.** A destructive request must carry a token that was issued by a preview of
the *same* effect. A single click cannot destroy anything, because the click has nothing
to send. The preview is where a human sees "this will remove 412 rows from the queue" --
the number is the point, not the ceremony.

**Bound to the effect.** The token is an HMAC over the action name and a digest of the
exact payload. Change one id and the digest changes and the token is worthless, so a
token issued for "these 3 rows" cannot be replayed against "all 412".

**Expiring.** Ten minutes. A confirmation prepared at breakfast and clicked at lunch is
not a confirmation of what is on screen.

**Audited.** Every attempt writes one line, including the refusals. A refused delete is
evidence about a person, a script or a bug, and it is exactly the line nobody writes
when the mechanism is a bare `DELETE` endpoint.

Stateless on purpose: the token carries its own issue time and signature, so this works
across the two tiers (web and worker) without a shared session store, and a container
replace does not invalidate a confirmation mid-click. The cost is that a token is not
single-use; the effect digest is what makes replay harmless -- replaying it performs the
same delete, which is already done and therefore a no-op.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

TOKEN_TTL = 600
TOKEN_VERSION = "v1"
FIELD_NAME = "confirm"


class DestructiveRefused(Exception):
    """The request did not prove it was meant. Nothing was deleted."""


def effect_digest(action: str, payload) -> str:
    """A stable identity for "what this request would do"."""
    canonical = json.dumps(
        {"action": action, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sign(body: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode("utf-8"), body.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def issue_token(action: str, payload, now: float | None = None) -> str:
    """Mint a confirmation for exactly this effect. Shown to the operator with a count."""
    issued = int(now if now is not None else time.time())
    body = f"{TOKEN_VERSION}:{issued}:{effect_digest(action, payload)}"
    return f"{body}:{_sign(body)}"


def verify_token(
    token: str | None,
    action: str,
    payload,
    now: float | None = None,
    ttl: int = TOKEN_TTL,
) -> None:
    """Raise DestructiveRefused unless this token confirms this exact effect, recently."""
    if not token:
        raise DestructiveRefused(
            "no confirmation token: a destructive action must be previewed first"
        )

    parts = token.split(":")
    if len(parts) != 4 or parts[0] != TOKEN_VERSION:
        raise DestructiveRefused("malformed confirmation token")

    _, issued, digest, signature = parts
    body = f"{TOKEN_VERSION}:{issued}:{digest}"
    if not hmac.compare_digest(signature, _sign(body)):
        raise DestructiveRefused("confirmation token was not issued by this archive")

    try:
        age = (now if now is not None else time.time()) - int(issued)
    except ValueError as error:
        raise DestructiveRefused(
            "confirmation token has no readable issue time"
        ) from error

    if age < 0:
        raise DestructiveRefused("confirmation token is dated in the future")
    if age > ttl:
        raise DestructiveRefused(
            f"confirmation expired {int(age - ttl)}s ago: preview the effect again"
        )
    if not hmac.compare_digest(digest, effect_digest(action, payload)):
        raise DestructiveRefused(
            "confirmation does not match this effect: the payload changed since the preview"
        )


def require_confirmation(request, action: str, payload, ttl: int = TOKEN_TTL) -> None:
    """The one call a destructive view makes before doing anything."""
    token = request.POST.get(FIELD_NAME) or request.headers.get("X-Confirm-Effect")
    try:
        verify_token(token, action, payload, ttl=ttl)
    except DestructiveRefused as refusal:
        audit(request, action, payload, outcome="refused", detail=str(refusal))
        raise
    audit(request, action, payload, outcome="confirmed")


def _who(request) -> str:
    """Who asked, as far as the record can know it.

    This archive's user model is keyed by `name` (`USERNAME_FIELD`), not `username`, so
    reading `username` recorded every authenticated attempt as "anonymous" -- in the one
    field the line exists for. `get_username()` is Django's own accessor and honours
    USERNAME_FIELD, so it is asked first and the explicit attributes are the fallback.
    """
    user = getattr(request, "user", None)
    if user is None:
        return "anonymous"
    # Only an explicit False means signed out (Django's AnonymousUser says so). An object
    # that does not answer the question at all is a test double or a proxy, and calling it
    # anonymous would put a falsehood in the one field the line exists for.
    if getattr(user, "is_authenticated", None) is False:
        return "anonymous"
    getter = getattr(user, "get_username", None)
    if callable(getter):
        name = getter()
        if name:
            return str(name)
    return str(getattr(user, "name", "") or getattr(user, "username", "") or "unknown")


def audit(request, action: str, payload, *, outcome: str, detail: str = "") -> None:
    """One line per attempt, refusals included.

    Written through logging so it lands wherever the app's logs already land; the record
    is JSON so a later reader does not have to parse prose to count refusals.
    """
    record = {
        "event": "destructive-attempt",
        "action": action,
        "outcome": outcome,
        "detail": detail,
        "user": _who(request),
        "path": getattr(request, "path", ""),
        "payload": payload if _small(payload) else "<large>",
    }
    line = json.dumps(record, default=str, sort_keys=True)
    (logger.warning if outcome == "refused" else logger.info)(line)


def _small(payload) -> bool:
    try:
        return len(json.dumps(payload, default=str)) <= 2000
    except (TypeError, ValueError):
        return False


def assert_within(path, root) -> Path:
    """Refuse a filesystem target that is not inside the root it claims to belong to.

    Belt and braces for a future "delete this media file" path: a video id arrives from
    a form, becomes a filename, and one `..` in it would otherwise reach the rest of the
    volume. Resolution happens before the comparison so a symlink cannot be used to step
    outside, and the root is resolved too, so the check does not depend on how the
    caller spelled it.
    """
    target = Path(path).resolve()
    boundary = Path(root).resolve()
    if target == boundary or boundary not in target.parents:
        raise DestructiveRefused(f"{target} is outside {boundary}")
    return target
