"""
functionality:
- generic base class to inherit from for video, channel and playlist
"""

import logging

import math

from appsettings.src.config import AppConfig
from common.src.es_connect import ElasticWrap
from common.src.youtube_gate import YouTubeGate
from download.src.yt_dlp_base import YtWrap
from rest_framework.exceptions import ValidationError
from user.src.user_config import DEFAULT_PAGE_SIZE, UserConfig

logger = logging.getLogger(__name__)


#: Set on .error when a request never reached YouTube because the gate was held. Callers
#: must not read a deferred request as an answer about the thing they asked for.
YOUTUBE_BUSY = "youtube busy"


class YouTubeItem:
    """base class for youtube"""

    es_path = False
    index_name = ""
    yt_base = ""
    yt_obs: dict[str, bool | str] = {
        "skip_download": True,
        "noplaylist": True,
    }

    def __init__(self, youtube_id):
        self.youtube_id = youtube_id
        self.es_path = f"{self.index_name}/_doc/{youtube_id}"
        self.config = AppConfig().config
        self.error = None
        self.youtube_meta = False
        self.json_data = False

    def build_yt_url(self):
        """build youtube url"""
        return self.yt_base + self.youtube_id

    def get_from_youtube(self, obs_overwrite: dict | None = None):
        """use yt-dlp to get meta data from youtube"""
        logger.info(f"{self.youtube_id}: get metadata from youtube")
        obs_request = self.yt_obs.copy()
        if self.config["downloads"]["extractor_lang"]:
            langs = self.config["downloads"]["extractor_lang"]
            langs_list = [i.strip() for i in langs.split(",")]
            obs_request["extractor_args"] = {
                "youtube": {"lang": langs_list}
            }  # type: ignore

        if obs_overwrite:
            obs_request.update(obs_overwrite)

        url = self.build_yt_url()
        # PHY6: metadata is a YouTube request like any other. Post-processing refreshes
        # channels and playlists one after another and used to do it alongside a download,
        # which is the burst the gate exists to prevent. Reentrant, so a download that
        # fetches metadata inside its own hold still works.
        with YouTubeGate() as gate:
            if not gate.acquired:
                self.error = YOUTUBE_BUSY
                logger.info(f"{self.youtube_id}: metadata deferred, YouTube busy")
                return
            self.youtube_meta, self.error = YtWrap(
                obs_request, self.config
            ).extract(url)

    @property
    def deferred(self) -> bool:
        """True when YouTube was never asked, because another request held the gate.

        This is the difference between "the channel is gone" and "we did not find out yet",
        and one of those used to deactivate a healthy channel.
        """
        return self.error == YOUTUBE_BUSY

    def get_from_es(self, print_error: bool = True) -> None:
        """get indexed data from elastic search"""
        logger.info(f"{self.youtube_id}: get metadata from es")
        resp, _ = ElasticWrap(f"{self.es_path}").get(print_error=print_error)
        source = resp.get("_source")
        self.json_data = source

    def upload_to_es(self):
        """add json_data to elastic; returns the HTTP status

        The status used to be thrown away, which made a rejected write indistinguishable
        from a stored one: the caller carried on believing the document was saved and
        nothing retried. Callers that report success check this now.
        """
        data, status = ElasticWrap(self.es_path).put(self.json_data, refresh=True)
        if status not in (200, 201):
            logger.error(f"{self.youtube_id}: index write failed ({status}) {data}")
        return status

    def deactivate(self):
        """deactivate document in es"""
        logger.info(f"{self.youtube_id}: deactivate document")
        key_match = {
            "ta_video": "active",
            "ta_channel": "channel_active",
            "ta_playlist": "playlist_active",
        }
        # ES answers an unknown flag with an opaque painless compile error, so an
        # index with no deactivate flag is rejected here, by name.
        if self.index_name not in key_match:
            raise ValueError(
                f"no deactivate flag known for index {self.index_name!r}"
            )
        path = f"{self.index_name}/_update/{self.youtube_id}?refresh=true"
        data = {
            # nosec B608 - index_name is whitelisted by the check above and
            # youtube_id is a video/channel/playlist id from the index itself
            "script": f"ctx._source.{key_match[self.index_name]} = false"
        }
        _, _ = ElasticWrap(path).post(data)

    def del_in_es(self):
        """delete item from elastic search"""
        logger.info(f"{self.youtube_id}: delete from es")
        _, _ = ElasticWrap(self.es_path).delete(refresh=True)


class Pagination:
    """
    figure out the pagination based on page size and total_hits
    """

    MAX_RESULTS = 10000

    def __init__(self, request):
        self.request = request
        self.page_get = False
        self.params = False
        self.get_params()
        self.page_size = self.get_page_size()
        self.pagination = self.first_guess()

    def get_params(self):
        """process url query parameters"""
        query_dict = self.request.GET.copy()
        self.page_get = int(query_dict.get("page", 0))

        _ = query_dict.pop("page", False)
        self.params = query_dict.urlencode()

    def get_page_size(self):
        """get default or user modified page_size"""
        raw = UserConfig(self.request.user.id).get_value("page_size")
        # A stored 0 divides the page count by zero in validate(), which takes every
        # list endpoint down for that account. The serializer refuses new ones; this
        # covers a config written before it did.
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            return DEFAULT_PAGE_SIZE
        try:
            page_size = int(raw)
        except ValueError:
            return DEFAULT_PAGE_SIZE
        if page_size < 1:
            return DEFAULT_PAGE_SIZE
        return page_size

    def first_guess(self):
        """build first guess before api call"""
        page_get = self.page_get
        page_from = 0
        if page_get in [0, 1]:
            prev_pages = None
        elif page_get > 1:
            page_from = (page_get - 1) * self.page_size
            prev_pages = [
                i for i in range(page_get - 1, page_get - 6, -1) if i > 1
            ]
            prev_pages.reverse()

        if page_from >= self.MAX_RESULTS:
            raise ValidationError(
                f"Page exceeds the {self.MAX_RESULTS}-result window."
            )

        pagination = {
            "page_size": min(self.page_size, self.MAX_RESULTS - page_from),
            "page_from": page_from,
            "prev_pages": prev_pages,
            "current_page": page_get,
            "max_hits": False,
            "params": self.params,
        }

        return pagination

    def validate(self, total_hits):
        """validate pagination with total_hits after making api call"""
        page_get = self.page_get
        max_pages = math.ceil(
            min(total_hits, self.MAX_RESULTS) / self.page_size
        )
        if total_hits >= self.MAX_RESULTS:
            # es caps the reported total at the result limit
            self.pagination["max_hits"] = True

        if page_get < max_pages and max_pages > 1:
            self.pagination["last_page"] = max_pages
        else:
            self.pagination["last_page"] = False
        next_pages = [
            i for i in range(page_get + 1, page_get + 6) if 1 < i < max_pages
        ]

        self.pagination["next_pages"] = next_pages
        self.pagination["total_hits"] = total_hits
