"""The validation every queue and rule route has to do before it touches Elasticsearch.

Two failure modes are worth a test each:

* a bad query parameter or body must come back as a 400 that names the problem. DRF's
  serializers already answer that way; the risk is a view that reaches for ES first, which
  turns a typo in a URL into a 500 or, worse, into a request that does something.
* the priority route must not act on a request it has not fully validated. "Move the whole
  242k-row queue to the top" is one missing scope away, and the check lives in the view.

The wrapper is replaced at the module boundary and every call is recorded, so "nothing was
written" is an assertion rather than an assumption. No Elasticsearch, no database: the
caller is a plain staff stub, so ``AdminOnly`` passes without a session.
"""

import pytest
from django.conf import settings
from download import views as download_views
from download.src import priority
from rest_framework.test import APIClient

LIST_URL = "/api/download/"
PRIORITY_URL = "/api/download/priority/"
RULE_URL = "/api/download/priority/rules/"


class _Staff:
    """enough of a user for AdminOnly and IsAuthenticated, without a session table"""

    id = 1
    is_staff = True
    is_authenticated = True
    is_active = True


class _Recorder:
    """every Elasticsearch call the view stack makes, in order"""

    def __init__(self):
        self.calls = []
        self.search_reply = ({"hits": {"hits": [], "total": {"value": 0}}}, 200)
        self.rule_hits = []

    def wrap(self, path):
        recorder = self

        class _Call:
            def __init__(self, inner_path):
                self.path = inner_path

            def get(self, data=False, timeout=10, print_error=True):
                recorder.calls.append(("get", self.path))
                return recorder.on_get(self.path)

            def post(self, data=None, ndjson=False, timeout=60):
                recorder.calls.append(("post", self.path))
                if self.path.endswith("_search"):
                    return recorder.on_search(self.path)
                return ({"items": [], "updated": 0}, 200)

            def put(self, data=None, refresh=False, timeout=60):
                recorder.calls.append(("put", self.path))
                return ({"acknowledged": True}, 200)

            def delete(self, data=False, refresh=False, print_error=True, timeout=60):
                recorder.calls.append(("delete", self.path))
                return ({"result": "deleted"}, 200)

        return _Call(path)

    def on_get(self, path):
        if path.endswith("_mapping"):
            return (
                {"ta_download_v2": {"mappings": {"properties": {"dl_priority": {}}}}},
                200,
            )
        return ({}, 404)

    def on_search(self, path):
        if path.startswith(priority.RULE_INDEX):
            return ({"hits": {"hits": self.rule_hits}}, 200)
        return self.search_reply

    def writes(self):
        return [call for call in self.calls if call[0] != "get"]


@pytest.fixture
def api(monkeypatch):
    recorder = _Recorder()
    captures = {"updates": []}

    def update_by_query(path, data, label, timeout=300):
        captures["updates"].append(data)
        return 0, False

    monkeypatch.setattr(priority, "ElasticWrap", recorder.wrap)
    monkeypatch.setattr(priority, "_MAPPING_OK", False)
    monkeypatch.setattr(priority, "update_by_query", update_by_query)
    monkeypatch.setattr(download_views, "ElasticWrap", recorder.wrap)
    # StartTimeMiddleware stamps every response with settings.TA_START, which settings.py
    # only defines when redis answered at import time; without it the middleware turns
    # every status - including the 400s under test - into a 500.
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)

    client = APIClient()
    client.force_authenticate(user=_Staff())
    return client, recorder, captures


def _message(response):
    """the 400 body as one string, keys included

    DRF answers with ``{"<field>": ["why"]}`` and the fork's handler adds ``error``; both
    the field name and the reason are what an operator needs, so the helper keeps both.
    """
    body = response.json()
    if isinstance(body, dict):
        return " ".join(f"{key}: {value}" for key, value in body.items())
    return str(body)


class TestTheListQuery:
    @pytest.mark.parametrize(
        "query,field",
        [
            ("sort=alphabetical", "sort"),
            ("filter=everything", "filter"),
            ("page=0", "page"),
            ("vid_type=podcast", "vid_type"),
        ],
    )
    def test_a_value_outside_the_whitelist_is_a_400(self, api, query, field):
        client, recorder, _captures = api

        response = client.get(f"{LIST_URL}?{query}")

        assert response.status_code == 400
        assert field in _message(response)
        assert recorder.calls == [], "validation must not reach Elasticsearch"

    def test_an_unknown_parameter_is_named_not_ignored(self, api):
        """a parameter the endpoint does not implement must be refused, not dropped: a
        filter that silently does nothing looks like a filter that matched nothing"""
        client, recorder, _captures = api

        response = client.get(f"{LIST_URL}?sort_by=published")

        assert response.status_code == 400
        assert "sort_by" in _message(response)
        assert recorder.calls == []

    def test_a_bad_query_is_attributable_in_the_log(self, api, caplog):
        """a 400 that only logs the path cannot be traced to the parameter that caused
        it - which is how hundreds of them piled up unattributable"""
        client, _recorder, _captures = api

        with caplog.at_level("WARNING", logger="phy6.badrequest"):
            response = client.get(f"{LIST_URL}?sort=alphabetical")

        assert response.status_code == 400
        logged = " ".join(record.getMessage() for record in caplog.records)
        assert "sort=alphabetical" in logged
        assert "not a valid choice" in logged


class TestThePriorityRequest:
    def test_an_unknown_action_is_a_400_before_anything_is_read(self, api):
        client, recorder, _captures = api

        response = client.post(PRIORITY_URL, {"action": "launch"}, format="json")

        assert response.status_code == 400
        assert "action" in _message(response)
        assert recorder.calls == []

    def test_setting_a_value_without_one_says_so(self, api):
        client, recorder, captures = api

        response = client.post(
            PRIORITY_URL, {"action": "set", "ids": ["a" * 11]}, format="json"
        )

        assert response.status_code == 400
        assert "requires a value" in _message(response)
        assert captures["updates"] == []
        assert recorder.writes() == []

    def test_a_value_that_would_look_like_a_bump_is_refused(self, api):
        """ "set" is the rule tier; a value at the bump boundary would make a keyword
        rule outrank an operator's explicit "download this now"""
        client, recorder, captures = api

        response = client.post(
            PRIORITY_URL,
            {"action": "set", "value": priority.BUMP_FLOOR, "ids": ["a" * 11]},
            format="json",
        )

        assert response.status_code == 400
        assert "top" in _message(response)
        assert captures["updates"] == []
        assert recorder.writes() == []

    def test_a_bump_with_no_scope_is_refused(self, api):
        """no ids, no page, no query: that is the whole queue, and the whole queue is
        not what an operator clicked"""
        client, recorder, captures = api

        response = client.post(
            PRIORITY_URL, {"action": "top", "filter": "pending"}, format="json"
        )

        assert response.status_code == 400
        assert "entire queue" in _message(response)
        assert captures["updates"] == []
        assert recorder.writes() == []

    def test_setting_zero_clears_instead_of_claiming_an_update(self, api):
        """priority 0 is what an untouched row carries: stamping it reported a change
        that changed nothing"""
        client, _recorder, captures = api

        response = client.post(
            PRIORITY_URL,
            {"action": "set", "value": 0, "ids": ["a" * 11]},
            format="json",
        )

        assert response.status_code == 200
        assert response.json()["action"] == "clear"
        assert captures["updates"], "the clear must actually be written"
        written = captures["updates"][0]
        assert written["query"]["bool"]["must"][1] == {
            "range": {"dl_priority": {"gt": 0}}
        }
        assert written["script"]["source"].strip() == "ctx._source.dl_priority = 0;"

    def test_a_clear_with_no_scope_still_only_touches_rows_that_carry_a_priority(
        self, api
    ):
        """clearing can only remove ordering, never add work - and it must not rewrite
        the 240k pending rows that carry no priority to change nothing"""
        client, _recorder, captures = api

        response = client.post(PRIORITY_URL, {"action": "clear"}, format="json")

        assert response.status_code == 200
        assert response.json()["action"] == "clear"
        query = captures["updates"][0]["query"]
        assert query["bool"]["must"][1] == {"range": {"dl_priority": {"gt": 0}}}
        assert query["bool"]["must"][0] == {
            "bool": {"must": [{"term": {"status": {"value": "pending"}}}]}
        }

    def test_clearing_every_status_drops_the_match_all(self, api):
        """`filter=all` builds no filter at all, and clear() refuses to send match_all:
        the live range is the scope"""
        client, _recorder, captures = api

        client.post(PRIORITY_URL, {"action": "clear", "filter": "all"}, format="json")

        assert captures["updates"][0]["query"] == {"range": {"dl_priority": {"gt": 0}}}


class TestTheRuleRequest:
    def test_deleting_without_an_id_says_so(self, api):
        client, recorder, _captures = api

        response = client.delete(RULE_URL, {}, format="json")

        assert response.status_code == 400
        assert "id required" in _message(response)
        assert recorder.calls == []

    @pytest.mark.parametrize("rule_id", ["x/../../ta_video", "..", "a b"])
    def test_an_id_that_is_a_path_is_a_400_not_a_delete(self, api, rule_id):
        """the id is concatenated into an Elasticsearch path: on the delete route a dot
        segment is the difference between removing a rule and removing an index"""
        client, recorder, _captures = api

        response = client.delete(RULE_URL, {"id": rule_id}, format="json")

        assert response.status_code == 400
        assert "rule id" in _message(response)
        assert recorder.calls == []

    def test_a_rule_field_the_mapping_does_not_have_is_refused(self, api):
        client, recorder, _captures = api

        response = client.post(
            RULE_URL,
            {"field": "description", "value": "welding"},
            format="json",
        )

        assert response.status_code == 400
        assert "field" in _message(response)
        assert recorder.calls == [], "a rule that cannot match is not worth a read"

    def test_a_rule_with_no_value_is_refused(self, api):
        client, recorder, _captures = api

        response = client.post(RULE_URL, {"field": "title", "value": ""}, format="json")

        assert response.status_code == 400
        assert recorder.calls == []

    def test_saving_a_rule_with_a_path_for_an_id_is_a_400(self, api):
        client, _recorder, _captures = api

        response = client.post(
            RULE_URL,
            {"id": "x/../../ta_video", "field": "title", "value": "welding"},
            format="json",
        )

        assert response.status_code == 400
        assert "rule id" in _message(response)

    def test_the_rule_list_is_returned_with_its_ids(self, api):
        client, recorder, _captures = api
        recorder.rule_hits = [
            {"_id": "r1", "_source": {"label": "welding", "priority": 300}}
        ]

        response = client.get(RULE_URL)

        assert response.status_code == 200
        assert response.json()["rules"] == [
            {"label": "welding", "priority": 300, "id": "r1"}
        ]


def test_sorts_on_a_lazily_created_field_declare_an_unmapped_type():
    """Elasticsearch rejects a sort on a field that is not in the mapping.

    `missing: _last` only covers a field that exists and is null. dl_priority is created by
    priority.ensure_mapping() on first use and dur_seconds only when a row carrying a duration
    is indexed, so on a fresh download index both can be absent -- and then
    GET /api/download/?sort=priority answered 500 instead of sorting.
    """
    risky = {"dl_priority", "dur_seconds"}
    for sort_name, clauses in download_views.QUEUE_SORTS.items():
        for clause in clauses:
            for field, spec in clause.items():
                if field in risky:
                    assert spec.get("unmapped_type") == "long", (sort_name, field)
