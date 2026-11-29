"""The maintenance screen: three actions, each explained before it is pressed.

Every action here is additive by construction -- see `ui.src.maintenance` for what each
one actually does and why none of them can delete, move or overwrite anything in the
archive. This file holds the part the HTTP request touches:

* the page (`GET`) is a preview: for each action, what it will do, what it costs, and --
  for the backup -- the exact destination path a new pack would get. Nothing on this page
  changes anything, and it renders even when redis or the import folder cannot be read,
  with the reason named instead of a blank panel.
* each action is a `POST` of its own route, staff-only. Before anything else, the view
  asks `ui.src.seatbelt`: a read-only archive answers 503 with one sentence and no code
  below it runs, so a refusal cannot be half an action.
* every attempt is audited -- refused, failed and done alike -- through
  `ui.src.destructive.audit`, because an attempt that did not happen is still evidence
  about a person, a script or a stale tab.

The POSTs answer with a redirect back to this page and one message stating exactly what
was produced: the count of videos the import job was created for, the number of documents
queued for re-sync, or the path the backup pack was written to. A failure says so and
says that nothing changed; it is never a silent no-op.
"""

from __future__ import annotations

import logging

from django.contrib import messages
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from ui.src import destructive, maintenance, seatbelt
from ui.views import ShellView

logger = logging.getLogger(__name__)


class MaintenanceView(ShellView):
    """The maintenance page: what each action does, counted before it runs."""

    def get(self, request):
        return render(
            request,
            "ui/settings/actions/page.html",
            {
                "imports": maintenance.imports_preview(),
                "resync": maintenance.resync_preview(),
                "backup": maintenance.backup_preview(),
            },
        )


class _ActionView(ShellView):
    """One maintenance action: staff-only, POST-only, seatbelt first, audited always.

    Subclasses set `action` (the name the audit records) and `run` (the additive work,
    which returns the facts the success sentence is built from). Nothing here deletes,
    moves or overwrites; if `run` cannot be made additive, it does not exist.
    """

    http_method_names = ["post", "options"]
    action = ""
    button = ""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can run maintenance actions"
            )
        return super().dispatch(request, *args, **kwargs)

    def run(self) -> dict:
        """The additive effect. Overridden per action."""
        raise NotImplementedError

    def _sentence(self, result: dict) -> str:
        """What actually happened, in one honest sentence."""
        raise NotImplementedError

    def post(self, request):
        if seatbelt.read_only():
            # One audit line naming the flag, then the 503 sentence. No work runs.
            return seatbelt.refuse(request, self.action, {})

        try:
            result = self.run()
        except Exception as error:  # a failed run must be recorded, not raised
            destructive.audit(
                request, self.action, {}, outcome="failed", detail=str(error)
            )
            logger.warning(f"[ui] {self.action} failed: {error}")
            messages.error(
                request,
                f"The action was not completed: {error}. Nothing was changed; no file "
                "was deleted, moved or overwritten.",
            )
            return redirect("ui:settings_actions")

        sentence = self._sentence(result)
        destructive.audit(request, self.action, {}, outcome="done", detail=sentence)
        messages.success(request, sentence)
        return redirect("ui:settings_actions")


class ImportsActionView(_ActionView):
    """Create the import job for the import folder's current contents."""

    action = maintenance.ACTION_IMPORTS
    button = "Process the import folder"

    def run(self) -> dict:
        return maintenance.process_imports()

    def _sentence(self, result: dict) -> str:
        if not result.get("found"):
            return (
                f"The import folder at {result.get('folder')} holds no importable "
                "videos, so no job was created."
            )
        return (
            f"Found {result['found']} importable video(s) in {result['folder']} and "
            f"created 1 import job (task {result.get('queued') or 'queued'}). The "
            "worker will do the standard import; nothing was moved by this page."
        )


class ResyncActionView(_ActionView):
    """Queue every outdated document for a metadata re-read."""

    action = maintenance.ACTION_RESYNC
    button = "Re-sync metadata"

    def run(self) -> dict:
        return maintenance.resync_metadata()

    def _sentence(self, result: dict) -> str:
        if not result.get("total"):
            return (
                "Nothing needed re-syncing: every active document's metadata is newer "
                "than the interval, so no id was queued."
            )
        breakdown = ", ".join(
            f"{count} {name}(s)" for name, count in sorted(result["queued"].items())
        )
        return (
            f"Queued {result['total']} document(s) for metadata re-sync ({breakdown}), "
            "on top of the interval of "
            f"{result.get('interval_days')} days the re-sync task runs on. The refresh "
            "happens in the worker; no file on disk was touched."
        )


class BackupActionView(_ActionView):
    """Write one new timestamped backup pack."""

    action = maintenance.ACTION_BACKUP
    button = "Write a backup"

    def run(self) -> dict:
        return maintenance.write_backup()

    def _sentence(self, result: dict) -> str:
        return (
            f"Backup written to {result['path']}. It is a new file; nothing was "
            "overwritten, and nothing was deleted (a manual backup never triggers "
            "rotation)."
        )


#: The three POST views, in the order the page lists them.
ACTION_VIEWS = (
    ImportsActionView,
    ResyncActionView,
    BackupActionView,
)


def action_urls() -> dict:
    """(route name -> POST address) for the page's forms."""
    return {
        "ui:settings_imports": reverse("ui:settings_imports"),
        "ui:settings_resync": reverse("ui:settings_resync"),
        "ui:settings_backup": reverse("ui:settings_backup"),
    }
