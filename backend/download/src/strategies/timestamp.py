"""Ordering by `auto_start` and `timestamp`.

`auto_start` governs whether the queue feed picks the row up on its own, so the
four combinations let a caller prefer automatic rows, manual rows, oldest-first
or newest-first. Sorting direction is spelled out in each class name.
"""

import logging

from download.src.strategies.base import Strategy, _hits
from common.src.es_connect import ElasticWrap, IndexPaginate

logger = logging.getLogger(__name__)


class TimestampDescASDesc(Strategy):
    sort= [
                 {"auto_start": {"order": "desc"}},
                {"timestamp": {"order": "desc"}},
            ]
    def get_download_queue(self):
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


class TimestampAscASDesc(Strategy):
    sort = [
                {"auto_start": {"order": "desc"}},
                {"timestamp": {"order": "asc"}},
            ]
    def get_download_queue(self):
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
            logger.debug("No hits in _get_next! ")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc


class TimestampDescASAsc(Strategy):
    sort = [
               {"auto_start": {"order": "asc"}},
                {"timestamp": {"order": "desc"}},
            ]
    def get_download_queue(self):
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


class TimestampAscASAsc(Strategy):
    sort = [
              {"auto_start": {"order": "asc"}},
                {"timestamp": {"order": "asc"}},
            ]
    def get_download_queue(self):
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
