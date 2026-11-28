"""The two floors, and the AND between them.

The archive sits on a volume that Elasticsearch turns read-only at 95 %. Free space
therefore has to be judged twice - in bytes and as a share of the volume - because "1 TB
free" is comfortable on a 10 TB pool and nothing on a 100 TB one. Getting the join wrong
in either direction is expensive: an OR lets the index hit read-only at 95 %, and a floor
applied to the wrong side (or read as a ceiling) stops downloads on a healthy disk.

``shutil.disk_usage`` is replaced at the module boundary, so nothing here needs a real
filesystem, and the clock is not involved at all.
"""

from collections import namedtuple

import pytest
from common.src import phy6_budget

TB = 1024**4
Usage = namedtuple("Usage", "total used free")


@pytest.fixture
def disk(monkeypatch):
    """set the media filesystem the module sees, and the two floors it judges against"""
    state = {"usage": Usage(total=10 * TB, used=9 * TB, free=1 * TB)}

    def install(free_tb, total_tb, min_free_tb="1.0", min_free_pct="3.0"):
        state["usage"] = Usage(
            total=int(total_tb * TB),
            used=int((total_tb - free_tb) * TB),
            free=int(free_tb * TB),
        )
        monkeypatch.setattr(phy6_budget, "media_usage", lambda: state["usage"])
        monkeypatch.setenv("PHY6_MIN_FREE_TB", min_free_tb)
        monkeypatch.setenv("PHY6_MIN_FREE_PCT", min_free_pct)
        return state["usage"]

    monkeypatch.delenv("PHY6_WARN_TB", raising=False)
    return install


class TestBothFloorsApply:
    def test_a_percentage_failure_refuses_even_when_the_byte_floor_passes(self, disk):
        """2 TB free on a 100 TB volume: twice the byte floor, and 2 % - the case that
        puts the index into read-only if the percentage is ignored"""
        disk(free_tb=2, total_tb=100, min_free_tb="1", min_free_pct="3")

        state = phy6_budget.budget_state()

        assert state["ok"] is False
        assert phy6_budget.can_download() is False

    def test_a_byte_failure_refuses_even_when_the_percentage_passes(self, disk):
        """0.5 TB free on a 10 TB volume is 5 %: the share looks fine, the archive has
        half a terabyte left"""
        disk(free_tb=0.5, total_tb=10, min_free_tb="1", min_free_pct="3")

        assert phy6_budget.can_download() is False

    def test_both_floors_met_allows_the_download(self, disk):
        disk(free_tb=5, total_tb=100, min_free_tb="1", min_free_pct="3")

        state = phy6_budget.budget_state()

        assert state["ok"] is True
        assert phy6_budget.can_download() is True

    def test_sitting_exactly_on_both_floors_allows_the_download(self, disk):
        """the floor is the last permitted state, not the first refused one"""
        disk(free_tb=3, total_tb=100, min_free_tb="3", min_free_pct="3")

        assert phy6_budget.can_download() is True

    def test_a_warning_is_still_a_download(self, disk, monkeypatch):
        disk(free_tb=1.2, total_tb=10, min_free_tb="1", min_free_pct="3")
        monkeypatch.setenv("PHY6_WARN_TB", "1.5")

        assert phy6_budget.can_download("queue") is True


class TestTheReportedNumbers:
    def test_the_snapshot_agrees_with_the_decision(self, disk):
        disk(free_tb=2, total_tb=100, min_free_tb="1", min_free_pct="3")

        state = phy6_budget.budget_state()

        assert state["free_tb"] == 2.0
        assert state["total_tb"] == 100.0
        assert state["free_pct"] == 2.0
        assert state["min_free_tb"] == 1.0
        assert state["min_free_pct"] == 3.0

    def test_a_volume_of_unknown_size_is_not_read_as_empty(self, disk):
        """total == 0 would be a division by zero, and 100 % free is not a decision"""
        disk(free_tb=0, total_tb=0)

        state = phy6_budget.budget_state()

        assert state["free_pct"] == 0.0
        assert state["ok"] is False


class TestEnvironmentFloors:
    @pytest.mark.parametrize("raw", ["", None, "half a terabyte", "1,5"])
    def test_an_unparsable_floor_falls_back_to_the_default(self, monkeypatch, raw):
        """a typo in .env must not read as '0 TB floor' and let a full disk run"""
        if raw is None:
            monkeypatch.delenv("PHY6_MIN_FREE_TB", raising=False)
        else:
            monkeypatch.setenv("PHY6_MIN_FREE_TB", raw)

        assert phy6_budget.min_free_bytes() == 1 * TB

    @pytest.mark.parametrize("raw", ["", "three"])
    def test_an_unparsable_percentage_falls_back_to_the_default(self, monkeypatch, raw):
        monkeypatch.setenv("PHY6_MIN_FREE_PCT", raw)

        assert phy6_budget.min_free_percent() == 3.0

    def test_a_configured_floor_is_honoured(self, monkeypatch):
        monkeypatch.setenv("PHY6_MIN_FREE_TB", "2.5")
        monkeypatch.setenv("PHY6_MIN_FREE_PCT", "7")

        assert phy6_budget.min_free_bytes() == int(2.5 * TB)
        assert phy6_budget.min_free_percent() == 7.0


class TestAnUnreadableDisk:
    def test_an_unreadable_filesystem_raises_rather_than_permitting(self, monkeypatch):
        """an unmounted or unreadable media root is a worse reason to proceed than a
        full one, so the failure has to reach the caller"""

        def refuse():
            raise PermissionError("media root is not readable")

        monkeypatch.setattr(phy6_budget, "media_usage", refuse)

        with pytest.raises(PermissionError):
            phy6_budget.can_download()
