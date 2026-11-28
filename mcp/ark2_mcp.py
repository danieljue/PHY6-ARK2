#!/usr/bin/env python3
"""ARK2 MCP server.

stdio JSON-RPC 2.0 (newline-delimited), no SDK, one dependency: requests. It is a thin
projection of the archive's REST API, deliberately -- the API already validates its inputs
and answers with sentences, so this file only has to name the questions an agent asks.

Configuration (environment):
    ARK2_URL        base URL of the archive, default http://127.0.0.1:8000
    ARK2_TOKEN      API token value
    ARK2_TOKEN_FILE file holding the token (preferred over ARK2_TOKEN)
    ARK2_TIMEOUT    seconds per request, default 60

Run:  python ark2_mcp.py        (the client speaks; nothing is printed to stdout but JSON)
"""

from __future__ import annotations

import json
import os
import sys

import requests

SERVER_NAME = "ark2-archive"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"


def _config() -> tuple[str, str | None, int]:
    base = (os.environ.get("ARK2_URL") or "http://127.0.0.1:8000").rstrip("/")
    token = None
    token_file = os.environ.get("ARK2_TOKEN_FILE")
    if token_file:
        with open(token_file, "r", encoding="utf-8") as handle:
            token = handle.read().strip()
    else:
        token = (os.environ.get("ARK2_TOKEN") or "").strip() or None
    timeout = int(os.environ.get("ARK2_TIMEOUT") or 60)
    return base, token, timeout


def api_get(path: str, params: dict | None = None) -> tuple[dict, int]:
    """GET the archive. Returns (body, status); never raises for an HTTP error."""
    base, token, timeout = _config()
    headers = {"Authorization": f"Token {token}"} if token else {}
    try:
        response = requests.get(
            f"{base}{path}", params=params or {}, headers=headers, timeout=timeout
        )
    except requests.RequestException as exc:
        return {"error": f"could not reach {base}: {exc}"}, 0
    try:
        return response.json(), response.status_code
    except ValueError:
        return {"error": response.text[:500]}, response.status_code


def _text(payload) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}]}


def _failure(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


# --- tools ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "search_videos",
        "description": (
            "Search titles, channels, playlists and comments in the archive. Use this to "
            "find which videos exist on a topic before asking what was said in them."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "words to look for"},
                "captions": {
                    "type": "string",
                    "description": "filter: only videos with captions, or only without",
                    "enum": ["with", "without"],
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "search_transcripts",
        "description": (
            "Search what was SAID in the videos, not their titles. Returns the exact second "
            "each hit was spoken, a link that starts playback there, and whether the second "
            "is exact (cue) or somewhere inside a five-cue passage (chunk). This is the tool "
            "for 'find me the tips and tricks for engine rebuilding'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "phrase or words"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_transcript",
        "description": (
            "The full caption track for one video, split into segments with timestamps. "
            "Cite it with the provided link so a human can jump to the sentence."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_id": {"type": "string", "description": "the youtube id"},
                "max_chars": {"type": "integer", "default": 40000},
            },
            "required": ["video_id"],
        },
    },
    {
        "name": "search_comments",
        "description": (
            "Search comment text or a commenter, ranked by likes. Comments often carry the "
            "part numbers and corrections the video left out."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "words in the comment"},
                "author": {"type": "string", "description": "commenter name"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
        },
    },
    {
        "name": "coverage",
        "description": (
            "How much of the archive a transcript search can actually reach: captioned "
            "versus silent videos, by caption source. Ask this before concluding 'nothing "
            "was said about it' -- the video may simply have no track yet."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "queue_pacing",
        "description": (
            "Whether the archive is acquiring anything right now and why not: hourly "
            "allowance, whether the gate is held, disk floor, queue depth by status."
        ),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "transcribe_request",
        "description": (
            "Ask for a local transcription of a video that has no caption track (streams "
            "usually have none). The request is queued for the GPU worker; it is not "
            "instant and returns a request id, not a transcript."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"video_id": {"type": "string"}},
            "required": ["video_id"],
        },
    },
]


def call_tool(name: str, args: dict) -> dict:
    """Dispatch one tool call. Every path returns a dict, never raises."""
    if name == "search_videos":
        query = (args.get("query") or "").strip()
        if not query:
            return _failure("query is required")
        params = {"query": query}
        if args.get("captions") in ("with", "without"):
            params["captions"] = args["captions"]
        body, status = api_get("/api/search/", params)
        if status != 200:
            return _failure(f"search failed (http {status}): {json.dumps(body)[:300]}")
        return _text(body)

    if name == "search_transcripts":
        query = (args.get("query") or "").strip()
        if not query:
            return _failure("query is required")
        limit = int(args.get("limit") or 10)
        body, status = api_get("/api/said/", {"q": query, "limit": limit})
        if status != 200:
            return _failure(f"transcript search failed (http {status}): {json.dumps(body)[:300]}")
        return _text(body)

    if name == "get_transcript":
        video_id = (args.get("video_id") or "").strip()
        if not video_id:
            return _failure("video_id is required")
        max_chars = int(args.get("max_chars") or 40000)
        body, status = api_get("/api/transcript/", {"video": video_id, "max_chars": max_chars})
        if status != 200:
            return _failure(f"no transcript (http {status}): {json.dumps(body)[:300]}")
        return _text(body)

    if name == "search_comments":
        params = {}
        if (args.get("q") or "").strip():
            params["q"] = args["q"].strip()
        if (args.get("author") or "").strip():
            params["author"] = args["author"].strip()
        if not params:
            return _failure("give q or author")
        params["limit"] = int(args.get("limit") or 20)
        body, status = api_get("/api/comments/search/", params)
        if status != 200:
            return _failure(f"comment search failed (http {status}): {json.dumps(body)[:300]}")
        return _text(body)

    if name == "coverage":
        body, status = api_get("/api/coverage/")
        if status != 200:
            return _failure(f"coverage failed (http {status}): {json.dumps(body)[:300]}")
        return _text(body)

    if name == "queue_pacing":
        body, status = api_get("/api/queue/pacing/")
        if status != 200:
            return _failure(f"pacing failed (http {status}): {json.dumps(body)[:300]}")
        return _text(body)

    if name == "transcribe_request":
        video_id = (args.get("video_id") or "").strip()
        if not video_id:
            return _failure("video_id is required")
        base, token, timeout = _config()
        headers = {"Authorization": f"Token {token}"} if token else {}
        try:
            response = requests.post(
                f"{base}/api/transcribe/",
                json={"video_id": video_id},
                headers=headers,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            return _failure(f"could not reach the archive: {exc}")
        return _text({"status": response.status_code, "body": response.text[:400]})

    return _failure(f"unknown tool: {name}")


# --- JSON-RPC ------------------------------------------------------------------------

def handle(request: dict) -> dict | None:
    """One JSON-RPC request to one response, or None for a notification."""
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }

    if method in ("notifications/initialized", "initialized"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        name = params.get("name") or ""
        arguments = params.get("arguments") or {}
        try:
            result = call_tool(name, arguments)
        except Exception as exc:  # noqa: BLE001 - a tool must not kill the server
            result = _failure(f"{type(exc).__name__}: {exc}")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    if request_id is None:
        return None

    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": -32601, "message": f"unknown method: {method}"},
    }


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            sys.stdout.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "parse error"},
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
            continue

        response = handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
