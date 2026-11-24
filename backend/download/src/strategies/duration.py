"""Channel-aware and length-based ordering.

RareStrategy/CommonStrategy order channels by how much of their catalogue is
still pending, so a barely-scraped channel is drained before a big one.
SemiLongest/SemiShortest order by video duration.
"""

import logging

from download.src.strategies.base import Strategy, _hits
from common.src.es_connect import ElasticWrap, IndexPaginate

logger = logging.getLogger(__name__)


class RareStrategy(Strategy):
    def get_download_queue(self):
        # Implement your strategy-specific logic here
        # Define the query to get the count of videos per channel and retrieve the top hits
        q = {
                "size": 0,
                "query": {
                    "match": {
                    "status": "pending"
                    }
                },
                "aggs": {
                    "distinct_videos_per_channel": {
                    "terms": {
                        "field": "channel_id",
                        "size": 1,
                        "order": {
                        "unique_video_count": "asc"
                        }
                    },
                    "aggs": {
                        "unique_video_count": {
                        "cardinality": {
                            "field": "youtube_id"
                        }
                        },
                        "top_videos": {
                        "top_hits": {
                            "size": 1
                        }
                        }
                    }
                    }
                }
            }

        # Execute the combined search query
        #result = es.search(index=index_name, doc_type=doc_type, body=combined_query)
        logger.debug(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        # Extract and print the ordered video metadata
        all_results = []
        for bucket in result['aggregations']['distinct_videos_per_channel']['buckets']:
            #channel_id = bucket['key']['channel_id']
            video_metadata = bucket['top_videos']['hits']['hits'][0]['_source']

            logger.debug("Video Metadata:", video_metadata)
            all_results.append(video_metadata)
        return self._break_into_lists(all_results)


    def get_next(self,auto_only):
        # Define the query to get the count of videos per channel and retrieve the top hits
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        q = {
                "size": 1,
                "query": {"bool": {"must": must_list, "must_not": must_not_list}},
                "aggs": {
                    "distinct_videos_per_channel": {
                        "terms": {
                            "field": "channel_name.keyword",
                            "size": 1,
                            "order": {
                                "unique_video_count": "asc"
                            }
                        },
                        "aggs": {
                            "unique_video_count": {
                                "cardinality": {
                                    "field": "youtube_id"
                                }
                            },
                            "top_videos": {
                                "top_hits": {
                                    "size": 1
                                }
                            }
                        }
                    }
                }
            }

        # Execute the combined search query
        #result = es.search(index=index_name, doc_type=doc_type, body=combined_query)
        logger.debug(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        logger.debug(f"Result of query:\n{result}")
        if result['aggregations']['distinct_videos_per_channel']['buckets']:
            v = result['aggregations']['distinct_videos_per_channel']['buckets'][0]['top_videos']['hits']['hits'][0]['_source']
            logger.debug(f"Found this for the next rare video: {v}")
            return v,self.desc
        else:
            logger.debug("there was a problem, no buckets returned in aggregation for v.  Using default search...")
            return False,self.desc


class CommonStrategy(Strategy):
    def get_download_queue(self):
        # Define the query to get the count of videos per channel and retrieve the top hits
        q = {
                "size": 0,
                "query": {
                    "match": {
                    "status": "pending"
                    }
                },
                "aggs": {
                    "distinct_videos_per_channel": {
                    "terms": {
                        "field": "channel_id",
                        "size": 1,
                        "order": {
                        "unique_video_count": "desc"
                        }
                    },
                    "aggs": {
                        "unique_video_count": {
                        "cardinality": {
                            "field": "youtube_id"
                        }
                        },
                        "top_videos": {
                        "top_hits": {
                            "size": 1
                        }
                        }
                    }
                    }
                }
            }

        # Execute the combined search query
        #result = es.search(index=index_name, doc_type=doc_type, body=combined_query)
        logger.debug(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        # Extract and print the ordered video metadata
        all_results = []
        for bucket in result['aggregations']['distinct_videos_per_channel']['buckets']:
            #channel_id = bucket['key']['channel_id']
            video_metadata = bucket['top_videos']['hits']['hits'][0]['_source']

            logger.debug("Common Video Metadata:", video_metadata)
            all_results.append(video_metadata)
        return self._break_into_lists(all_results)


    def get_next(self,auto_only):
        # Define the query to get the count of videos per channel and retrieve the top hits
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        q = {
                "size": 1,
                "query": {"bool": {"must": must_list, "must_not": must_not_list}},
                "aggs": {
                    "distinct_videos_per_channel": {
                        "terms": {
                            "field": "channel_name.keyword",
                            "size": 1,
                            "order": {
                                "unique_video_count": "desc"
                            }
                        },
                        "aggs": {
                            "unique_video_count": {
                                "cardinality": {
                                    "field": "youtube_id"
                                }
                            },
                            "top_videos": {
                                "top_hits": {
                                    "size": 1
                                }
                            }
                        }
                    }
                }
            }

        # Execute the combined search query
        #result = es.search(index=index_name, doc_type=doc_type, body=combined_query)
        logger.debug(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        logger.debug(f"Result of query:\n{result}")
        if result['aggregations']['distinct_videos_per_channel']['buckets']:
            v = result['aggregations']['distinct_videos_per_channel']['buckets'][0]['top_videos']['hits']['hits'][0]['_source']
            logger.debug(f"Found this for the next common video: {v}")
            return v,self.desc
        else:
            logger.debug("there was a problem, no buckets returned in aggregation.  Using default search...")
            return False,self.desc


class SemiLongestStrategy(Strategy):
    sort = [
                {"auto_start": {"order": "desc"}},
                # duration is a keyword field ("60" < "1000" lexicographically), so
                # sort its numeric twin; missing: _last keeps unprobed items last
                # instead of first, which is what "longest first" means
                {"dur_seconds": {"order": "desc", "missing": "_last"}},
            ]
    def get_download_queue(self):
        """get a list of all pending videos in ta_download by SemiLongestStrategy"""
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


class SemiShortestStrategy(Strategy):
    sort = [
                {"auto_start": {"order": "desc"}},
                {"dur_seconds": {"order": "asc", "missing": "_last"}},
            ]
    def get_download_queue(self):
        """get a list of all pending videos in ta_download by SemiShortestStrategy"""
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
