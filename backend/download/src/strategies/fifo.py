"""UpstreamFifo: the stock TubeArchivist ordering, oldest pending row first."""

import logging

from common.src.es_connect import ElasticWrap, IndexPaginate
from download.src.strategies.base import Strategy, _hits

logger = logging.getLogger(__name__)


class UpstreamFifo(Strategy):
    """upstream 0.6.0 ordering: auto_start first, then oldest queued first

    Fallback when downloads.dl_order is unset (a config upgraded from 0.4.5 has no
    such key) or names a strategy that no longer exists. Reproduces stock behaviour
    rather than silently switching the archive to a random or rare-channel order.
    """

    def __init__(self):
        super().__init__()
        self.desc = "upstream fifo: auto_start desc, timestamp asc"
        self.sort = [
            {"auto_start": {"order": "desc"}},
            {"timestamp": {"order": "asc"}},
        ]

    def get_download_queue(self):
        data = {"query": {"match_all": {}}, "sort": self.sort}
        return self._break_into_lists(IndexPaginate("ta_download", data).get_results())

    def get_next(self, auto_only):
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})
        data = {
            "size": 1,
            "query": {"bool": {"must": must_list, "must_not": must_not_list}},
            "sort": self.sort,
        }
        response, _ = ElasticWrap("ta_download/_search").get(data=data)
        hits = _hits(response)
        if not hits:
            return False, "no pending items"
        return hits[0]["_source"], self.desc
