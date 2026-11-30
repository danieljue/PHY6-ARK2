"""
Functionality:
- read and write config
- load config variables into redis
"""

import logging
from random import randint
from time import sleep
from typing import Literal, TypedDict

import requests
from appsettings.src.snapshot import ElasticSnapshot
from common.src.es_connect import ElasticWrap
from common.src.ta_redis import RedisArchivist
from django.conf import settings

logger = logging.getLogger(__name__)


class SubscriptionsConfigType(TypedDict):
    """describes subscriptions config"""

    channel_size: int
    live_channel_size: int
    shorts_channel_size: int
    playlist_size: int
    auto_start: bool
    extract_flat: bool


class DownloadsConfigType(TypedDict):
    """describes downloads config"""

    limit_speed: int | None
    sleep_interval: int | None
    auto_download: bool
    # PHY6 pacing keys: present in CONFIG_DEFAULTS and in the serializer, so the type
    # has to carry them too -- a TypedDict that omits a real key rejects the literal
    # that defines it (Pyright reportAssignmentType) while the app works fine.
    sleep_requests: int | None
    sleep_subtitles: int | None
    pause_one_in: int | None
    videos_per_hour: int | None
    autodelete_days: int | None
    format: str | None
    format_sort: str | None
    add_metadata: bool
    subtitle: str | None
    subtitle_source: Literal["user", "auto"] | None
    subtitle_index: bool
    comment_max: str | None
    comment_sort: Literal["top", "new"] | None
    cookie_import: bool
    pot_provider_url: str | None
    throttledratelimit: int | None
    extractor_lang: str | None
    integrate_ryd: bool
    integrate_sponsorblock: bool
    dl_order: str | None


class ApplicationConfigType(TypedDict):
    """describes application config"""

    enable_snapshot: bool
    enable_cast: bool


class AppConfigType(TypedDict):
    """combined app config type"""

    subscriptions: SubscriptionsConfigType
    downloads: DownloadsConfigType
    application: ApplicationConfigType


class AppConfig:
    """handle application variables"""

    ES_PATH = "ta_config/_doc/appsettings"
    ES_UPDATE_PATH = "ta_config/_update/appsettings"
    CONFIG_DEFAULTS: AppConfigType = {
        "subscriptions": {
            "channel_size": 50,
            "live_channel_size": 50,
            "shorts_channel_size": 50,
            "playlist_size": 50,
            "auto_start": False,
            "extract_flat": False,
        },
        "downloads": {
            "dl_order": None,
            "limit_speed": None,
            # Owner's decision 2026-11-30: the three throughput numbers are doubled
            # (hourly ceiling 12 -> 24, a long pause on 1 video in 8 -> in 16, and the
            # inter-video sleep 10 s -> 5 s). Request-level spacing (sleep_requests,
            # sleep_subtitles) is deliberately NOT halved: those decide how hard a single
            # video looks, which is the fastest way to be read as a scraper. Reverting is a
            # settings edit, no deploy -- AppConfig.update_config, or the /v2/settings form.
            "sleep_interval": 5,
            # May the scheduler start a run by itself? A person starting one is always
            # allowed; this only governs the beat and the auto-start chains. See
            # download/src/auto.py.
            "auto_download": True,
            # PHY6 pacing. Spacing inside a video, an occasional human-length pause, and
            # a hard hourly ceiling: the three numbers that decide how this archive looks
            # from YouTube's side.
            "sleep_requests": 2,
            "sleep_subtitles": 3,
            "pause_one_in": 16,
            "videos_per_hour": 24,
            "autodelete_days": None,
            "format": None,
            "format_sort": None,
            "add_metadata": False,
            "subtitle": None,
            "subtitle_source": None,
            "subtitle_index": False,
            "comment_max": None,
            "comment_sort": "top",
            "cookie_import": False,
            "pot_provider_url": None,
            "throttledratelimit": None,
            "extractor_lang": None,
            "integrate_ryd": False,
            "integrate_sponsorblock": False,
        },
        "application": {
            "enable_snapshot": True,
            "enable_cast": False,
        },
    }

    def __init__(self):
        self.config = self.get_config()

    def get_config(self) -> AppConfigType:
        """get config from ES"""
        response, status_code = ElasticWrap(self.ES_PATH).get()
        if not status_code == 200:
            raise ValueError(f"no config found at {self.ES_PATH}")

        return response["_source"]

    def update_config(self, data: dict) -> AppConfigType:
        """update single config value"""
        new_config = self.config.copy()
        for key, value in data.items():
            if (
                isinstance(value, dict)
                and key in new_config
                and isinstance(new_config[key], dict)
            ):
                new_config[key].update(value)
            else:
                new_config[key] = value

        response, status_code = ElasticWrap(self.ES_PATH).post(new_config)
        if not status_code == 200:
            logger.info(response)

        self.config = new_config
        self.post_process_updated(data)

        return new_config

    def post_process_updated(self, data: dict) -> None:
        """apply hooks for some config keys"""
        snapshot_conf = data.get("application", {}).get("enable_snapshot")
        if snapshot_conf is True:
            ElasticSnapshot().setup()
        elif snapshot_conf is False:
            ElasticSnapshot().teardown()

    @staticmethod
    def _fail_message(message_line):
        """notify our failure"""
        key = "message:setting"
        message = {
            "status": key,
            "group": "setting:application",
            "level": "error",
            "title": "Cookie import failed",
            "messages": [message_line],
            "id": "0000",
        }
        RedisArchivist().set_message(key, message=message, expire=True)

    def sync_defaults(self):
        """sync defaults at startup, needs to be called with __new__"""
        return ElasticWrap(self.ES_PATH).post(self.CONFIG_DEFAULTS)

    def add_new_defaults(self) -> list[str]:
        """add new default config values to ES, called at startup"""
        updated = []
        for key, value in self.CONFIG_DEFAULTS.items():
            if key not in self.config:
                # complete new key
                self.update_config({key: value})
                updated.append(str({key: value}))
                continue

            for sub_key, sub_value in value.items():  # type: ignore
                if sub_key not in self.config[key]:
                    # new partial key
                    to_update = {key: {sub_key: sub_value}}
                    self.update_config(to_update)
                    updated.append(str(to_update))

        return updated

    def clear_old_keys(self) -> list[str]:
        """clear old unused keys"""
        cleared = []
        for key in list(self.config.keys()):
            if key not in self.CONFIG_DEFAULTS:
                # complete key removed
                value = self.config.pop(key)
                cleared.append(str({key: value}))
                continue

            expected_keys = set(self.CONFIG_DEFAULTS[key].keys())  # type: ignore
            is_keys = set(list(self.config[key].keys()))

            for to_delete in is_keys - expected_keys:
                self.config[key].pop(to_delete)
                cleared.append(f"{key}.{to_delete}")

        if not cleared:
            return []

        response, status_code = ElasticWrap(self.ES_PATH).post(self.config)
        if not status_code == 200:
            logger.info(response)

        return cleared


class ReleaseVersion:
    """compare local version with remote version"""

    REMOTE_URL = "https://www.tubearchivist.com/api/release/latest/"
    NEW_KEY = "versioncheck:new"

    def __init__(self) -> None:
        self.local_version: str = settings.TA_VERSION
        self.is_unstable: bool = settings.TA_VERSION.endswith("-unstable")
        self.remote_version: str = ""
        self.is_breaking: bool = False

    def check(self) -> None:
        """check version"""
        logger.info(f"[{self.local_version}]: look for updates")
        self.get_remote_version()
        new_version = self._has_update()
        if new_version:
            message = {
                "status": True,
                "version": new_version,
                "is_breaking": self.is_breaking,
            }
            RedisArchivist().set_message(self.NEW_KEY, message)
            logger.info(f"[{self.local_version}]: found new version {new_version}")

    def get_local_version(self) -> str:
        """read version from local"""
        return self.local_version

    def get_remote_version(self) -> None:
        """read version from remote

        The feed is upstream TubeArchivist's and this is a fork with its own number, so a
        local version ahead of the feed means "no update", not "ahead of upstream". An
        unreachable or unparsable feed is not an error either: it used to raise inside the
        celery task, turning a network blip into a failed job whose traceback named the JSON
        decoder instead of the feed.
        """
        sleep(randint(0, 60))
        try:
            response = requests.get(
                self.REMOTE_URL, timeout=20, headers=settings.TA_USERAGENT
            ).json()
            self.remote_version = response["release_version"]
            self.is_breaking = response["breaking_changes"]
        except (requests.RequestException, ValueError, KeyError, TypeError) as err:
            logger.info(
                f"[version] no usable release feed ({type(err).__name__}); "
                "skipping this check"
            )
            self.remote_version = ""
            self.is_breaking = False

    def _has_update(self) -> str | bool:
        """check if there is an update"""
        if not self.remote_version:
            return False
        remote_parsed = self._parse_version(self.remote_version)
        local_parsed = self._parse_version(self.local_version)
        if remote_parsed > local_parsed:
            return self.remote_version

        if self.is_unstable and local_parsed == remote_parsed:
            return self.remote_version

        return False

    @staticmethod
    def _parse_version(version) -> tuple[int, ...]:
        """return version parts

        removeprefix/removesuffix, not lstrip/rstrip: those take a character set, so
        "1.2.3-b1" survived with its suffix and int("3-b1") raised inside the version
        task. An unreadable version compares as () (older than anything) instead of
        killing the check.
        """
        clean = (version or "").strip().removeprefix("v")
        clean = clean.split("-", 1)[0]
        try:
            return tuple(int(i) for i in clean.split("."))
        except ValueError:
            logger.warning(f"[version] unreadable version {version!r}")
            return ()

    def is_updated(self) -> str | bool:
        """check if update happened in the mean time"""
        message = self.get_update()
        if not message:
            return False

        local_parsed = self._parse_version(self.local_version)
        message_parsed = self._parse_version(message.get("version"))

        if local_parsed >= message_parsed:
            RedisArchivist().del_message(self.NEW_KEY)
            return settings.TA_VERSION

        return False

    def get_update(self) -> dict | None:
        """return new version dict if available"""
        message = RedisArchivist().get_message_dict(self.NEW_KEY)
        return message or None
