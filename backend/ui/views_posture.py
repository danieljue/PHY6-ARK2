"""`GET /v2/posture/`: what the app can prove about its own exposure.

The page exists because an outside script can audit the host, but a future session
without shell access can only re-run what the app itself can measure. So every row is
measured at request time, in this process, and the page says once that it sees only the
inside of its own container -- not the host firewall, not the NAS, not the other
containers.

The probes live in `ui.src.posture` as pure functions; this module supplies the real
calls, one per probe, each importable and therefore each monkeypatchable in tests. The
two network probes are deliberately un-credentialled -- that is the measurement, not an
accident: redis is pinged over a URL with the credentials stripped out, and
Elasticsearch is asked once with no auth at all. Neither probe writes anything.

The secret row calls `os.environ.get('TA_SECRET_KEY')` but only its presence and its
length survive; the value is never rendered, and a test pins that.
"""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from django.http import HttpResponseForbidden
from django.shortcuts import render
from ui.src import posture
from ui.views import ShellView

TEMPLATE = "ui/posture/page.html"


def geteuid_now() -> int:
    """The uid of this process. A platform without the call raises -> unknown."""
    import os

    return os.geteuid()


def secret_from_environ(name: str = posture.SECRET_ENV_VAR) -> str | None:
    """`os.environ.get(name)`, for the probe. The value never leaves this module.

    Takes the variable name because the probe asks by name -- a zero-argument getter
    looked right and rendered the row as "unknown" on a container where the key was set.
    """
    import os

    return os.environ.get(name)


def redis_ping_without_credentials() -> bool:
    """One PING to the configured broker, over a URL with the credentials removed.

    The URL is rebuilt from its own scheme, host and port; any userinfo in it is
    dropped, because the question is whether the broker answers someone who presents
    nothing at all. Timeouts are explicit so a dead broker cannot stall the page.
    """
    import redis
    from common.src.env_settings import EnvironmentSettings

    parts = urlsplit(EnvironmentSettings.REDIS_CON)
    host = parts.hostname or "localhost"
    port = parts.port or 6379
    bare = urlunsplit((parts.scheme, f"{host}:{port}", parts.path or "/0", "", ""))
    conn = redis.from_url(
        bare,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
    )
    try:
        return bool(conn.ping())
    finally:
        conn.close()


def es_status_without_credentials() -> int:
    """One GET to the configured Elasticsearch URL, no auth, and the status code back."""
    import requests
    from common.src.env_settings import EnvironmentSettings

    response = requests.get(EnvironmentSettings.ES_URL, timeout=5)
    return response.status_code


def media_stat(path: str):
    """`os.stat` on the path the caller hands in.

    It takes the path rather than reading the setting itself: the probe measures the path it
    was given, so there is one answer to "which directory is this row about". A zero-argument
    version of this function is what made the row read "unknown" on a container where the
    directory was right there.
    """
    import os

    return os.stat(path)


def media_writable(path: str) -> bool:
    """`os.access(path, os.W_OK)`, the same permission test this process would pass."""
    import os

    return os.access(path, os.W_OK)


def media_path() -> str:
    """The configured media directory, as this process was told it."""
    from common.src.env_settings import EnvironmentSettings

    return EnvironmentSettings.MEDIA_DIR


def ytdlp_version_now() -> str:
    """The yt-dlp version the download path would use. ImportError means unknown."""
    from yt_dlp import version as ytdlp_version_module

    return ytdlp_version_module.__version__


class PostureView(ShellView):
    """The exposure screen. Staff only, GET only, no verb and no write of any kind."""

    http_method_names = ["get", "head", "options"]

    def dispatch(self, request, *args, **kwargs):
        # The same two lines the console draws: an anonymous visitor goes to the login
        # page, and a signed-in non-administrator is refused before any probe runs.
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can see the archive's posture"
            )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        path = media_path()
        measured = posture.rows(
            geteuid=geteuid_now,
            getenv=secret_from_environ,
            redis_ping=redis_ping_without_credentials,
            es_status=es_status_without_credentials,
            media_stat=media_stat,
            media_writable=media_writable,
            media_path=path,
            ytdlp_version=ytdlp_version_now,
        )
        context = {
            "rows": measured,
            "failures": [row for row in measured if row["outcome"] == posture.UNKNOWN],
        }
        return render(request, TEMPLATE, context)
