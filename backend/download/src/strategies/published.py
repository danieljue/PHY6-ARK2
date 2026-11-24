"""Ordering by publish date."""

import logging

from download.src.strategies.base import Strategy, _hits
from common.src.es_connect import ElasticWrap, IndexPaginate

logger = logging.getLogger(__name__)


class PublishedAscending(Strategy):
    sort = [
                {"auto_start": {"order": "asc"}},
                {"published": {"order": "asc"}},
            ]
    def get_download_queue(self):
        """get a list of all pending videos in ta_download by Published"""
        data = {
            "query": {"match_all": {}},
            "sort": self.sort,
        }
        logger.debug(f"Getting list of things to download with {data}")
        all_results = IndexPaginate("ta_download", data).get_results()

        return self._break_into_lists(all_results)

    def get_next(self,auto_only):
        """get next item in queue"""
        #this gets called each time we download a new item
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        data = {
            "size": 1,
            "query": {"bool": {"must": must_list, "must_not": must_not_list}},
            "sort": self.sort,
        }
        logger.debug(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        logger.debug(response)

        hits = _hits(response)
        if not hits:
            logger.debug("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc


class PublishedDescending(Strategy):
    sort = [
                {"auto_start": {"order": "asc"}},
                {"published": {"order": "desc"}},
            ]
    def get_download_queue(self):
        """get a list of all pending videos in ta_download by Published"""
        data = {
            "query": {"match_all": {}},
            "sort": self.sort,
        }
        logger.debug(f"Getting list of things to download with {data}")
        all_results = IndexPaginate("ta_download", data).get_results()

        return self._break_into_lists(all_results)

    def get_next(self,auto_only):
        """get next item in queue"""
        #this gets called each time we download a new item
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        data = {
            "size": 1,
            "query": {"bool": {"must": must_list, "must_not": must_not_list}},
            "sort": self.sort,
        }
        logger.debug(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        logger.debug(response)

        hits = _hits(response)
        if not hits:
            logger.debug("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
