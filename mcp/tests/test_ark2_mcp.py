"""The MCP server is testable without an archive: it is a projection of the REST API."""

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import ark2_mcp  # noqa: E402


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


def test_initialize_announces_tools(monkeypatch):
    answer = ark2_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize"})

    assert answer["result"]["serverInfo"]["name"] == ark2_mcp.SERVER_NAME
    assert "tools" in answer["result"]["capabilities"]


def test_notification_has_no_response():
    assert ark2_mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_tools_list_has_schemas():
    tools = ark2_mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]

    names = {tool["name"] for tool in tools}
    assert {"search_transcripts", "get_transcript", "search_comments", "coverage"} <= names
    for tool in tools:
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"


def test_search_transcripts_hits_the_right_endpoint(monkeypatch):
    seen = {}

    def fake_get(path, params=None):
        seen["path"], seen["params"] = path, params
        return {"hits": [], "count": 0}, 200

    monkeypatch.setattr(ark2_mcp, "api_get", fake_get)
    result = ark2_mcp.call_tool("search_transcripts", {"query": "torque spec", "limit": 3})

    assert seen["path"] == "/api/said/"
    assert seen["params"] == {"q": "torque spec", "limit": 3}
    assert "isError" not in result


def test_a_missing_parameter_is_refused_not_forwarded(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("must not call the archive without a query")

    monkeypatch.setattr(ark2_mcp, "api_get", boom)
    result = ark2_mcp.call_tool("search_transcripts", {"query": "   "})

    assert result["isError"] is True


def test_an_http_failure_is_reported_with_the_status(monkeypatch):
    monkeypatch.setattr(ark2_mcp, "api_get", lambda path, params=None: ({"error": "nope"}, 502))
    result = ark2_mcp.call_tool("coverage", {})

    assert result["isError"] is True
    assert "502" in result["content"][0]["text"]


def test_an_unknown_tool_is_an_error_not_a_crash():
    result = ark2_mcp.call_tool("delete_everything", {})

    assert result["isError"] is True


def test_unknown_method_answers_minus_32601():
    answer = ark2_mcp.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/explode"})

    assert answer["error"]["code"] == -32601


def test_transcript_search_precision_is_carried_through(monkeypatch):
    """The agent has to be able to tell an exact second from a chunk start."""
    payload = {
        "count": 1,
        "hits": [{"start": "00:04:31", "precision": "cue", "link": "/video/x?t=271"}],
    }
    monkeypatch.setattr(ark2_mcp, "api_get", lambda path, params=None: (payload, 200))
    result = ark2_mcp.call_tool("search_transcripts", {"query": "barrel nut"})
    text = result["content"][0]["text"]

    assert '"precision": "cue"' in text
    assert "00:04:31" in text
