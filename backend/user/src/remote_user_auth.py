from django.conf import settings
from django.contrib.auth.middleware import PersistentRemoteUserMiddleware

# The header name lives in config/fwd_auth_settings.py, which is only loaded when
# the auth proxy is enabled. Reading it with a default keeps this module
# importable on its own, so importing it cannot fail on a missing setting.
DEFAULT_HEADER = "HTTP_REMOTE_USER"


class HttpRemoteUserMiddleware(PersistentRemoteUserMiddleware):
    """Authenticate from a username header set by a forwarding SSO proxy."""

    header = getattr(settings, "TA_AUTH_PROXY_USERNAME_HEADER", DEFAULT_HEADER)
