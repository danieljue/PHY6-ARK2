from os import environ

TA_AUTH_PROXY_USERNAME_HEADER = (
    environ.get("TA_AUTH_PROXY_USERNAME_HEADER") or "HTTP_REMOTE_USER"
)
TA_AUTH_PROXY_LOGOUT_URL = environ.get("TA_AUTH_PROXY_LOGOUT_URL")

# Which address(es) the username header may come from: comma separated IPs or CIDRs,
# e.g. "a trusted proxy address". Empty is the default and means the mode refuses
# every proxied login -- a header is only as trustworthy as the peer that sent it.
# The matching switch TA_AUTH_PROXY_CREATE_UNKNOWN_USER (default off) additionally
# allows an unknown header value to provision an account; see
# user/src/remote_user_auth.py for both.
TA_AUTH_PROXY_TRUSTED = environ.get("TA_AUTH_PROXY_TRUSTED") or ""
