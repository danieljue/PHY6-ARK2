"""
functionality:
- wrapper around requests to call elastic search
- reusable search_after to extract total index

Invariant: every requests call in this module passes an explicit ``timeout``.
requests has no default, so a missing one turns a stalled cluster into a worker
thread that blocks forever while still looking idle. Callers with legitimately
long operations (reindex, snapshot) pass their own larger value.
"""

import json
import logging
from typing import Any

import requests
import urllib3
from common.src.env_settings import EnvironmentSettings

logger = logging.getLogger(__name__)

# The one Elasticsearch "error" that means an empty index rather than a failed call: a
# scan of an index that has never been created must return no documents, not raise.
INDEX_MISSING_ERROR = "index_not_found_exception"


def decode_response(response) -> dict:
    """The response body as JSON, or a dict that says why it was not.

    Elasticsearch sits behind the same gateways and proxies as everything else: a 502
    from a reverse proxy is HTML, and ``response.json()`` on HTML raises. That exception
    used to surface from inside every caller -- turning an upstream hiccup into a 500 in
    the API, or a dead indexing task, with no statement of what came back.
    """
    try:
        body = response.json()
    except ValueError:
        text = (getattr(response, "text", "") or "")[:300]
        logger.warning(
            f"non-JSON response from elasticsearch (http {response.status_code}): {text}"
        )
        return {
            "error": "non-JSON response",
            "http_status": response.status_code,
            "body": text,
        }
    return body


class ElasticWrap:
    """makes all calls to elastic search
    returns response json and status code tuple
    """

    def __init__(self, path: str):
        self.url: str = f"{EnvironmentSettings.ES_URL}/{path}"
        self.auth: tuple[str, str] = (
            EnvironmentSettings.ES_USER,
            EnvironmentSettings.ES_PASS,
        )

        if EnvironmentSettings.ES_DISABLE_VERIFY_SSL:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

    def get(
        self,
        data: bool | dict = False,
        timeout: int = 10,
        print_error: bool = True,
    ) -> tuple[dict, int]:
        """get data from es"""

        kwargs: dict[str, Any] = {
            "auth": self.auth,
        }

        if EnvironmentSettings.ES_DISABLE_VERIFY_SSL:
            kwargs["verify"] = False

        if data:
            kwargs["json"] = data

        response = requests.get(self.url, timeout=timeout, **kwargs)

        if print_error and not response.ok:
            logger.warning(response.text)

        return decode_response(response), response.status_code

    def post(
        self,
        data: bool | dict | str = False,
        ndjson: bool = False,
        timeout: int = 60,
    ) -> tuple[dict, int]:
        """post data to es

        ``timeout`` is explicit because requests has NO default: without it a
        stalled cluster, a slow disk or a blocked VPN route parks the calling
        thread forever, and a worker that hangs looks exactly like a worker with
        nothing to do. Long-running calls (``_reindex``, snapshot) pass their own.
        """

        kwargs: dict[str, Any] = {"auth": self.auth}

        if ndjson and data:
            kwargs.update(
                {
                    "headers": {"Content-type": "application/x-ndjson"},
                    "data": data,
                }
            )
        elif data:
            kwargs.update(
                {
                    "headers": {"Content-type": "application/json"},
                    "data": json.dumps(data),
                }
            )

        if EnvironmentSettings.ES_DISABLE_VERIFY_SSL:
            kwargs["verify"] = False

        response = requests.post(self.url, timeout=timeout, **kwargs)

        if not response.ok:
            logger.warning(response.text)

        return decode_response(response), response.status_code

    def put(
        self,
        data: bool | dict = False,
        refresh: bool = False,
        timeout: int = 60,
    ) -> tuple[dict, Any]:
        """put data to es"""

        # self.url is this wrapper's base path. Rebinding it here instead of
        # appending in place keeps a reused wrapper from accumulating
        # "?refresh=true" on every call.
        url = f"{self.url}/?refresh=true" if refresh else self.url

        kwargs: dict[str, Any] = {
            "json": data,
            "auth": self.auth,
        }

        if EnvironmentSettings.ES_DISABLE_VERIFY_SSL:
            kwargs["verify"] = False

        response = requests.put(url, timeout=timeout, **kwargs)

        if not response.ok:
            logger.warning(response.text)
            logger.warning(data)
            raise ValueError("failed to add item to index")

        return decode_response(response), response.status_code

    def delete(
        self,
        data: bool | dict = False,
        refresh: bool = False,
        print_error: bool = True,
        timeout: int = 60,
    ) -> tuple[dict, Any]:
        """delete document from es"""

        url = f"{self.url}/?refresh=true" if refresh else self.url

        kwargs: dict[str, Any] = {"auth": self.auth}

        if data:
            kwargs["json"] = data

        if EnvironmentSettings.ES_DISABLE_VERIFY_SSL:
            kwargs["verify"] = False

        response = requests.delete(url, timeout=timeout, **kwargs)

        if print_error and not response.ok:
            logger.warning(response.text)

        return decode_response(response), response.status_code


def update_by_query(
    path: str, data: dict, label: str, timeout: int = 300
) -> tuple[int, bool]:
    """post an update_by_query and never report a partial write as success

    ES answers 200 for a run that timed out or hit per-document failures, which
    means some documents were never touched. Reading ``updated`` alone turns
    "done" into "done to 12% of what you asked for". Returns ``(updated, partial)``
    so the caller can surface the flag instead of guessing.
    """
    response, status = ElasticWrap(path).post(data, timeout=timeout)
    if status != 200 or not isinstance(response, dict):
        logger.warning(
            f"[{label}] update_by_query failed: status {status} {str(response)[:300]}"
        )
        return 0, False

    failures = response.get("failures") or []
    partial = bool(response.get("timed_out")) or bool(failures)
    if partial:
        logger.info(
            f"[{label}] PARTIAL update: timed_out={response.get('timed_out')} "
            f"failures={len(failures)} updated={response.get('updated', 0)}"
        )
    return response.get("updated", 0), partial


class IndexPaginate:
    """use search_after to go through whole index
    kwargs:
    - size: int, overwrite DEFAULT_SIZE
    - keep_source: bool, keep _source key from es results
    - callback: obj, Class implementing run method callback for every loop
    - task: task object to send notification
    - total: int, total items in index for progress message
    - timeout: int, overwrite timeout in get request
    - pit_keep_alive: int, overwrite pit valid
    """

    DEFAULT_SIZE = 500

    def __init__(self, index_name, data, **kwargs):
        self.index_name = index_name
        self.data = data
        self.pit_id = False
        self.empty_index = False
        self.kwargs = kwargs

    def get_results(self):
        """get all results, add task and total for notifications"""
        self.get_pit()
        if self.empty_index:
            # An index that has never been created holds no documents. Opening a
            # point-in-time on it is a 404, which is not a failure of the caller.
            return []
        self.validate_data()
        all_results = self.run_loop()
        self.clean_pit()
        return all_results

    def get_pit(self):
        """get pit for index"""
        keep_alive = self.kwargs.get("pit_keep_alive", 15)
        path = f"{self.index_name}/_pit?keep_alive={keep_alive}m"
        response, status = ElasticWrap(path).post()
        # The id was read with response["id"], so an ES error came back as KeyError --
        # a crash with no statement of what the cluster said.
        self.pit_id = (response or {}).get("id")
        if not self.pit_id:
            if status == 404 and INDEX_MISSING_ERROR in str(response):
                # first run, index not created yet
                self.empty_index = True
                return
            raise ValueError(
                f"could not open a point-in-time search on {self.index_name} "
                f"(http {status}): {str(response)[:200]}"
            )

    def validate_data(self):
        """add pit and size to data"""
        if not self.data:
            self.data = {}

        if "query" not in self.data.keys():
            self.data.update({"query": {"match_all": {}}})

        if "sort" not in self.data.keys():
            self.data.update({"sort": [{"_doc": {"order": "desc"}}]})

        self.data["size"] = self.kwargs.get("size") or self.DEFAULT_SIZE
        self.data["pit"] = {"id": self.pit_id, "keep_alive": "15m"}

    def run_loop(self):
        """loop through results until last hit

        The status of each page is checked. Discarding it meant an Elasticsearch error
        in the middle of a scan -- an expired point-in-time, a circuit breaker, a shard
        failure -- came back with no hits, which this loop read as "that was the end of
        the index". A backup then packed a truncated dump, the validator counted it as
        valid, and a restore wrote the partial set over the only copy of the metadata.
        """
        all_results = []
        counter = 0
        while True:
            get_kwargs = {"data": self.data}
            if timeout_overwrite := self.kwargs.get("timeout"):
                get_kwargs.update({"timeout": timeout_overwrite})

            response, status = ElasticWrap("_search").get(**get_kwargs)
            if status != 200:
                if status == 404 and INDEX_MISSING_ERROR in str(response):
                    # the index has never been created; that is an empty index, not a
                    # failed scan
                    break
                raise ValueError(
                    f"scan of {self.index_name} failed at page {counter} "
                    f"(http {status}): {str(response)[:200]}"
                )

            all_hits = ((response or {}).get("hits") or {}).get("hits") or []
            if not all_hits:
                break

            for hit in all_hits:
                if self.kwargs.get("keep_source"):
                    all_results.append(hit)
                else:
                    all_results.append(hit["_source"])

            if self.kwargs.get("callback"):
                self.kwargs.get("callback")(
                    all_hits, self.index_name, counter=counter
                ).run()

            if self.kwargs.get("task"):
                logger.info(f"{self.index_name}: processing page {counter}")
                self._notify(len(all_results))

            counter += 1

            # update search_after with last hit data
            self.data["search_after"] = all_hits[-1]["sort"]

        return all_results

    def _notify(self, processed):
        """send notification on task"""
        total = self.kwargs.get("total")
        # total is 0 for an empty index; dividing by it raised inside the task
        progress = processed / total if total else 0
        index_clean = self.index_name.removeprefix("ta_").title()
        message = [f"Processing {index_clean}s {processed}/{total}"]
        self.kwargs.get("task").send_progress(message, progress=progress)

    def clean_pit(self):
        """delete pit from elastic search"""
        ElasticWrap("_pit").delete(data={"id": self.pit_id})
