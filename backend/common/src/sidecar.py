"""
Shared .info.json sidecar writer.

Both the bulk exporter (``ta_export_sidecars``) and the per-download hook in
``yt_dlp_handler`` import this module, so a sidecar written at download time is
byte-identical to one written by a later bulk run. A sidecar whose content
depends on which code path produced it is worse than none: it makes diffs
meaningless and hides drift.

Layout (yt-dlp conventions, so other tools can read it directly):

    <media_root>/<channel_id>/<youtube_id>.info.json     ta_video document
"""

import json
import os

SCHEMA = 1
MEDIA_ROOT = "/youtube"


def serialize(doc: dict, index: str) -> bytes:
    """document + provenance, deterministic ordering so re-runs are byte-stable"""
    payload = dict(doc)
    payload["_phy6_sidecar"] = {
        "schema": SCHEMA,
        "source_index": index,
        "source_app": "phy6-ark2",
        "note": "exported from the TubeArchivist Elasticsearch index; restore source of truth",
    }
    return json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False).encode(
        "utf-8"
    )


def media_path(rel: str, media_root: str = MEDIA_ROOT) -> str:
    """Join ``rel`` under the media root and refuse anything that escapes it.

    ``media_url`` is built from YouTube metadata -- a channel name is enough to steer it. A
    name containing ".." or leading with "/" would write outside the media root, so the result
    is resolved and checked rather than trusted. Cheap, and the failure is loud.
    """
    root = os.path.abspath(media_root)
    path = os.path.abspath(os.path.join(root, rel.lstrip("/")))
    if path != root and not path.startswith(root + os.sep):
        raise ValueError(f"path escapes the media root: {rel!r}")
    return path


def video_sidecar_path(doc: dict, media_root: str = MEDIA_ROOT):
    """path for a ta_video document, or None when it has no media_url"""
    media_url = doc.get("media_url")
    if not media_url:
        return None
    rel = (
        media_url[:-4] + ".info.json"
        if media_url.endswith(".mp4")
        else media_url + ".info.json"
    )
    return media_path(rel, media_root)


def write_sidecar(path: str, blob: bytes) -> bool:
    """atomic + idempotent. True when written, False when already identical."""
    try:
        with open(path, "rb") as existing:
            if existing.read() == blob:
                return False
    except FileNotFoundError:
        pass

    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(blob)
    os.replace(tmp, path)
    return True


def write_video_sidecar(doc: dict, media_root: str = MEDIA_ROOT) -> bool:
    """write the sidecar for one ta_video document (used per download)"""
    path = video_sidecar_path(doc, media_root)
    if not path:
        return False
    return write_sidecar(path, serialize(doc, "ta_video"))
