"""
functionality:
- base class to make all calls to yt-dlp
- handle yt-dlp errors
"""

import logging
from datetime import datetime
from http import cookiejar
from io import StringIO
from os import path

import yt_dlp
from appsettings.src.config import AppConfig
from common.src.env_settings import EnvironmentSettings
from common.src.helper import deep_merge, rand_sleep
from common.src.ta_redis import RedisArchivist
from django.conf import settings
from yt_dlp.networking.exceptions import RequestError

logger = logging.getLogger(__name__)

#: The pause between subtitle fetches, in seconds. This is the default when the
#: configured value is unset or unreadable; anything the operator saved between 0
#: and 30 wins.
SLEEP_SUBTITLES_DEFAULT = 3
SLEEP_SUBTITLES_MAX = 30


def sleep_subtitles(value) -> int:
    """The configured pause between subtitle fetches, as an int clamped to 0..30.

    Unset or unreadable falls back to the default. A coercion away from the stored
    value is logged, so an operator can tell that what runs is not what was saved.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return SLEEP_SUBTITLES_DEFAULT
    try:
        number = int(value)
    except (TypeError, ValueError):
        logger.warning(
            f"sleep_subtitles: '{value}' is not a whole number; using "
            f"{SLEEP_SUBTITLES_DEFAULT} seconds."
        )
        return SLEEP_SUBTITLES_DEFAULT
    clamped = min(SLEEP_SUBTITLES_MAX, max(0, number))
    if clamped != number:
        logger.warning(
            f"sleep_subtitles: {number} is outside 0..{SLEEP_SUBTITLES_MAX}; "
            f"using {clamped} seconds."
        )
    return clamped


class YtWrap:
    """wrap calls to yt"""

    BOT_MESSAGES = [
        "not a bot",
    ]
    BOT_ERROR_LOG = "YouTube bot detection, abort!"

    OBS_BASE = {
        "default_search": "ytsearch",
        "quiet": True,
        "socket_timeout": 10,
        "extractor_retries": 3,
        "retries": 10,
        # PHY6: one video is a dozen requests (format list, video stream, audio stream,
        # subtitle, comment pages, thumbnails) and yt-dlp fires them as fast as the
        # network allows. Two seconds between them changes the download by well under a
        # minute and turns a machine burst into something that looks like a slow line.
        # These are the stock yt-dlp knobs, not a fork invention. The pause is the
        # default; build_obs() overrides it with the configured downloads.
        # sleep_subtitles, clamped to 0..30.
        "sleep_requests": 2,
        "sleep_subtitles": SLEEP_SUBTITLES_DEFAULT,
        "cachedir": path.abspath(path.join(EnvironmentSettings.CACHE_DIR, "ytdlp")),
        "plugin_dirs": [],
    }

    def __init__(self, obs_request, config=False):
        self.obs_request = obs_request
        self.config = config
        self.build_obs()

    def build_obs(self):
        """build yt-dlp obs"""
        self.obs = self.OBS_BASE.copy()
        # A pause only: the configured value replaces the default, and a caller may
        # still win with an explicit sleep_subtitles in the request dict.
        downloads = (self.config if isinstance(self.config, dict) else {}).get(
            "downloads"
        ) or {}
        self.obs["sleep_subtitles"] = sleep_subtitles(downloads.get("sleep_subtitles"))
        deep_merge(self.obs, self.obs_request)
        if self.config:
            self._add_cookie()
            self._add_potoken_url()

        if getattr(settings, "DEBUG", False):
            del self.obs["quiet"]
            logger.info(self.obs)

    def _add_cookie(self):
        """add cookie if enabled"""
        if self.config["downloads"]["cookie_import"]:
            cookie_io = CookieHandler(self.config).get()
        else:
            cookie_io = CookieHandler(self.config).get("cookie_temp")

        self.obs["cookiefile"] = cookie_io

    def _add_potoken_url(self):
        """add bgutils token url"""
        if pot_provider_url := self.config["downloads"].get("pot_provider_url"):
            deep_merge(
                self.obs,
                {
                    "extractor_args": {
                        "youtubepot-bgutilhttp": {"base_url": [pot_provider_url]}
                    }
                },
            )
            return

        # from fork: https://github.com/bbilly1/bgutil-ytdlp-pot-provider
        deep_merge(
            self.obs,
            {"extractor_args": {"youtubepot-bgutilhttp": {"disable": ["True"]}}},
        )

    def download(self, url):
        """make download request, returning (ok, yt-dlp info dict or error)"""
        self.obs.update({"check_formats": "selected"})
        with yt_dlp.YoutubeDL(self.obs) as ydl:
            try:
                # extract_info(download=True) is what ydl.download() does
                # internally, but it also hands back the metadata it already
                # paid for, so the caller does not have to request the same
                # video from YouTube a second time.
                info = ydl.extract_info(url, download=True)
            except yt_dlp.utils.DownloadError as err:
                logger.error(f"{url}: failed to download with message {err}")
                if "Temporary failure in name resolution" in str(err):
                    raise ConnectionError("lost the internet, abort!") from err
                if any(m in str(err) for m in self.BOT_MESSAGES):
                    logger.error(self.BOT_ERROR_LOG)
                    rand_sleep(self.config)
                    raise ConnectionError(self.BOT_ERROR_LOG) from err

                return False, str(err)

        self._validate_cookie()

        return True, info

    def fetch_text(self, url: str) -> tuple[str | None, str | None]:
        """fetch a URL as UTF-8 text in memory, returning text and error"""
        try:
            with yt_dlp.YoutubeDL(self.obs) as ydl:
                with ydl.urlopen(url) as response:
                    text = response.read().decode("utf-8")
        except (
            RequestError,
            cookiejar.LoadError,
            yt_dlp.utils.DownloadError,
            UnicodeDecodeError,
        ) as err:
            logger.warning(f"{url}: failed to fetch text: {err}")
            return None, str(err)

        self._validate_cookie()

        return text, None

    def extract(self, url) -> tuple[dict | None, str | None]:
        """
        make extract request
        returns response, error
        """
        with yt_dlp.YoutubeDL(self.obs) as ydl:
            try:
                response = ydl.extract_info(url)
            except cookiejar.LoadError as err:
                logger.warning(f"cookie file is invalid: {err}")
                return None, str(err)
            except yt_dlp.utils.ExtractorError as err:
                logger.warning(f"{url}: failed to extract: {err}, continue...")
                return None, str(err)
            except yt_dlp.utils.DownloadError as err:
                if "This channel does not have a" in str(err):
                    return None, None

                logger.error(f"{url}: failed to get info from youtube: {err}")
                if "Temporary failure in name resolution" in str(err):
                    raise ConnectionError("lost the internet, abort!") from err
                if any(m in str(err) for m in self.BOT_MESSAGES):
                    logger.error(self.BOT_ERROR_LOG)
                    rand_sleep(self.config)
                    raise ConnectionError(self.BOT_ERROR_LOG) from err

                return None, str(err)

        self._validate_cookie()

        return response, None

    def _validate_cookie(self):
        """check cookie and write it back for next use"""
        if not self.obs.get("cookiefile"):
            # empty in tests
            return

        self.obs["cookiefile"].seek(0)
        new_cookie = self.obs["cookiefile"].read().strip("\x00")

        if self.config["downloads"]["cookie_import"]:
            cookie_key = "cookie"
            expire = False
        else:
            cookie_key = "cookie_temp"
            expire = 60 * 30  # 30 min

        old_cookie = RedisArchivist().get_message_str(cookie_key)
        if new_cookie and old_cookie != new_cookie:
            logger.info(f"refreshed stored {cookie_key}")
            RedisArchivist().set_message(
                cookie_key, new_cookie, expire=expire, save=True
            )


class CookieHandler:
    """handle youtube cookie for yt-dlp"""

    COOKIE_EMPTY = "# Netscape HTTP Cookie File\n"

    def __init__(self, config):
        self.cookie_io = False
        self.config = config

    def get(self, message_str: str = "cookie"):
        """get cookie io stream"""
        cookie = RedisArchivist().get_message_str(message_str)
        self.cookie_io = StringIO(cookie or self.COOKIE_EMPTY)
        return self.cookie_io

    def set_cookie(self, cookie):
        """set cookie str and activate in config"""
        cookie_clean = cookie.strip("\x00")
        RedisArchivist().set_message("cookie", cookie_clean, save=True)
        AppConfig().update_config({"downloads": {"cookie_import": True}})
        self.config["downloads"]["cookie_import"] = True
        logger.info("[cookie]: activated and stored in Redis")

    @staticmethod
    def revoke():
        """revoke cookie"""
        RedisArchivist().del_message("cookie")
        RedisArchivist().del_message("cookie:valid")
        AppConfig().update_config({"downloads": {"cookie_import": False}})
        logger.info("[cookie]: revoked")

    def validate(self) -> bool:
        """validate cookie using the liked videos playlist"""
        validation = RedisArchivist().get_message_dict("cookie:valid")
        if validation:
            logger.info("[cookie]: used cached cookie validation")
            return True

        logger.info("[cookie] validating cookie")
        obs_request = {
            "skip_download": True,
            "extract_flat": True,
        }
        validator = YtWrap(obs_request, self.config)
        response, error = validator.extract("LL")
        self.store_validation(bool(response))

        # update in redis to avoid expiring
        modified = validator.obs["cookiefile"].getvalue().strip("\x00")
        if modified:
            cookie_clean = modified.strip("\x00")
            RedisArchivist().set_message("cookie", cookie_clean)

        if not response:
            mess_dict = {
                "status": "message:download",
                "level": "error",
                "title": "Cookie validation failed, exiting...",
                "message": error,
            }
            RedisArchivist().set_message("message:download", mess_dict, expire=4)
            logger.warning("[cookie]: validation failed, exiting...")

        logger.info(f"[cookie]: validation success: {bool(response)}")
        return bool(response)

    @staticmethod
    def store_validation(response):
        """remember last validation"""
        now = datetime.now()
        message = {
            "status": response,
            "validated": int(now.timestamp()),
            "validated_str": now.strftime("%Y-%m-%d %H:%M"),
        }
        RedisArchivist().set_message("cookie:valid", message, expire=3600)
