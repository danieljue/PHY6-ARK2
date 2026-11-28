"""Boolean switches must mean what the operator wrote.

``bool(os.environ.get("X"))`` is True for the string "0". Every DISABLE_* variable in
this app guards something (media auth, CORS), so a value that reads as "off" but
behaves as "on" is an open endpoint nobody asked for.
"""

import importlib

import common.src.env_settings as env_settings
import pytest
from common.src.env_settings import env_flag


@pytest.mark.parametrize("raw", ["", "0", "false", "FALSE", "no", "off", " Off "])
def test_a_switch_written_as_off_is_off(monkeypatch, raw):
    monkeypatch.setenv("PHY6_TEST_FLAG", raw)
    assert env_flag("PHY6_TEST_FLAG") is False


@pytest.mark.parametrize("raw", ["1", "true", "yes", "on", "anything"])
def test_a_switch_written_as_on_is_on(monkeypatch, raw):
    monkeypatch.setenv("PHY6_TEST_FLAG", raw)
    assert env_flag("PHY6_TEST_FLAG") is True


def test_an_unset_switch_falls_back_to_the_default(monkeypatch):
    monkeypatch.delenv("PHY6_TEST_FLAG", raising=False)
    assert env_flag("PHY6_TEST_FLAG") is False
    assert env_flag("PHY6_TEST_FLAG", default=True) is True


def test_the_es_verification_switch_is_a_switch(monkeypatch):
    """ES_DISABLE_VERIFY_SSL=0 must keep certificate verification on."""
    monkeypatch.setenv("ES_DISABLE_VERIFY_SSL", "0")
    reloaded = importlib.reload(env_settings)
    assert reloaded.EnvironmentSettings.ES_DISABLE_VERIFY_SSL is False

    monkeypatch.setenv("ES_DISABLE_VERIFY_SSL", "1")
    reloaded = importlib.reload(env_settings)
    assert reloaded.EnvironmentSettings.ES_DISABLE_VERIFY_SSL is True

    # Leave the module as the rest of the suite found it.
    monkeypatch.delenv("ES_DISABLE_VERIFY_SSL")
    importlib.reload(env_settings)


def test_the_ldap_certificate_check_switch_is_a_switch(monkeypatch):
    """TA_LDAP_DISABLE_CERT_CHECK=0 must not disable certificate validation."""
    # The module builds an LDAPSearch at import time, so it needs a base and a
    # filter in the environment; these are placeholder values, not a real tree.
    monkeypatch.setenv("TA_LDAP_USER_BASE", "dc=example,dc=invalid")
    monkeypatch.setenv("TA_LDAP_USER_FILTER", "(objectClass=person)")
    ldap_settings = importlib.import_module("config.ldap_settings")

    monkeypatch.setenv("TA_LDAP_DISABLE_CERT_CHECK", "0")
    if hasattr(ldap_settings, "AUTH_LDAP_GLOBAL_OPTIONS"):
        del ldap_settings.AUTH_LDAP_GLOBAL_OPTIONS
    importlib.reload(ldap_settings)
    assert not hasattr(ldap_settings, "AUTH_LDAP_GLOBAL_OPTIONS")

    monkeypatch.setenv("TA_LDAP_DISABLE_CERT_CHECK", "1")
    importlib.reload(ldap_settings)
    assert ldap_settings.AUTH_LDAP_GLOBAL_OPTIONS

    del ldap_settings.AUTH_LDAP_GLOBAL_OPTIONS
    monkeypatch.delenv("TA_LDAP_DISABLE_CERT_CHECK")
