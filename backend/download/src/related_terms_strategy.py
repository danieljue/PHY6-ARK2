"""Ported from the PHY6 0.4.5 fork to the 0.6.0 package layout.

Download ordering strategies: the stock 0.6.0 queue is strict FIFO on timestamp.
This adds channel-aware (rare/common), time-based, type-based (shorts/streams),
length-based and keyword/word2vec strategies, selected by `downloads.dl_order`.
"""


def print(*args, **kwargs):  # noqa: A001
    """silence the 0.4.5 debug prints, which fired once per queued video"""
    return None

import os
import random
from download.src.strategy import Strategy
from appsettings.src.config import AppConfig
from common.src.es_connect import ElasticWrap, IndexPaginate
from collections import Counter
from collections import defaultdict


class TitleKeywordBased(Strategy):
    # Class-level attribute to store the shared Word2Vec model
    word2vec_model = None

    def __init__(self, name=None, keywords=None, model_name="word2vec-google-news-300", topn=5, noise_scale=0.9, literal=[]):
        self.keywords = keywords
        self.model_name = model_name
        self.name = name #"_".join(keywords)
        self.boost_weights = None  # Initialize boost_weights attribute
        self.should_clauses = None # Initialize should clauses
        self.topn = topn  # Top N related words
        self.noise_scale = noise_scale  # Noise scale factor
        self.desc = "Keywords about "+self.name
        self.literal = literal

        # NOTE: the word2vec model is loaded lazily in the `model` property below.
        # Loading it here meant every Django process (each uwsgi worker, celery
        # worker and beat) pulled a 1.6 GB model at import time, and the loader
        # called gensim's api.info() over the network, which raised
        # JSONDecodeError and killed startup when the box was offline.
    def __str__(self):
        info_str = f"TitleKeywordBased Instance:\n"
        info_str += f"  Name: {self.name}\n"
        info_str += f"  Keywords: {self.keywords}\n"
        info_str += f"  Literal: {self.literal}\n"
        info_str += f"  Model Name: {self.model_name}\n"
        info_str += f"  TopN: {self.topn}\n"
        info_str += f"  Noise Scale: {self.noise_scale}\n"
        return info_str
    
    @property
    def model(self):
        """shared, lazily loaded word2vec model"""
        if TitleKeywordBased.word2vec_model is None:
            TitleKeywordBased.word2vec_model = self.load_word2vec_model()
        return TitleKeywordBased.word2vec_model

    def load_word2vec_model(self):
        """load the vectors from the baked-in cache; never hit the network

        gensim's api.load()/api.info() re-fetch the remote index every call and
        raise JSONDecodeError when the container has no route to the internet.
        The model is already in the image (~/gensim-data), so read it directly.

        gensim is imported here rather than at module scope: the 0.6.0 image does not
        ship it, and a module-level import made the whole strategy module unimportable,
        which broke every download. Keyword-only strategies must work without it.
        """
        try:
            import gensim.downloader as api
            from gensim.models import KeyedVectors
        except ModuleNotFoundError as exc:
            raise ModuleNotFoundError(
                "word2vec strategies need gensim, which is not installed in this image; "
                "install gensim (and the model data) or pick a non-word2vec dl_order"
            ) from exc

        cache_dir = os.path.join(api.BASE_DIR, self.model_name)
        candidates = [
            os.path.join(cache_dir, self.model_name + ".gz"),
            os.path.join(cache_dir, self.model_name),
        ]
        for path in candidates:
            if os.path.exists(path):
                print(f"loading word2vec vectors from local cache: {path}")
                return KeyedVectors.load_word2vec_format(path, binary=True)

        # last resort: download once (needs network), then load from cache
        print(f"word2vec not cached at {cache_dir}, downloading")
        api.load(self.model_name)
        return KeyedVectors.load_word2vec_format(candidates[0], binary=True)
    
    def normalize_spelling(self, word):
        return word.lower().replace('_', ' ')
    
    def calculate_boost_weights(self):
        # Find similar words to the specified keywords using the shared model
        related_words = defaultdict(float)  # Initialize a defaultdict to store word weights
        bad_keywords= []
        for keyword in self.keywords:
            try:
                #put the exact word in
                related_words[self.normalize_spelling(keyword)] += 1.0

                #get the similar words
                similar_words = self.model.most_similar(keyword, topn=self.topn)
                print(f"Found similar words: {similar_words}")
                
                # Collect similar words and their relevance scores
                for word, relevance_score in similar_words:
                    related_words[self.normalize_spelling(word)] += relevance_score
            except Exception as e:
                print(e)


        # add in the manual keywords
        for manual_keyword, relevance_score in self.literal:
            related_words[self.normalize_spelling(manual_keyword)] += relevance_score

        # Normalize the weights
        total_weight = sum(related_words.values())
        self.boost_weights = {word: relevance_score / total_weight for word, relevance_score in related_words.items()}
        
        return self.boost_weights

    def add_noise_to_boost_weights(self):
        noisy_boost_weights = {}
        for term, weight in self.boost_weights.items():
            # random.gauss is a normal distribution, same as np.random.normal, and keeps
            # numpy out of the dependency set (the 0.6.0 image does not ship it).
            noise = random.gauss(0, self.noise_scale * weight)
            noisy_weight = max(0, weight + noise)+0.1  # Ensure weight is non-negative
            noisy_boost_weights[term] = noisy_weight
        print(f"Noisy boost weights: {noisy_boost_weights}")
        return noisy_boost_weights
    
    def get_related_keywords(self):
        # Calculate boost_weights if not already calculated
        if self.boost_weights is None:
            self.boost_weights = self.calculate_boost_weights()
        # calculate noise every call.
        return self.add_noise_to_boost_weights()

    def get_cached_should_clauses(self):
        if self.should_clauses is None:
            self.update_should_clauses()
        return self.should_clauses
    
    def update_should_clauses(self):
        boost_weights = self.get_related_keywords()
    
        # Sort the boost_weights dictionary by weight in descending order
        # Take only the top k related terms
        k = 10  # Choose a reasonable limit for the number of terms

        # Filter out zero weights
        non_zero_weights = {key: value for key, value in boost_weights.items() if value != 0}

        # Keep only the top k items
        best_weights = dict(sorted(non_zero_weights.items(), key=lambda item: item[1], reverse=True)[:k])
        

        print(f"Previous weights for top {k} items:")
        print(best_weights)

        # Calculate the sum of all weights
        total_weight = sum(best_weights.values())

        # Update the values in the dictionary with renormalized weights
        renormalized_weights = {key: value / total_weight for key, value in best_weights.items()}


        # Example: Print the updated boost weights
        print(f"Renormalized boost weights for top {k} items:")
        print(renormalized_weights)
        
        # Update desc
        # Get the keys as a string separated by commas
        keys_string = ', '.join(renormalized_weights.keys())
        # update self desc
        self.desc = "Things related to "+keys_string
        
        # Construct a list of "should" clauses with boost weights for each term
        if self.should_clauses is None:
            self.should_clauses=[]
            for word, weight in renormalized_weights.items():
                self.should_clauses.append({
                    "term": {"title": {"value": word, "boost": weight}}
                })
        print("Current should clauses are:")
        print(self.should_clauses)
        return self.should_clauses
    
    def get_download_queue(self):
        q = {
            "query": {
                "bool": {
                    "should": self.get_cached_should_clauses(),
                    #"minimum_should_match": 1,  # At least one term should match
                    "must": {"term": {"status": {"value": "pending"}}}
                }
            },
            "sort": "_score"  # Sort by relevance score
        }
        print(f"Getting list of things to download with {q}")
        all_results = IndexPaginate("ta_download", q).get_results()
        return self._break_into_lists(all_results)   
    
    def get_next(self,auto_only):
        self.update_should_clauses()
        must_list = [{"term": {"status": {"value": "pending"}}}]
        must_not_list = [{"exists": {"field": "message"}}]
        if auto_only:
            must_list.append({"term": {"auto_start": {"value": True}}})
        q = {
            "size": 1,
            "query": {
                "bool": {
                    "should": self.get_cached_should_clauses(),
                    #"minimum_should_match": 1,  # At least one term should match
                    "must": must_list, 
                    "must_not": must_not_list,
                }
            },
            "sort": "_score"  # Sort by relevance score
        }
        path = "ta_download/_search"
        print(f"Strategy Description: {self.desc}")
        result, _ = ElasticWrap(path).get(data=q)
        if result["hits"]["hits"]:
            return result["hits"]["hits"][0]["_source"], self.desc 
        else: 
            print(f"No Results found with this strategy: {self.desc}")
            return None, self.desc+" (No hits in _get_next!)"
        




