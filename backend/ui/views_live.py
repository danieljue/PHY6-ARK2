"""The queue's live progress read route: ``GET /v2/queue/live/``.

One JSON document: every video currently transferring, shaped by
``ui.src.live.active``. No Elasticsearch read -- the worker's Redis records are the
whole truth, and a page that polls every three seconds must not touch the index.
``Cache-Control: no-store`` because a cached heartbeat is a lie: the record is
measured in seconds and expires on its own.

GET only, so it is SAFE in the shell's route policy -- it changes nothing.
"""

from django.http import HttpResponseForbidden, JsonResponse
from ui.src import live
from ui.views import ShellView


class QueueLiveView(ShellView):
    """The queue page's poller target. Staff, JSON, no-store."""

    http_method_names = ["get", "head", "options"]

    def get(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden("only an administrator can read live progress")
        snapshot = live.active()
        response = JsonResponse(
            {
                "ok": snapshot["ok"],
                "now": snapshot["now"],
                "rows": [
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "channel": row["channel"],
                        "status": row["status"],
                        "phase": row["phase"],
                        "pct": row["pct"],
                        "speed_human": row["speed_human"],
                        "eta_human": row["eta_human"],
                        "frag": row["frag"],
                        "age": row["age"],
                        "href": row["href"],
                    }
                    for row in snapshot["rows"]
                ],
            }
        )
        response["Cache-Control"] = "no-store"
        return response
