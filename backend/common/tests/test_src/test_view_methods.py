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
from django.conf import settings
from rest_framework.test import APIClient

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


class _Staff:
    """enough of a user for IsAuthenticated, without a session table"""

    id = 1
    is_staff = True
    is_authenticated = True
    is_active = True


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


def test_the_transcribe_get_answers_both_question_shapes(monkeypatch):
    """?video_id= asks about one video; without it, the queue is listed"""
    asked = []

    def pending(limit=50):
        asked.append(("pending", limit))
        return {"count": 1, "requests": [{"youtube_id": "a" * 11}]}

    def video_state(video_id):
        asked.append(("state", video_id))
        return {"video_id": video_id, "state": "requested"}

    monkeypatch.setattr(views.asrqueue, "pending", pending)
    monkeypatch.setattr(views.asrqueue, "video_state", video_state)
    # StartTimeMiddleware stamps every response with settings.TA_START, which settings.py
    # only defines when redis answered at import time; without it every response is a 500
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)

    client = APIClient()
    client.force_authenticate(user=_Staff())

    one = client.get("/api/transcribe/?video_id=" + "a" * 11)
    queue = client.get("/api/transcribe/")

    assert one.json() == {"video_id": "a" * 11, "state": "requested"}
    assert queue.json() == {"count": 1, "requests": [{"youtube_id": "a" * 11}]}
    assert asked == [("state", "a" * 11), ("pending", 50)]


@pytest.mark.parametrize("method", HTTP_METHODS)
def test_every_view_method_is_a_handler_that_takes_a_request(method):
    """a handler inherited from a base class still counts as present

    DRF resolves ``getattr(view, method)`` and calls it with the request. Anything else
    stored under that name - a dict left behind by a refactor, a bare attribute - keeps
    the route registered and only fails when a request arrives, as a 500 on a page
    nobody was watching. So the attribute has to be a function, and it has to accept the
    argument DRF will pass.
    """
    offenders = []
    for view in _api_view_classes():
        raw = inspect.getattr_static(view, method, None)
        if raw is None:
            continue
        # a staticmethod on a DRF view is reached through the instance unbound, so it
        # is called with the request alone; a normal method is called bound
        unbound = isinstance(raw, staticmethod)
        if unbound or isinstance(raw, classmethod):
            raw = raw.__func__
        if not inspect.isfunction(raw):
            offenders.append(f"{view.__name__}.{method} is a {type(raw).__name__}")
            continue
        wanted = 1 if unbound else 2
        params = [
            param
            for param in inspect.signature(raw).parameters.values()
            if param.kind
            in (
                param.POSITIONAL_ONLY,
                param.POSITIONAL_OR_KEYWORD,
                param.VAR_POSITIONAL,
            )
        ]
        if len(params) < wanted:
            offenders.append(
                f"{view.__name__}.{method} takes {len(params)} arguments, needs {wanted}"
            )

    assert not offenders, "unusable handlers: " + "; ".join(offenders)
