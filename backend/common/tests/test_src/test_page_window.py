"""from + size is a wall at 10,000 results, and hitting it is a 400, not a 502.

Asking for one page past the window used to become an Elasticsearch error the endpoint
reported as a broken service. Both paging paths -- the composed query and the page
parameter -- have to stay inside the window and say so when a request cannot.
"""

from unittest.mock import Mock

import pytest
from common.src.index_generic import Pagination
from common.src.querybuild import MAX_RESULT_WINDOW, QueryError, build_query
from django.http import QueryDict
from rest_framework.exceptions import ValidationError

BASE = {"term": {"vid_type": "videos"}}


def test_a_page_that_fits_is_untouched():
    body = build_query({**BASE, "from": 9800, "size": 200})
    assert body["from"] == 9800
    assert body["size"] == 200


def test_the_default_page_size_at_a_deep_offset_is_refused():
    """from 9990 + the default size 20 is 20 results past the wall."""
    with pytest.raises(QueryError) as err:
        build_query({**BASE, "from": 9990})

    assert "beyond the 10000 window" in str(err.value)


def test_a_page_past_the_window_names_the_page_and_the_wall():
    with pytest.raises(QueryError) as err:
        build_query({**BASE, "from": 9900, "size": 200})

    message = str(err.value)
    assert "page 50" in message
    assert "beyond the 10000 window" in message
    assert "9900" in message and "200" in message


def test_from_at_the_wall_with_one_hit_is_refused():
    with pytest.raises(QueryError, match="10000 window"):
        build_query({**BASE, "from": 10000, "size": 1})


def test_a_count_only_query_may_sit_at_the_wall():
    """Size 0 asks for no documents, so there is no window to exceed."""
    body = build_query({**BASE, "from": 10000, "size": 0})
    assert body["from"] == 10000
    assert body["size"] == 0


def test_the_window_is_elasticsearchs_default():
    assert MAX_RESULT_WINDOW == 10000


def _pagination(monkeypatch, page, page_size):
    """build Pagination without loading persisted user settings"""
    monkeypatch.setattr(
        "django.http.request.settings",
        Mock(DATA_UPLOAD_MAX_NUMBER_FIELDS=1000),
    )
    config = Mock()
    config.return_value.get_value.return_value = page_size
    monkeypatch.setattr("common.src.index_generic.UserConfig", config)
    request = Mock()
    request.GET = QueryDict(f"page={page}", encoding="utf-8")
    return Pagination(request)


def test_the_page_parameter_cannot_ask_past_the_window(monkeypatch):
    with pytest.raises(ValidationError):
        _pagination(monkeypatch, 999, 25)


def test_a_clamped_last_page_stops_exactly_at_the_window(monkeypatch):
    pagination = _pagination(monkeypatch, 40, 250).pagination
    assert pagination["page_from"] + pagination["page_size"] <= Pagination.MAX_RESULTS
