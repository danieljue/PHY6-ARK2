"""The auth proxy mode must know which peer it believes, and refuse otherwise.

The header that carries the username is an ordinary request header: any client can
set it. Only the source address distinguishes the proxy from a caller, so these
tests pin that the mode is deny-by-default and that X-Forwarded-For cannot buy trust.
"""

import logging

import pytest
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, override_settings
from user.models import Account
from user.src.remote_user_auth import (
    HttpRemoteUserMiddleware,
    TrustedProxyRemoteUserBackend,
    address_is_trusted,
    create_unknown_user_enabled,
    parse_trusted_proxies,
)

# TEST-NET-1 addresses: documentation ranges, never a real deployment's address.
TRUSTED = "192.0.2.10"
UNTRUSTED = "198.51.100.7"


@pytest.fixture(autouse=True)
def use_the_trusted_proxy_backend(settings):
    """The mode's own backend is what settings installs when it is enabled."""
    settings.AUTHENTICATION_BACKENDS = (
        "user.src.remote_user_auth.TrustedProxyRemoteUserBackend",
    )


def make_middleware(trusted: str) -> HttpRemoteUserMiddleware:
    """Build the middleware with a given trust list, as settings would supply it."""
    with override_settings(TA_AUTH_PROXY_TRUSTED=trusted):
        return HttpRemoteUserMiddleware(lambda request: None)


def make_request(remote_addr: str, username=None, forwarded_for=None):
    """A request that has been through session and authentication middleware."""
    meta = {"REMOTE_ADDR": remote_addr}
    if username is not None:
        meta["HTTP_REMOTE_USER"] = username
    if forwarded_for is not None:
        meta["HTTP_X_FORWARDED_FOR"] = forwarded_for
    request = RequestFactory().get("/", **meta)
    SessionMiddleware(lambda request: None).process_request(request)
    AuthenticationMiddleware(lambda request: None).process_request(request)
    return request


@pytest.mark.django_db
def test_a_header_from_the_named_proxy_authenticates():
    Account.objects.create_user("somebody", "a-password")
    middleware = make_middleware(TRUSTED)
    request = make_request(TRUSTED, username="somebody")

    middleware.process_request(request)

    assert request.user.is_authenticated
    assert request.user.get_username() == "somebody"


@pytest.mark.django_db
def test_a_header_from_another_address_is_ignored(caplog):
    Account.objects.create_user("somebody", "a-password")
    middleware = make_middleware(TRUSTED)
    request = make_request(UNTRUSTED, username="somebody")

    with caplog.at_level(logging.WARNING):
        middleware.process_request(request)

    assert not request.user.is_authenticated
    assert "untrusted source address" in caplog.text


@pytest.mark.django_db
def test_an_empty_trust_list_refuses_every_login(caplog):
    Account.objects.create_user("somebody", "a-password")
    with caplog.at_level(logging.ERROR):
        middleware = make_middleware("")

    assert "TA_AUTH_PROXY_TRUSTED is empty" in caplog.text

    # Even a locally originating request is not believed without being named.
    request = make_request("127.0.0.1", username="somebody")
    middleware.process_request(request)

    assert not request.user.is_authenticated


@pytest.mark.django_db
def test_a_forwarded_for_header_does_not_grant_trust():
    Account.objects.create_user("somebody", "a-password")
    middleware = make_middleware(TRUSTED)
    request = make_request(UNTRUSTED, username="somebody", forwarded_for=TRUSTED)

    middleware.process_request(request)

    assert not request.user.is_authenticated


def test_a_cidr_entry_covers_its_range():
    networks = parse_trusted_proxies("192.0.2.0/24")

    assert address_is_trusted("192.0.2.10", networks)
    assert not address_is_trusted("198.51.100.7", networks)


def test_an_unparsable_entry_narrows_instead_of_widening(caplog):
    with caplog.at_level(logging.ERROR):
        networks = parse_trusted_proxies("not-an-address, 192.0.2.10")

    assert len(networks) == 1
    assert "not an address or CIDR" in caplog.text


@pytest.mark.parametrize("remote_addr", ["", "localhost", "192.0.2.10:443", None])
def test_only_a_bare_address_is_trusted(remote_addr):
    networks = parse_trusted_proxies(TRUSTED)

    assert not address_is_trusted(remote_addr, networks)


@pytest.mark.django_db
def test_an_unknown_header_value_does_not_provision_an_account(monkeypatch):
    monkeypatch.delenv("TA_AUTH_PROXY_CREATE_UNKNOWN_USER", raising=False)
    backend = TrustedProxyRemoteUserBackend()

    assert backend.create_unknown_user is False
    assert backend.authenticate(None, remote_user="a-stranger") is None
    assert not Account.objects.filter(name="a-stranger").exists()


@pytest.mark.django_db
def test_provisioning_needs_an_explicit_opt_in(monkeypatch):
    monkeypatch.setenv("TA_AUTH_PROXY_CREATE_UNKNOWN_USER", "1")

    assert create_unknown_user_enabled() is True
    assert TrustedProxyRemoteUserBackend().create_unknown_user is True


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", ""])
def test_provisioning_reads_a_switch_written_as_off_as_off(monkeypatch, raw):
    monkeypatch.setenv("TA_AUTH_PROXY_CREATE_UNKNOWN_USER", raw)

    assert TrustedProxyRemoteUserBackend().create_unknown_user is False
