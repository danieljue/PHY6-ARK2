"""The automatic-download switch.

One flag answers one question: may the scheduler start a download run on its own?
Everything else about downloading stays manual. The switch is deliberately *not* a
scheduler setting, because there are three ways a run can start without a person:

  * the beat dispatch of ``download_pending`` every twenty minutes,
  * ``update_subscribed`` finding new videos with auto-start set,
  * ``extract_download`` adding an item that asked for auto-start.

Gating the crontab would only cover the first, and an operator who turned
"automatic" off would still find the queue draining because a subscription scan
noticed something. So the gate sits on the task, and every automatic caller inherits
it: the beat passes no argument, and only a direct request from a person (the
Start button, a script, the API) passes ``force=True``.

The value lives in AppConfig, next to the rest of the download settings, because both
tiers already read it and it survives a restart. Redis would be faster and would also
be lost on the next container replace, which is the wrong trade for a switch someone
flips and expects to stay flipped.
"""

import logging

from appsettings.src.config import AppConfig

logger = logging.getLogger(__name__)

KEY = "auto_download"
DEFAULT = True


def auto_download_enabled() -> bool:
    """May an automatic caller start a download run?

    A config saved before this key existed has no value for it, and an unreadable
    config is not a reason to stop the archive from downloading: both cases answer
    the default. Fail-open is the right default for a *pause* switch — the failure
    mode of a wrong "off" is a queue that silently stops, which is exactly the kind
    of silence this project keeps finding.
    """
    try:
        config = AppConfig().config or {}
    except (ValueError, KeyError, TypeError) as error:
        logger.warning(f"[download][auto] config unreadable, assuming enabled: {error}")
        return DEFAULT

    downloads = config.get("downloads") or {}
    value = downloads.get(KEY, DEFAULT)
    if value is None:
        return DEFAULT
    return bool(value)


def set_auto_download(enabled: bool) -> None:
    """Persist the switch. Raises if the config cannot be written."""
    AppConfig().update_config({"downloads": {KEY: bool(enabled)}})
