"""Keyword/word2vec download ordering.

A strategy built from seed keywords: every keyword is expanded to its nearest
neighbours in a pre-trained word2vec space, neighbours are weighted by
similarity, and the queue is ordered by Elasticsearch relevance over video
titles. `literal` entries are scored directly, without expansion, for vocabulary
the model handles badly (acronyms, product names).

The vectors are baked into the image under gensim's data directory. Loading is
lazy and reads the cache directly: gensim's own loader fetches a remote index on
every call and fails without a route to the internet.
"""

import logging
import os
import random
from collections import defaultdict

from common.src.es_connect import ElasticWrap, IndexPaginate
from download.src.strategies.base import Strategy, _hits

logger = logging.getLogger(__name__)

# how many of the highest-weighted terms the boosting query is built from
QUERY_TERM_LIMIT = 10


class TitleKeywordBased(Strategy):
    """Order the queue by title relevance to a keyword neighbourhood.

    `strategies.topics` supplies one instance per topic; instantiate directly
    only for a one-off keyword set.
    """

    # shared across instances: the vectors are ~1.6 GB and load once per process
    word2vec_model = None

    def __init__(
        self,
        name=None,
        keywords=None,
        model_name="word2vec-google-news-300",
        topn=5,
        noise_scale=0.9,
        literal=None,
    ):
        self.keywords = keywords
        self.model_name = model_name
        self.name = name
        self.boost_weights = None
        self.should_clauses = None
        self.topn = topn
        self.noise_scale = noise_scale
        self.desc = "Keywords about " + str(self.name)
        self.literal = literal or []

    def available(self) -> "tuple[bool, str | None]":
        """(ready, reason) without loading anything or touching the network.

        This strategy needs gensim and ~1.6 GB of pre-trained vectors on disk.
        Neither ships in the image, so it must say so at selection time rather
        than raise ModuleNotFoundError on the first video it is asked to order.
        The cache paths mirror load_word2vec_model so the probe and the loader
        cannot drift apart.
        """
        try:
            import gensim.downloader as api
        except ModuleNotFoundError:
            return False, (
                "word2vec ordering needs gensim, which this image does not"
                " install; pick a non-word2vec dl_order"
            )

        candidates = self._model_cache_candidates(api.BASE_DIR)
        if not any(os.path.exists(path) for path in candidates):
            cache_dir = os.path.join(api.BASE_DIR, self.model_name)
            return False, (
                "word2vec ordering needs the %r model data cached under %s;"
                " it is not there (or is still downloading); pick a"
                " non-word2vec dl_order" % (self.model_name, cache_dir)
            )
        return True, None

    def _model_cache_candidates(self, base_dir):
        """The paths load_word2vec_model looks for, derived for the probe."""
        cache_dir = os.path.join(base_dir, self.model_name)
        return [
            os.path.join(cache_dir, self.model_name + ".gz"),
            os.path.join(cache_dir, self.model_name),
        ]

    def __str__(self):
        return (
            "TitleKeywordBased Instance:\n"
            f"  Name: {self.name}\n"
            f"  Keywords: {self.keywords}\n"
            f"  Literal: {self.literal}\n"
            f"  Model Name: {self.model_name}\n"
            f"  TopN: {self.topn}\n"
            f"  Noise Scale: {self.noise_scale}\n"
        )

    @property
    def model(self):
        """The shared vectors, loaded on first use."""
        if TitleKeywordBased.word2vec_model is None:
            TitleKeywordBased.word2vec_model = self.load_word2vec_model()
        return TitleKeywordBased.word2vec_model

    def load_word2vec_model(self):
        """Load the vectors from gensim's local cache.

        gensim is imported here rather than at module scope so that every
        non-word2vec strategy stays importable in an image that does not install
        it.
        """
        try:
            import gensim.downloader as api
            from gensim.models import KeyedVectors
        except ModuleNotFoundError as exc:
            raise ModuleNotFoundError(
                "word2vec strategies need gensim, which is not installed in this image; "
                "install gensim and the model data, or choose a non-word2vec dl_order"
            ) from exc

        cache_dir = os.path.join(api.BASE_DIR, self.model_name)
        candidates = [
            os.path.join(cache_dir, self.model_name + ".gz"),
            os.path.join(cache_dir, self.model_name),
        ]
        for path in candidates:
            if os.path.exists(path):
                logger.info("loading word2vec vectors from %s", path)
                return KeyedVectors.load_word2vec_format(path, binary=True)

        logger.warning("word2vec not cached at %s, downloading", cache_dir)
        api.load(self.model_name)
        return KeyedVectors.load_word2vec_format(candidates[0], binary=True)

    def normalize_spelling(self, word):
        return word.lower().replace("_", " ")

    def calculate_boost_weights(self):
        """Weight every keyword and its nearest neighbours by similarity."""
        related_words = defaultdict(float)
        for keyword in self.keywords:
            # a seed the model has no vector for still contributes itself
            related_words[self.normalize_spelling(keyword)] += 1.0
            try:
                similar_words = self.model.most_similar(keyword, topn=self.topn)
            except KeyError:
                logger.warning(
                    "word2vec has no vector for %r, scoring the keyword alone", keyword
                )
                continue
            logger.debug("similar to %r: %s", keyword, similar_words)
            for word, relevance_score in similar_words:
                related_words[self.normalize_spelling(word)] += relevance_score

        for manual_keyword, relevance_score in self.literal:
            related_words[self.normalize_spelling(manual_keyword)] += relevance_score

        total_weight = sum(related_words.values())
        self.boost_weights = {
            word: relevance_score / total_weight
            for word, relevance_score in related_words.items()
        }
        return self.boost_weights

    def add_noise_to_boost_weights(self):
        """Re-draw the term weights so consecutive downloads differ."""
        noisy_boost_weights = {}
        for term, weight in self.boost_weights.items():
            noise = random.gauss(0, self.noise_scale * weight)
            noisy_boost_weights[term] = max(0, weight + noise) + 0.1
        logger.debug("noisy boost weights: %s", noisy_boost_weights)
        return noisy_boost_weights

    def get_related_keywords(self):
        if self.boost_weights is None:
            self.boost_weights = self.calculate_boost_weights()
        return self.add_noise_to_boost_weights()

    def get_cached_should_clauses(self):
        if self.should_clauses is None:
            self.update_should_clauses()
        return self.should_clauses

    def update_should_clauses(self):
        """Rebuild the boosting terms from a fresh noisy weight draw."""
        boost_weights = self.get_related_keywords()
        non_zero_weights = {
            term: weight for term, weight in boost_weights.items() if weight != 0
        }
        best_weights = dict(
            sorted(non_zero_weights.items(), key=lambda item: item[1], reverse=True)[
                :QUERY_TERM_LIMIT
            ]
        )

        total_weight = sum(best_weights.values())
        renormalized_weights = {
            term: weight / total_weight for term, weight in best_weights.items()
        }

        self.desc = "Things related to " + ", ".join(renormalized_weights)
        self.should_clauses = [
            {"term": {"title": {"value": word, "boost": weight}}}
            for word, weight in renormalized_weights.items()
        ]
        logger.debug("should clauses: %s", self.should_clauses)
        return self.should_clauses

    def get_download_queue(self):
        query = {
            "query": {
                "bool": {
                    "should": self.get_cached_should_clauses(),
                    "must": {"term": {"status": {"value": "pending"}}},
                }
            },
            "sort": "_score",
        }
        logger.debug("queue query: %s", query)
        all_results = IndexPaginate("ta_download", query).get_results()
        return self._break_into_lists(all_results)

    def get_next(self, auto_only):
        self.update_should_clauses()
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})
        query = {
            "size": 1,
            "query": {
                "bool": {
                    "should": self.get_cached_should_clauses(),
                    "must": must_list,
                    "must_not": must_not_list,
                }
            },
            "sort": "_score",
        }
        logger.debug("strategy %s: %s", self.desc, query)
        response, _ = ElasticWrap("ta_download/_search").get(data=query)
        hits = _hits(response)
        if hits:
            return hits[0]["_source"], self.desc
        logger.debug("no results for %s", self.desc)
        return None, self.desc + " (No hits in _get_next!)"
