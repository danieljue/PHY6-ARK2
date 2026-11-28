"""The automatic-download switch.

Two properties matter, and they fail in opposite directions. A switch that is written
but never consulted is worse than no switch: the operator turns downloading off, the
scheduler keeps starting runs, and nothing anywhere says why. A switch that gates a
person's own Start click is the other failure -- the queue looks broken from the UI's
side while the flag is doing exactly what it was told.
"""

from types import SimpleNamespace

import pytest
from appsettings.src.config import AppConfig
from download.src import auto
from task import tasks as tasks_module


def _config(monkeypatch, payload):
    class FakeConfig:
        def __init__(self):
            self.config = payload

    monkeypatch.setattr(auto, "AppConfig", FakeConfig)


# --- reading the switch ------------------------------------------------------------------


def test_a_config_from_before_the_key_existed_reads_as_enabled(monkeypatch):
    """Configs saved by older versions have no `auto_download`. Absence must not mean
    "off": the archive would stop downloading on upgrade with nobody having asked."""
    _config(monkeypatch, {"downloads": {"sleep_interval": 10}})

    assert auto.auto_download_enabled() is True


def test_the_switch_is_read_from_the_downloads_group(monkeypatch):
    _config(monkeypatch, {"downloads": {"auto_download": False}})

    assert auto.auto_download_enabled() is False


def test_an_unreadable_config_does_not_stop_downloading(monkeypatch):
    """Fail-open on a pause switch. A wrong "off" is a queue that silently stops, which
    is the failure this archive has already spent effort learning to see."""

    class Broken:
        def __init__(self):
            raise ValueError("no config found at ta_config/_doc/appsettings")

    monkeypatch.setattr(auto, "AppConfig", Broken)

    assert auto.auto_download_enabled() is True


def test_a_null_value_counts_as_unset(monkeypatch):
    _config(monkeypatch, {"downloads": {"auto_download": None}})

    assert auto.auto_download_enabled() is True


def test_the_default_is_present_in_the_config_blob(monkeypatch):
    """The key has to exist in CONFIG_DEFAULTS, or GET /api/appsettings/ never carries
    it and a fresh install has no value to round-trip."""
    assert AppConfig.CONFIG_DEFAULTS["downloads"]["auto_download"] is True


# --- consulting it ----------------------------------------------------------------------


def test_a_gated_run_returns_before_it_creates_a_record(monkeypatch):
    """A beat that is refused must leave no trace that reads like work in progress: a
    PENDING record with no heartbeat is exactly what wedged this queue before."""
    monkeypatch.setattr(tasks_module, "auto_download_enabled", lambda: False)

    inited = []
    monkeypatch.setattr(
        tasks_module.TaskManager, "init", lambda self, task: inited.append(task)
    )

    result = tasks_module.download_pending.run(SimpleNamespace(name="download_pending"))

    assert result == "skipped: automatic downloads are off"
    assert inited == []


def test_force_reaches_past_the_gate(monkeypatch):
    """A person starting a run is always allowed. Proven by letting a sentinel raise
    from the next call the task makes after the guard."""

    class Stop(Exception):
        pass

    class FakeManager:
        def is_pending(self, task):
            raise Stop

    monkeypatch.setattr(tasks_module, "auto_download_enabled", lambda: False)
    monkeypatch.setattr(tasks_module, "TaskManager", FakeManager)

    with pytest.raises(Stop):
        tasks_module.download_pending.run(
            SimpleNamespace(name="download_pending"), force=True
        )


def test_an_enabled_switch_lets_an_automatic_run_through(monkeypatch):
    class Stop(Exception):
        pass

    class FakeManager:
        def is_pending(self, task):
            raise Stop

    monkeypatch.setattr(tasks_module, "auto_download_enabled", lambda: True)
    monkeypatch.setattr(tasks_module, "TaskManager", FakeManager)

    with pytest.raises(Stop):
        tasks_module.download_pending.run(SimpleNamespace(name="download_pending"))
