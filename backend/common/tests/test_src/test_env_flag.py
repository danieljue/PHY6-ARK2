"""Boolean switches must mean what the operator wrote.

``bool(os.environ.get("X"))`` is True for the string "0". Every DISABLE_* variable in
this app guards something (media auth, CORS), so a value that reads as "off" but
behaves as "on" is an open endpoint nobody asked for.
"""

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
