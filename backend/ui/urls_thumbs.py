"""`GET /v2/thumb/...` -- the archive's poster cache, read-only.

Mounted from `ui/urls.py` at `thumb/` (the integrator's one-line include). No
`app_name`: the routes live in the shell's `ui` namespace, like `urls_logs` and every
other one-screen module.

Both routes are GET-only and read one file. The route names are a closed set --
`ui/src/policy.py` refuses a non-safe method on a route it has not been told about.
"""

from django.urls import re_path
from ui.views_thumbs import ChannelThumbView, ThumbView

urlpatterns: list = [
    # Regex routes, not `<str:...>` converters, for two reasons. A converter's `[^/]+`
    # is greedy, so `dQw4w9WgXcQ.jpg` swallows the extension and the route never
    # matches; and these expressions keep a traversal id (`../x`, no dots or slashes in
    # the alphabet) from ever mounting. The video id's alphabet and the artwork kind's
    # allow-list are enforced in `ui.src.thumbs` -- an unknown kind reaches the view so
    # the 404 can name it, which a route-level refusal could not.
    re_path(
        r"^(?P<video_id>[A-Za-z0-9_-]{1,32})\.jpg$",
        ThumbView.as_view(),
        name="thumb",
    ),
    re_path(
        r"^channel/(?P<channel_id>UC[A-Za-z0-9_-]{20,24})"
        r"_(?P<kind>[A-Za-z0-9_-]{1,32})\.jpg$",
        ChannelThumbView.as_view(),
        name="channel_thumb",
    ),
]
