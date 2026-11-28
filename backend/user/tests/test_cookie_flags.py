"""Cookie/TLS hardening is opt-in, and the default must keep plain HTTP working.

The in-tree deployment is served over HTTP, and remember-me sessions last a year. If
Secure cookies were baked in, the deployment that exists would stop accepting logins;
if they are switched off when TLS is used, a year-long session rides a dropped cookie.
So the defaults are asserted here, not assumed.
"""

from config.settings import https_cookie_settings, https_cookie_settings_from_env
from django.conf import settings

DEFAULT_COOKIE_SETTINGS = {
    "SECURE_PROXY_SSL_HEADER": None,
    "SESSION_COOKIE_SECURE": False,
    "CSRF_COOKIE_SECURE": False,
    "SESSION_COOKIE_HTTPONLY": True,
    "SESSION_COOKIE_SAMESITE": "Lax",
    "CSRF_COOKIE_SAMESITE": "Lax",
    "SECURE_REFERRER_POLICY": "same-origin",
}


def test_the_running_deployment_stays_plain_http_by_default():
    assert settings.SESSION_COOKIE_SECURE is False
    assert settings.CSRF_COOKIE_SECURE is False
    assert settings.SECURE_PROXY_SSL_HEADER is None
    assert settings.SESSION_COOKIE_HTTPONLY is True
    assert settings.SESSION_COOKIE_SAMESITE == "Lax"
    assert settings.CSRF_COOKIE_SAMESITE == "Lax"


def test_the_off_branch_is_the_documented_default():
    assert https_cookie_settings(False) == DEFAULT_COOKIE_SETTINGS


def test_the_switch_turns_the_transport_flags_on():
    enabled = https_cookie_settings(True)

    assert enabled["SESSION_COOKIE_SECURE"] is True
    assert enabled["CSRF_COOKIE_SECURE"] is True
    assert enabled["SECURE_PROXY_SSL_HEADER"] == ("HTTP_X_FORWARDED_PROTO", "https")
    assert enabled["SESSION_COOKIE_HTTPONLY"] is True
    assert enabled["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert enabled["CSRF_COOKIE_SAMESITE"] == "Lax"
    assert enabled["SECURE_REFERRER_POLICY"] == "same-origin"


def test_the_switch_reads_off_as_off(monkeypatch):
    monkeypatch.setenv("TA_HTTPS", "0")

    assert https_cookie_settings_from_env() == DEFAULT_COOKIE_SETTINGS


def test_the_switch_reads_on_as_on(monkeypatch):
    monkeypatch.setenv("TA_HTTPS", "1")

    assert https_cookie_settings_from_env()["SESSION_COOKIE_SECURE"] is True
