"""Ported from the PHY6 0.4.5 fork to the 0.6.0 package layout.

Download ordering strategies: the stock 0.6.0 queue is strict FIFO on timestamp.
This adds channel-aware (rare/common), time-based, type-based (shorts/streams),
length-based and keyword/word2vec strategies, selected by `downloads.dl_order`.
"""


def print(*args, **kwargs):  # noqa: A001
    """silence the 0.4.5 debug prints, which fired once per queued video"""
    return None

from appsettings.src.config import AppConfig
from common.src.es_connect import ElasticWrap, IndexPaginate

import random
import inspect
import sys


def _hits(response) -> list:
    """unwrap an ES search body without trusting it

    ElasticWrap.get returns whatever json the cluster sent back. A proxy error
    page, a 500, or an error body has no "hits", and the old
    ``response["hits"]["hits"]`` raised KeyError/JSONDecodeError straight out of
    the download loop - which skips _reset_auto and leaves every auto_start row
    latched true, so the next run silently re-downloads the same order. An
    unreadable body is treated as an empty queue and reported on stderr, because
    the print() shadow at the top of this module swallows everything else.
    """
    if not isinstance(response, dict):
        sys.stderr.write(f"[strategy] unexpected ES body: {str(response)[:200]}\n")
        return []
    hits = response.get("hits")
    if not isinstance(hits, dict):
        sys.stderr.write(f"[strategy] ES body has no hits: {str(response)[:200]}\n")
        return []
    return hits.get("hits") or []


class Strategy:
    def __init__(self):
        self.name = self.__class__.__name__
        self.desc = self.__class__.__name__

    def get_form_choice(self):
        return (self.name, self.desc)
    
    def get_download_queue(self):
        """
        Returns the download queue based on the strategy.
        """
        raise NotImplementedError("Subclasses must implement get_download_queue method.")
    
    def get_next(self,auto_only):
        """
        Returns the next item from the download queue based on the strategy, and text message from the strategy.
        """
        raise NotImplementedError("Subclasses must implement get_next method.")
    
    def _break_into_lists(self,all_results):
        all_pending = []
        all_ignored = []
        to_skip = []

        for result in all_results:
            to_skip.append(result["youtube_id"])
            if result["status"] == "pending":
                all_pending.append(result)
            elif result["status"] == "ignore":
                all_ignored.append(result)
        
        print("First 10 pending results: ")
        for i in all_pending[:10]:
            print(i)

        return to_skip,all_pending,all_ignored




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
        print(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        # Extract and print the ordered video metadata
        all_results = []
        for bucket in result['aggregations']['distinct_videos_per_channel']['buckets']:
            #channel_id = bucket['key']['channel_id']
            video_metadata = bucket['top_videos']['hits']['hits'][0]['_source']

            #print(f"Channel ID: {channel_id}")
            print("Video Metadata:", video_metadata)
            #print("\n")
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
        print(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        print(f"Result of query:\n{result}")
        if result['aggregations']['distinct_videos_per_channel']['buckets']:
            v = result['aggregations']['distinct_videos_per_channel']['buckets'][0]['top_videos']['hits']['hits'][0]['_source']
            print(f"Found this for the next rare video: {v}")
            return v,self.desc
        else:
            print("there was a problem, no buckets returned in aggregation for v.  Using default search...")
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
        print(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        # Extract and print the ordered video metadata
        all_results = []
        for bucket in result['aggregations']['distinct_videos_per_channel']['buckets']:
            #channel_id = bucket['key']['channel_id']
            video_metadata = bucket['top_videos']['hits']['hits'][0]['_source']

            #print(f"Channel ID: {channel_id}")
            print("Common Video Metadata:", video_metadata)
            #print("\n")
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
        print(f"In {self.name} to download with {q}")
        path = "ta_download/_search"
        result, _ = ElasticWrap(path).get(data=q)
        print(f"Result of query:\n{result}")
        if result['aggregations']['distinct_videos_per_channel']['buckets']:
            v = result['aggregations']['distinct_videos_per_channel']['buckets'][0]['top_videos']['hits']['hits'][0]['_source']
            print(f"Found this for the next common video: {v}")
            return v,self.desc
        else:
            print("there was a problem, no buckets returned in aggregation.  Using default search...")
            return False,self.desc
        
        
#
# auto_start asc means false comes before true
# timestamp asc
#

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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next! ")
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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
    
class RandomStrategy(Strategy):
    sort = [ 
                {"_script": {
                    "type": "number",
                    "script": {
                        "source": "Math.random()",
                        "lang": "painless"
                    },
                    "order": "asc"
                }},
            ]
    def get_download_queue(self):
        data = {
            "query": {"match_all": {}},
            "sort": self.sort,
        }
        print(f"Getting list of things to download with {data}")
        all_results = IndexPaginate("ta_download", data).get_results()

        return self._break_into_lists(all_results)
    
    def get_next(self, auto_only):
        """get next item in queue"""
        # This gets called each time we download a new item
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})

        data = {
            "size": 1,
            "query": {"bool": {"must": must_list, "must_not": must_not_list}},
            "sort": self.sort,
        }
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc

# Add more implementations as needed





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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
    
class StreamsStrategy(Strategy):
    should_list = {"term":{"vid_type":{"value":"streams","boost":1.1}}}
    def get_download_queue(self):
        data = {
            "query": {"bool": {"should":self.should_list}},
            "sort": "_score",
        }
        print(f"Getting list of things to download with {data}")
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
            "query": {"bool": {"must": must_list, "must_not": must_not_list, "should":self.should_list}},
            "sort": "_score",
        }
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
    

class ShortsStrategy(Strategy):
    should_list = {"term":{"vid_type":{"value":"shorts","boost":1.1}}}
    def get_download_queue(self):
        data = {
            "query": {"bool": {"should":self.should_list}},
            "sort": "_score",
        }
        print(f"Getting list of things to download with {data}")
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
            "query": {"bool": {"must": must_list, "must_not": must_not_list, "should":self.should_list}},
            "sort": "_score",
        }
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
    

class VideosStrategy(Strategy):
    should_list = {"term":{"vid_type":{"value":"videos","boost":1.1}}}
    def get_download_queue(self):
        data = {
            "query": {"bool": {"should":self.should_list}},
            "sort": "_score",
        }
        print(f"Getting list of things to download with {data}")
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
            "query": {"bool": {"must": must_list, "must_not": must_not_list, "should":self.should_list}},
            "sort": "_score",
        }
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
    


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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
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
        print(f"Getting list of things to download with {data}")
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
        print(f"In {self.name} to download with {data}")
        path = "ta_download/_search"
        response, _ = ElasticWrap(path).get(data=data)
        print(response)

        hits = _hits(response)
        if not hits:
            print("No hits in _get_next!")
            return False, self.desc+" (No hits in _get_next!)"

        return hits[0]["_source"],self.desc
    


class MetaRandom(Strategy):
    def __init__(self):
        super().__init__()
        self.key = None 
        self.strat = None
        self.update_random_choice()

    def update_random_choice(self):
        """pick the strategy that will order the next download

        MetaRandom is excluded from its own pool: selecting it only delegates to
        another roll, and the "has chosen X" line would then name a strategy
        that is not the one doing the ordering.
        """
        pool = {
            key: strat
            for key, strat in StrategyManager.build_strategies().items()
            if not isinstance(strat, MetaRandom)
        }
        if not pool:
            raise RuntimeError("MetaRandom has no candidate strategy to delegate to")
        self.key, self.strat = random.choice(list(pool.items()))

    def get_download_queue(self):
        return self.strat.get_download_queue()
    
    def get_next(self,auto_only):
        #only update the random choice whenever get next is called.
        self.update_random_choice()
        print(f"{self.name} has chosen {self.key}: {self.strat.desc}")
        return self.strat.get_next(auto_only)









from download.src.related_terms_strategy import TitleKeywordBased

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


class StrategyManager:

    _strategies = None
    _strategy_choices = None

    def __init__(self,default_strategy_name = MetaRandom.__name__):
        self._strategies = self.build_strategies()
        self.default_strategy = self._strategies.get(default_strategy_name)

    @classmethod
    def get_strategy_choices(cls):
        if cls._strategy_choices is None:
            cls._strategy_choices = [("","-- Download Strategy --")]
            for t in cls.build_strategies().values():
                cls._strategy_choices.append(t.get_form_choice())
        #print(cls._strategy_choices)
        return cls._strategy_choices
    
    #kind of acts like a getter, returns a cached version or makes it.
    @classmethod
    def build_strategies(cls):
        if cls._strategies is None:
            cls._strategies = {}
            for _name, obj in inspect.getmembers(sys.modules[__name__]):
                if inspect.isclass(obj) and issubclass(obj, Strategy) and obj != Strategy and obj != TitleKeywordBased and obj != MetaRandom:
                    strategy_instance = obj()
                    friendly_name, _ = strategy_instance.get_form_choice()
                    cls._strategies[friendly_name] = strategy_instance
            topics = []
            topics.append(("politics",["politics","republican","democrat","authoritarian","totalitarian","regime",
                                       "weaponization","trump","biden","conservative","liberal"],50))
            topics.append(("weaponized govt",["FBI","CIA","NSA","GCHQ","FSB","KGB","WEF","IMF","CDC",
                                              "secret","classified","IRS","ATF","agency","targeting"],50))
            topics.append(("unrest",["invasion","troops","terrorist","unrest","war","riots",
                                     "protest","arrests","police","arson","attacked","dead","killed","crime"],50))
            topics.append(("censored",["expose", "conspiracy", "whistleblower", "hoax", 
                                       "leak", "propaganda", "deception", "election", 
                                       "fraud", "secret", "rumor", "biased", 
                                       "censored", "suppressed",],50))
            topics.append(("virus",["virus", "pandemic", "whistleblower"],50))
            topics.append(("AI",["AI", "Artificial Intelligence","Robot","Cybernetic","Learning","Consciousness"],50,[("AI",1), ("AGI",1),("LLM",1),("GPT",0.5)]))
            topics.append(("cyber",["cybersecurity", "hacking", "leak", "attack","exploit","secure","malware","darkweb","linux"],50))
            topics.append(("big tech",["youtube", "facebook", "google","amazon","instagram","discord","microsoft","corporation","multinational"],50))
            topics.append(("car",["car", "engine","turbo","racing","ls","cam"],50))
            topics.append(("rat rod",["rat rod", "hot rod","engine","car","fabrication"],50))
            topics.append(("fabrication",["cnc", "machining","welding","fabrication","lathe","milling","make","custom"],50))
            topics.append(("electronics",["electronic", "wiring","soldering","circuit","amps","volt"],50))
            topics.append(("guns",["gun", "rifle","pistol","shooting","weapon","bullet","firearm","2A"],50))
            topics.append(("math",["mathematics", "math","algebra","calculus","number","theory","topology"],50))
            topics.append(("science",["science", "chemistry","biology","physics","astronomy","medicine"],50))
            topics.append(("military",["army", "navy","marine","air force","coast guard","military","strategy","tactics"],50))
            topics.append(("dance",["dance", "dancing","choreography"],50))
            topics.append(("food",["food", "nutrition","cooking","baking","recipe"],50))
            topics.append(("alcohol",["alcohol", "drink","wine","distill","rum","whiskey","beer","fermenting","cocktail"],50))
            topics.append(("esoteric",["esoteric", "secret","hidden","rare"],50))
            topics.append(("fix",["fix", "solve","solution","trick","how","smart"],50))
            topics.append(("music",["music", "mix","hour","hours","genre","playlist","bass","lofi","album","sound"],50))
            topics.append(("online courses",["university","college","khan","academy","course", "exam","lecture","chapter","class","lab","session","example","mit"],50))
            topics.append(("audiobook",["audiobook", "chapters", "full"],50))
            topics.append(("prepping",["prepping", "survival","camping","prepare","shtf","teotwawki"],50))            
            topics.append(("programming",["programming", "code","ai","intelligence","artificial intelligence",
                                          "python","rust","gpt","llm","machine learning"],50))  
            for t in topics:
                # Create instances of TitleKeywordBased with specific names and keywords
                if len(t)==4:
                    #has a literal option
                    strategy_instance = TitleKeywordBased(name=t[0], keywords=t[1],topn=t[2],literal=t[3])
                else:
                    strategy_instance = TitleKeywordBased(name=t[0], keywords=t[1],topn=t[2])
                friendly_name, _ = strategy_instance.get_form_choice()
                cls._strategies[friendly_name] = strategy_instance
            # MetaRandom is built last: constructed inside the discovery loop it
            # would pick from a half-built registry and always land on
            # CommonStrategy, so the queue preview showed the wrong strategy
            # until the first get_next() re-rolled it.
            cls._strategies[MetaRandom.__name__] = MetaRandom()

        return cls._strategies


    def get_strategy(self) -> Strategy:
        """pick the configured strategy, falling back to stock FIFO

        dl_order holds a strategy's friendly name. An old config upgraded from 0.4.5 has
        no dl_order key, and a renamed strategy leaves a stale name - neither may raise,
        both fall back to upstream ordering.
        """
        downloads = (AppConfig().config or {}).get("downloads") or {}
        strategy_name = downloads.get("dl_order")
        if strategy_name:
            strategy = self.build_strategies().get(strategy_name)
            if strategy is not None:
                return strategy
            print(f"unknown download strategy '{strategy_name}', using upstream fifo")
        return self.build_strategies().get(UpstreamFifo.__name__) or self.default_strategy
    