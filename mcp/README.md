# ARK2 MCP server

A stdio [MCP](https://modelcontextprotocol.io) server over the archive's own REST API. One
file, one dependency (`requests`), no SDK — because the API already validates its inputs and
answers with sentences, so the server only has to name the questions.

## Why it exists

An agent that wants to answer *"what did they say about X, and where"* should not be
scraping YouTube, spending an API quota, or trusting a model's memory of a transcript. It
should ask this archive, get the sentence, the second, and a link a human can check.

## Tools

| Tool | Arguments | Returns |
| --- | --- | --- |
| `search_transcripts` | `query`, `limit` | hits with `start`, `precision` (`cue`/`chunk`), `link` |
| `search_videos` | `query`, `captions` (`with`/`without`) | videos, channels, playlists |
| `get_transcript` | `video_id`, `max_chars` | the track, segmented and timestamped |
| `search_comments` | `q` or `author`, `limit` | comment hits ranked by likes |
| `coverage` | — | captioned vs silent, by source |
| `queue_pacing` | — | hourly allowance, gate state, queue depth |
| `transcribe_request` | `video_id` | queues a local transcription; returns a request id |

`precision` is part of the contract and is passed through untouched: `cue` means the exact
sentence, `chunk` means the phrase is somewhere inside a five-cue passage. A caller that
collapses the two is writing citations that are sometimes twenty seconds wrong.

## Configuration

| Variable | Meaning | Default |
| --- | --- | --- |
| `ARK2_URL` | base URL of the archive | `http://127.0.0.1:8000` |
| `ARK2_TOKEN` | API token value | none |
| `ARK2_TOKEN_FILE` | file holding the token (preferred) | none |
| `ARK2_TIMEOUT` | seconds per request | `60` |

The URL must be one the deployment accepts in `TA_HOST` — a Host header the app does not
allow answers 400 before any of this runs. Use the same URL you would put in a browser.

## Client config

```jsonc
{
  "mcpServers": {
    "ark2": {
      "command": "python",
      "args": ["/path/to/mcp/ark2_mcp.py"],
      "env": {
        "ARK2_URL": "http://archive.lan:8000",
        "ARK2_TOKEN_FILE": "/path/to/ta_token"
      }
    }
  }
}
```

## Testing

```bash
python -m pytest -q mcp/tests        # no archive needed: the HTTP layer is faked
```

To smoke-test against a live archive without a client, feed it JSON lines:

```bash
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' |
  ARK2_URL=http://archive.lan:8000 ARK2_TOKEN_FILE=./token python mcp/ark2_mcp.py
```
