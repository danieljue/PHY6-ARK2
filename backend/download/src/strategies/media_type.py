"""Ordering by media type: streams, shorts or regular videos."""

import logging

from common.src.es_connect import ElasticWrap, IndexPaginate
from download.src.strategies.base import Strategy, _hits

logger = logging.getLogger(__name__)


class StreamsStrategy(Strategy):
    should_list = {"term": {"vid_type": {"value": "streams", "boost": 1.1}}}

    def get_download_queue(self):
        data = {
            "query": {"bool": {"should": self.should_list}},
            "sort": "_score",
        }
        logger.debug(f"Getting list of things to download with {data}")
        all_results = IndexPaginate("ta_download", data).get_results()

        return self._break_into_lists(all_results)

    def get_next(self, auto_only):
        """get next item in queue"""
        # this gets called each time we download a new item
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        data = {
            "size": 1,
            "query": {
                "bool": {
                    "must": must_list,
                    "must_not": must_not_list,
                    "should": self.should_list,
                }
            },
            "sort": "_score",
        }
        logger.debug(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        logger.debug(response)

        hits = _hits(response)
        if not hits:
            logger.debug("No hits in _get_next!")
            return False, self.desc + " (No hits in _get_next!)"

        return hits[0]["_source"], self.desc


class ShortsStrategy(Strategy):
    should_list = {"term": {"vid_type": {"value": "shorts", "boost": 1.1}}}

    def get_download_queue(self):
        data = {
            "query": {"bool": {"should": self.should_list}},
            "sort": "_score",
        }
        logger.debug(f"Getting list of things to download with {data}")
        all_results = IndexPaginate("ta_download", data).get_results()

        return self._break_into_lists(all_results)

    def get_next(self, auto_only):
        """get next item in queue"""
        # this gets called each time we download a new item
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        data = {
            "size": 1,
            "query": {
                "bool": {
                    "must": must_list,
                    "must_not": must_not_list,
                    "should": self.should_list,
                }
            },
            "sort": "_score",
        }
        logger.debug(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        logger.debug(response)

        hits = _hits(response)
        if not hits:
            logger.debug("No hits in _get_next!")
            return False, self.desc + " (No hits in _get_next!)"

        return hits[0]["_source"], self.desc


class VideosStrategy(Strategy):
    should_list = {"term": {"vid_type": {"value": "videos", "boost": 1.1}}}

    def get_download_queue(self):
        data = {
            "query": {"bool": {"should": self.should_list}},
            "sort": "_score",
        }
        logger.debug(f"Getting list of things to download with {data}")
        all_results = IndexPaginate("ta_download", data).get_results()

        return self._break_into_lists(all_results)

    def get_next(self, auto_only):
        """get next item in queue"""
        # this gets called each time we download a new item
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        data = {
            "size": 1,
            "query": {
                "bool": {
                    "must": must_list,
                    "must_not": must_not_list,
                    "should": self.should_list,
                }
            },
            "sort": "_score",
        }
        logger.debug(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        logger.debug(response)

        hits = _hits(response)
        if not hits:
            logger.debug("No hits in _get_next!")
            return False, self.desc + " (No hits in _get_next!)"

        return hits[0]["_source"], self.desc
