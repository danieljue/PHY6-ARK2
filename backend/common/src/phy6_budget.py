"""PHY6: disk budget guard for the media filesystem.

Why this exists
---------------
The archive lives on a ~95 %-full dataset and Elasticsearch flips **every** index to
read-only at its 95 % flood stage. A download run that eats the last few hundred GB
therefore does not just fail a video - it takes the stack down and needs manual
recovery (free space, then clear ``index.blocks.read_only_allow_delete``).

Policy (defence in depth - the host side has its own guard in
``deploy/ops/phy6-disk-guard.sh``):

  * ``download_pending`` refuses to start below the floor.
  * ``run_queue`` re-checks before every single video, so a long run stops cleanly
    instead of overshooting, and the queue is left untouched (never marked ignored).
  * Both a byte floor and a percentage floor apply, because "1 TB free" means very
    different things on a 10 TB pool and on a 100 TB pool.

Configuration is environment-only, so it can be changed in ``.env``/compose without
rebuilding the image:

  PHY6_MIN_FREE_TB    absolute floor in TB                (default 1.0)
  PHY6_MIN_FREE_PCT   percentage floor of the filesystem  (default 3.0)
  PHY6_WARN_TB        log a warning below this            (default 1.5)
"""

import logging

import os
import shutil

from common.src.env_settings import EnvironmentSettings

logger = logging.getLogger(__name__)

TB = 1024**4


def _float_env(name, default):
    """Read a float from the environment, falling back on anything unparseable."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.info(f"[budget] ignoring unparseable {name}={raw!r}, using {default}")
        return default


def min_free_bytes():
    """Absolute free-space floor in bytes."""
    return int(_float_env("PHY6_MIN_FREE_TB", 1.0) * TB)


def warn_free_bytes():
    """Free space below which we log a warning (but still run)."""
    return int(_float_env("PHY6_WARN_TB", 1.5) * TB)


def min_free_percent():
    """Percentage of the media filesystem that must stay free."""
    return _float_env("PHY6_MIN_FREE_PCT", 3.0)


def media_usage():
    """disk_usage of the media bind mount (/youtube inside the container)."""
    return shutil.disk_usage(EnvironmentSettings.MEDIA_DIR)


def budget_state():
    """Snapshot of the budget decision, for logs, the UI and the health endpoint."""
    usage = media_usage()
    free_tb = usage.free / TB
    total_tb = usage.total / TB
    free_pct = (100.0 * usage.free / usage.total) if usage.total else 0.0
    min_tb = min_free_bytes() / TB
    min_pct = min_free_percent()
    return {
        "ok": usage.free >= min_free_bytes() and free_pct >= min_pct,
        "free_tb": round(free_tb, 2),
        "total_tb": round(total_tb, 1),
        "free_pct": round(free_pct, 2),
        "min_free_tb": min_tb,
        "min_free_pct": min_pct,
        "warn_tb": round(warn_free_bytes() / TB, 2),
    }


def can_download(context="download"):
    """True if the archive may start (or continue) downloading.

    Returns False only when below the floor; a failed stat (permission, unmounted)
    raises rather than silently allowing downloads, because an unreadable disk is a
    worse reason to proceed than a full one.
    """
    state = budget_state()
    if not state["ok"]:
        logger.info(
            f"[budget] {context}: REFUSING - {state['free_tb']} TB free "
            f"({state['free_pct']}% of {state['total_tb']} TB), "
            f"floor {state['min_free_tb']} TB / {state['min_free_pct']}%"
        )
        return False
    if state["free_tb"] < state["warn_tb"]:
        logger.info(
            f"[budget] {context}: WARNING - {state['free_tb']} TB free, "
            f"floor {state['min_free_tb']} TB"
        )
    return True
