"""Strategy ABC and the Elasticsearch helpers every strategy shares."""

import logging

logger = logging.getLogger(__name__)


def _hits(response) -> list:
    """Unwrap an Elasticsearch search body, treating any malformed reply as empty.

    ElasticWrap.get returns whatever JSON the cluster sent. A proxy error page or
    an error body carries no "hits", and indexing that directly raises inside the
    download loop - which ends a run through an exception instead of a decision.
    An unreadable body is reported and read as an empty queue.

    That is a last resort, not a normal answer: an empty queue is what closes a pass
    as finished, and a finished pass is the one exit allowed to clear the automatic
    schedule. A malformed reply therefore costs this pass's schedule rather than
    raising into the task, and the warning below is the only record of why.
    """
    if not isinstance(response, dict):
        logger.warning("unexpected ES body: %s", str(response)[:200])
        return []
    hits = response.get("hits")
    if not isinstance(hits, dict):
        logger.warning("ES body has no hits: %s", str(response)[:200])
        return []
    return hits.get("hits") or []


class Strategy:
    """A download ordering. Subclasses set `desc` and implement both methods.

    `get_download_queue` returns the current queue already split by status, for
    the preview the UI shows. `get_next` returns the one row to download next.
    """

    def __init__(self):
        self.name = self.__class__.__name__
        self.desc = self.__class__.__name__

    def get_form_choice(self):
        return (self.name, self.desc)

    def available(self) -> "tuple[bool, str | None]":
        """(ready, reason): may this strategy be selected right now?

        The registry calls this before offering a strategy in the settings
        picker and before honouring a stored `dl_order`. The default is always
        ready; a strategy with an outside dependency (gensim, model data)
        overrides this to report itself honestly instead of failing at
        download time.
        """
        return True, None

    def get_download_queue(self):
        raise NotImplementedError

    def get_next(self, auto_only):
        raise NotImplementedError

    def _break_into_lists(self, all_results):
        """Split queue rows into (to_skip, pending, ignored) by status."""
        all_pending = []
        all_ignored = []
        to_skip = []

        for result in all_results:
            to_skip.append(result["youtube_id"])
            if result["status"] == "pending":
                all_pending.append(result)
            elif result["status"] == "ignore":
                all_ignored.append(result)

        logger.debug("pending head: %s", all_pending[:10])
        return to_skip, all_pending, all_ignored
