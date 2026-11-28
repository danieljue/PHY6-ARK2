"""An empty configured password must not become a working superuser credential.

Hashing "" produces a real, usable password hash. The startup check used to validate
the username in place of the password, so an empty TA_PASSWORD created a superuser
that anyone could log in as with an empty password. It must refuse instead.
"""

import logging

import pytest
from common.src.env_settings import EnvironmentSettings
from config.management.commands.ta_envcheck import Command
from django.core.management.base import CommandError
from user.models import Account


@pytest.mark.django_db
def test_the_manager_refuses_an_empty_password(caplog):
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ValueError, match="password value must be set"):
            Account.objects.create_superuser("somebody", "")

    assert "empty password" in caplog.text
    assert not Account.objects.filter(name="somebody").exists()


@pytest.mark.django_db
def test_the_manager_refuses_a_missing_username():
    with pytest.raises(ValueError, match="name value must be set"):
        Account.objects.create_user("", "a-password")


@pytest.mark.django_db
def test_startup_refuses_to_create_a_superuser_with_an_empty_password(
    monkeypatch, caplog
):
    monkeypatch.setattr(EnvironmentSettings, "TA_USERNAME", "somebody")
    monkeypatch.setattr(EnvironmentSettings, "TA_PASSWORD", "")

    with caplog.at_level(logging.ERROR):
        with pytest.raises(CommandError):
            Command()._create_superuser()

    assert "refusing to create the superuser" in caplog.text
    assert not Account.objects.filter(is_superuser=True).exists()


@pytest.mark.django_db
def test_startup_still_creates_the_superuser_when_a_password_is_set(monkeypatch):
    monkeypatch.setattr(EnvironmentSettings, "TA_USERNAME", "somebody")
    monkeypatch.setattr(EnvironmentSettings, "TA_PASSWORD", "a-password")

    Command()._create_superuser()

    assert Account.objects.get(name="somebody").is_superuser
