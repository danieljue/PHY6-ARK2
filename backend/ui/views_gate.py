"""The first two removals, written the only way the shell allows one: twice.

Four routes, two effects:

    GET  /v2/act/ignore/<id>/preview/   state the effect, mint a token, show a button
    POST /v2/act/ignore/<id>/           prove the token, then mark the queue row ignore
    GET  /v2/act/delete/<id>/preview/   state the effect, name the file, mint a token
    POST /v2/act/delete/<id>/           prove the token, then delete the archived video

Every POST does the same four things in the same order, and the order is the whole
design: `seatbelt.read_only` first -- so a container with `TA_UI_READ_ONLY` set answers 503
before it even looks at a token, and does nothing at all -- then
`destructive.require_confirmation`, so a request that cannot prove it was meant is refused
and audited before any code that changes anything is reached; then the effect, then one
audit line saying it happened. A view that reversed the last two would be a delete with a
token stapled on top.

The POST bodies take no fields except the token. Everything else comes from the URL and is
recomputed here, which is why a token minted for one video cannot confirm another: the
payload is derived from the id the request carries, not from what the form says.

Administrators only. These pages can remove something, and the archive's own API draws the
same line (`AdminOnly` on the download queue, `AdminWriteOnly` on the video). A non-staff
user is refused before the token is even looked at, so the answer does not depend on
whether they guessed a token.

An id that names nothing is not a gate failure: it renders the shell's own error page
(`ui.views._refused`, imported rather than copied, so there is one error page and not two).
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from ui.src import catalog, destructive, gate, seatbelt
from ui.views import ShellView, _refused

logger = logging.getLogger(__name__)

PREVIEW_TEMPLATE = "ui/gate/preview.html"
REFUSED_TEMPLATE = "ui/gate/refused.html"


class _GateView(ShellView):
    """Signed in, administrator, and nothing else in common -- the rest differs per effect."""

    #: The action name the token is signed over. A subclass must set it; the preview and
    #: the POST of one effect read the same constant, which is what makes their digests
    #: agree without either of them hard-coding a string.
    action = ""
    effect_words = ""

    def dispatch(self, request, *args, **kwargs):
        # An anonymous request falls through to `ShellView`, which redirects to the login
        # page. A signed-in non-administrator is refused here, before any effect can be
        # read, previewed or confirmed.
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can remove anything from the archive"
            )
        return super().dispatch(request, *args, **kwargs)

    def stopped(self, request, video_id):
        """The read-only seatbelt, checked before anything else a POST does.

        Deliberately before the token is looked at: in read-only mode there is no
        confirmation worth proving, the answer must not depend on whether the request
        carried one, and no code that could touch the queue or a file is reached at all.
        `seatbelt.refuse` writes the audit line and returns the 503.
        """
        if seatbelt.read_only():
            return seatbelt.refuse(request, self.action, gate.payload(video_id))
        return None

    def preview(self, request, row, post_name: str, **extra):
        """Issue the token this row's effect needs, and render the page that shows it."""
        payload = gate.payload(row["video_id"])
        context = {
            "action": self.action,
            "row": row,
            "effect": self.effect_words,
            "token": destructive.issue_token(self.action, payload),
            "field_name": destructive.FIELD_NAME,
            "ttl_minutes": destructive.TOKEN_TTL // 60,
            "post_url": reverse(post_name, args=[row["video_id"]]),
            **extra,
        }
        return render(request, PREVIEW_TEMPLATE, context)

    def confirmed_effect(self, request, video_id: str) -> None:
        """The one thing a subclass has to write: what "yes" means."""
        raise NotImplementedError

    def refusal(self, request, refusal: str, video_id: str, preview_name: str):
        """Render the gate's own sentence. The gate has already written the audit line."""
        response = render(
            request,
            REFUSED_TEMPLATE,
            {
                "message": refusal,
                "action": self.action,
                "video_id": video_id,
                "effect": self.effect_words,
                "retry_url": reverse(preview_name, args=[video_id]),
                "back_url": reverse("ui:queue"),
                "back_words": "Back to the queue",
            },
        )
        response.status_code = 400
        return response


class IgnorePreviewView(_GateView):
    """Show what "stop downloading this" would do to one queue row."""

    http_method_names = ["get", "head", "options"]
    action = gate.ACTION_IGNORE
    effect_words = gate.IGNORE_EFFECT

    def get(self, request, video_id):
        try:
            row = gate.queue_row(video_id)
        except catalog.NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except catalog.Refused as refusal:
            return _refused(request, str(refusal), 400)

        return self.preview(
            request,
            row,
            "ui:gate_ignore",
            kind="ignore",
            back_url=reverse("ui:queue"),
            back_words="Back to the queue",
        )


class IgnoreView(_GateView):
    """Mark one download queue row ignore, once the preview has been confirmed."""

    http_method_names = ["post", "options"]
    action = gate.ACTION_IGNORE
    effect_words = gate.IGNORE_EFFECT

    def post(self, request, video_id):
        stopped = self.stopped(request, video_id)
        if stopped:
            return stopped

        payload = gate.payload(video_id)
        try:
            destructive.require_confirmation(request, self.action, payload)
        except destructive.DestructiveRefused as refusal:
            # Audited inside the gate, refusals included. Nothing has been read, marked or
            # written at this point, and the sentence is the gate's own.
            return self.refusal(
                request, str(refusal), payload["video_id"], "ui:gate_ignore_preview"
            )

        # Same rule as delete: prove the row is still there before claiming it changed.
        # `update_status` on a vanished document is a logged 404 and no exception, so without
        # this check the page would report a change that did not happen.
        try:
            row = gate.queue_row(video_id)
        except catalog.Refused as refusal:
            destructive.audit(
                request, self.action, payload, outcome="failed", detail=str(refusal)
            )
            messages.error(request, str(refusal))
            return redirect("ui:queue")

        try:
            self.confirmed_effect(request, payload["video_id"])
        except Exception as error:  # a failed change must be recorded, not raised
            destructive.audit(
                request, self.action, payload, outcome="failed", detail=str(error)
            )
            logger.warning(f"[ui] gate: ignore {payload['video_id']} failed: {error}")
            messages.error(
                request,
                f"The queue did not take that change: {error}. Nothing was removed.",
            )
            return redirect("ui:queue")

        destructive.audit(
            request,
            self.action,
            payload,
            outcome="done",
            detail="queue row marked ignore",
        )
        messages.success(
            request,
            f"{row['title']} ({payload['video_id']}) is marked ignore. The row stays in the "
            "queue and the downloader skips it from now on; start a run to apply it.",
        )
        return redirect("ui:queue")

    def confirmed_effect(self, request, video_id: str) -> None:
        gate.ignore_effect(video_id)


class DeletePreviewView(_GateView):
    """Show what removing one archived video would do, including the file it moves."""

    http_method_names = ["get", "head", "options"]
    action = gate.ACTION_DELETE
    effect_words = gate.DELETE_EFFECT

    def get(self, request, video_id):
        try:
            row = gate.archived_video(video_id)
        except catalog.NotFound as refusal:
            return _refused(request, str(refusal), 404)
        except catalog.Refused as refusal:
            return _refused(request, str(refusal), 400)

        return self.preview(
            request,
            row,
            "ui:gate_delete",
            kind="delete",
            back_url=reverse("ui:video", args=[row["video_id"]]),
            back_words="Back to the watch page",
        )


class DeleteView(_GateView):
    """Remove one archived video, once the preview has been confirmed."""

    http_method_names = ["post", "options"]
    action = gate.ACTION_DELETE
    effect_words = gate.DELETE_EFFECT

    def post(self, request, video_id):
        stopped = self.stopped(request, video_id)
        if stopped:
            return stopped

        payload = gate.payload(video_id)
        try:
            destructive.require_confirmation(request, self.action, payload)
        except destructive.DestructiveRefused as refusal:
            return self.refusal(
                request, str(refusal), payload["video_id"], "ui:gate_delete_preview"
            )

        # Read after the token is proven, never before: the page a refused request gets
        # must not depend on the index, and a 404 here is a real answer rather than a gate
        # failure. The effect re-reads the document itself.
        try:
            row = gate.archived_video(video_id)
        except catalog.Refused as refusal:
            destructive.audit(
                request, self.action, payload, outcome="failed", detail=str(refusal)
            )
            messages.error(request, str(refusal))
            return redirect("ui:queue")

        try:
            self.confirmed_effect(request, payload["video_id"])
        except Exception as error:  # a failed removal must be recorded, not raised
            destructive.audit(
                request, self.action, payload, outcome="failed", detail=str(error)
            )
            logger.warning(f"[ui] gate: delete {payload['video_id']} failed: {error}")
            messages.error(
                request,
                f"The archive did not remove that video: {error}. Check the watch page "
                "before trying again.",
            )
            return redirect("ui:video", video_id=payload["video_id"])

        # Say what actually happened. A ghost document -- an index entry whose file is
        # already gone -- has metadata removed and no quarantine to point at, and a message
        # that promised "your file is kept at ..." would be a lie about where the bytes are.
        kept = row["quarantine_path"] if row["present"] else ""
        destructive.audit(
            request,
            self.action,
            payload,
            outcome="done",
            detail=(
                f"media quarantined at {kept}"
                if kept
                else "metadata only: no media file was on disk"
            ),
        )
        if kept:
            messages.success(
                request,
                f"{row['title']} was removed from the archive. Its file is kept as {kept}, "
                "so a restore is possible; space comes back only on purge.",
            )
        else:
            messages.warning(
                request,
                f"{row['title']} was removed from the archive. No media file was on disk, "
                "so only its index entry, subtitles and comments were deleted.",
            )
        if row["channel_id"]:
            return redirect("ui:channel", channel_id=row["channel_id"])
        return redirect("ui:queue")

    def confirmed_effect(self, request, video_id: str) -> None:
        gate.delete_effect(video_id)
