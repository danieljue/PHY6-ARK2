"""A duplicated HTTP method on an API view is a silent bug.

Python takes the last definition, so a second ``def get`` on the same class quietly
replaces the first: the route keeps answering, just not with the code you wrote. It cost
a working read side once already - the endpoint returned the queue listing instead of the
state that was asked for, and nothing anywhere said so.

This walks the API views and fails if any of them defines the same HTTP method twice.
"""

import inspect
import re

import pytest

from common import views

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


def _api_view_classes():
    for _name, obj in inspect.getmembers(views, inspect.isclass):
        if obj.__module__ != views.__name__:
            continue
        if not any(callable(getattr(obj, method, None)) for method in HTTP_METHODS):
            continue
        yield obj


def test_no_api_view_defines_a_method_twice():
    """a shadowed handler answers requests with the wrong body and raises nothing"""
    duplicates = []

    for view in _api_view_classes():
        source = inspect.getsource(view)
        for method in HTTP_METHODS:
            pattern = rf"^\s+def {method}\(self"
            found = len(re.findall(pattern, source, flags=re.MULTILINE))
            if found > 1:
                duplicates.append(f"{view.__name__}.{method} appears {found} times")

    assert not duplicates, "duplicated handlers: " + "; ".join(duplicates)


def test_the_transcribe_get_answers_both_question_shapes():
    """?video_id= asks about one video; without it, the queue is listed"""
    source = inspect.getsource(views.TranscribeView.get)
    assert "video_id" in source, "the single-video read side is missing"
    assert "pending" in source, "the queue listing was lost in the merge"


@pytest.mark.parametrize("method", HTTP_METHODS)
def test_every_view_method_is_reachable(method):
    """a handler defined only on a base class still counts as present"""
    for view in _api_view_classes():
        handler = getattr(view, method, None)
        if handler is None:
            continue
        assert callable(handler), f"{view.__name__}.{method} is not callable"
