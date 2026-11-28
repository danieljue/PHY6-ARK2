"""Authenticate requests forwarded by a reverse proxy that already authenticated them.

The proxy is the only thing that is supposed to set the username header, but the
application cannot tell a header the proxy set from one any client can type. Trust is
therefore an explicit list of source addresses the operator names, and the mode fails
closed: an empty list refuses every proxied login instead of believing whoever connects.
Turning the mode on is not the same decision as deciding who may use it.
"""

import ipaddress
import logging

from common.src.env_settings import env_flag
from django.conf import settings
from django.contrib.auth.backends import RemoteUserBackend as DjangoRemoteUserBackend
from django.contrib.auth.middleware import PersistentRemoteUserMiddleware

logger = logging.getLogger(__name__)

# The header name lives in config/fwd_auth_settings.py, which is only loaded when
# the auth proxy is enabled. Reading it with a default keeps this module
# importable on its own, so importing it cannot fail on a missing setting.
DEFAULT_HEADER = "HTTP_REMOTE_USER"

# Comma separated addresses or CIDRs. Deliberately empty: see module docstring.
DEFAULT_TRUSTED = ""


def parse_trusted_proxies(raw: str | None) -> tuple:
    """Parse a comma separated address/CIDR list into networks.

    An entry that does not parse is dropped with an error: a typo must narrow the
    list of who is believed, never widen it to "everyone".
    """
    networks = []
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            logger.error(
                "TA_AUTH_PROXY_TRUSTED entry %r is not an address or CIDR, ignoring it",
                entry,
            )
    return tuple(networks)


def get_trusted_proxies() -> tuple:
    """Read the trust list from settings, which reads it from the environment."""
    return parse_trusted_proxies(
        getattr(settings, "TA_AUTH_PROXY_TRUSTED", DEFAULT_TRUSTED)
    )


def address_is_trusted(remote_addr: str | None, networks: tuple) -> bool:
    """Is this socket peer one of the named proxies?

    Only a bare address is accepted. A hostname, a port suffix or a forwarded-for
    chain is not a peer address, so it is not trusted.
    """
    try:
        address = ipaddress.ip_address((remote_addr or "").strip())
    except ValueError:
        return False
    return any(address in network for network in networks)


def create_unknown_user_enabled() -> bool:
    """May a username from the header provision an account?

    Off unless an operator asks for it: an unknown header value must not mint a
    real account as a side effect of a login attempt.
    """
    return env_flag("TA_AUTH_PROXY_CREATE_UNKNOWN_USER", default=False)


class TrustedProxyRemoteUserBackend(DjangoRemoteUserBackend):
    """RemoteUserBackend that does not provision accounts unless told to."""

    @property
    def create_unknown_user(self):
        # A property, not a class attribute, so the environment is consulted when
        # the backend is used rather than once at import time.
        return create_unknown_user_enabled()


class HttpRemoteUserMiddleware(PersistentRemoteUserMiddleware):
    """Authenticate from a username header set by a forwarding SSO proxy."""

    header = getattr(settings, "TA_AUTH_PROXY_USERNAME_HEADER", DEFAULT_HEADER)

    def __init__(self, get_response):
        super().__init__(get_response)
        self.trusted_proxies = get_trusted_proxies()
        self.warned_untrusted_source = False
        if not self.trusted_proxies:
            logger.error(
                "auth proxy mode is enabled but TA_AUTH_PROXY_TRUSTED is empty: "
                "refusing every proxied login until the trusted proxy address is set"
            )

    def source_is_trusted(self, request) -> bool:
        """Judge the socket peer, never X-Forwarded-For.

        X-Forwarded-For is client supplied, so honouring it would let any caller
        claim to be the proxy and hand itself a username.
        """
        return address_is_trusted(request.META.get("REMOTE_ADDR"), self.trusted_proxies)

    def process_request(self, request):
        if not self.trusted_proxies:
            # The error was logged once at startup; every request is refused.
            return None
        if not self.source_is_trusted(request):
            if not self.warned_untrusted_source:
                logger.warning(
                    "refusing an auth proxy header from an untrusted source address"
                )
                self.warned_untrusted_source = True
            return None
        return super().process_request(request)

    async def aprocess_request(self, request):
        # Mirrors process_request for the async stack; without it Django 6 warns
        # that a process_request-only subclass cannot serve async requests.
        if not self.trusted_proxies or not self.source_is_trusted(request):
            return None
        return await super().aprocess_request(request)
