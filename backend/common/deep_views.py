"""PHY6: deep-search endpoints -- what was said, and what was said about it.

Two reads that the existing /api/search/ never covered:

  GET /api/said/?q=...             search 10.4 M caption fragments, each hit carrying
                                   the second it was said and a player deep link
  GET /api/comments/search/?q=...  search 110 k comment threads by text, author, or
                                   uploader, ranked by likes

Both are read-only, both go through ApiBaseView's auth, and both report *how* they
found what they found (the relaxation rung / the scan size) rather than presenting a
guess as a fact.
"""

import logging

from common.src import deepsearch
from common.src.es_connect import ElasticWrap
from common.views_base import ApiBaseView
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.response import Response

logger = logging.getLogger(__name__)


def _bounded(request, name, default, low, high):
    """Read an int query param inside [low, high], falling back on anything odd."""
    try:
        value = int(request.GET.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(low, min(value, high))


def _truthy(request, name):
    return (request.GET.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


class SaidView(ApiBaseView):
    """GET /api/said/?q=how do I set valve lash

    Searches the caption index and returns the moments, best first, each with
    ``start_seconds`` and a ``link`` that opens the player there. The relaxation ladder
    is explicit: the response says whether the hits came from a phrase match, all the
    words, or only some of them, so a loose answer never looks like a strict one.
    """

    @extend_schema(
        responses={200: OpenApiResponse(description="caption hits with timestamps")},
    )
    def get(self, request):
        """search captions, return timestamps and deep links"""
        text = (request.GET.get("q") or "").strip()
        if not text:
            return Response({"message": "no q specified"}, status=400)

        lang = request.GET.get("lang") or None
        video_id = request.GET.get("video") or None
        channel_id = request.GET.get("channel") or None
        limit = _bounded(request, "limit", 20, 1, 100)

        relax = (request.GET.get("relax") or "").strip() or None
        if relax and relax not in deepsearch.RELAXATIONS:
            return Response(
                {"message": f"relax must be one of {list(deepsearch.RELAXATIONS)}"},
                status=400,
            )
        ladder = [relax] if relax else list(deepsearch.RELAXATIONS)

        used = None
        data = {}
        hits = []
        for rung in ladder:
            query = deepsearch.said_query(
                text,
                rung,
                lang=lang,
                video_id=video_id,
                channel_id=channel_id,
                size=max(limit * 4, 40),
            )
            data, status = ElasticWrap("ta_subtitle/_search").get(
                data=query, timeout=30
            )
            if status != 200:
                return Response(
                    {"error": "caption search failed", "status": status}, status=502
                )
            hits = ((data.get("hits") or {}).get("hits")) or []
            used = rung
            if hits:
                break

        shaped = deepsearch.collapse_fragments(
            [
                deepsearch.shape_said_hit(h.get("_source") or {}, h.get("_score"))
                for h in hits
            ]
        )[:limit]

        total = (data.get("hits") or {}).get("total") or {}
        total_value = total.get("value") if isinstance(total, dict) else total

        return Response(
            {
                "query": text,
                "relaxation": used,
                "count": len(shaped),
                "total_fragments": total_value or 0,
                "hits": shaped,
            }
        )


class CommentsSearchView(ApiBaseView):
    """GET /api/comments/search/?q=carburetor&min_likes=10

    Elasticsearch finds the candidate videos; the exact per-comment match is finished
    in Python because ``comment_comments`` is an object, not nested -- an ES filter on
    author and text can otherwise match two different comments in the same thread.
    """

    @extend_schema(
        responses={200: OpenApiResponse(description="comment hits with video titles")},
    )
    def get(self, request):
        """search comments by text/author, ranked by likes"""
        text = (request.GET.get("q") or "").strip()
        author = (request.GET.get("author") or "").strip() or None
        if not text and not author:
            return Response({"message": "need q or author"}, status=400)

        video_id = request.GET.get("video") or None
        uploader_only = _truthy(request, "uploader")
        min_likes = _bounded(request, "min_likes", 0, 0, 10**7)
        limit = _bounded(request, "limit", 20, 1, 100)
        scan = _bounded(request, "videos", 40, 1, 200)

        body = deepsearch.comments_query(
            text or author,
            author=author,
            video_id=video_id,
            uploader_only=uploader_only,
            size=scan,
        )
        data, status = ElasticWrap("ta_comment/_search").get(data=body, timeout=30)
        if status != 200:
            return Response(
                {"error": "comment search failed", "status": status}, status=502
            )

        docs = ((data.get("hits") or {}).get("hits")) or []
        found = []
        for doc in docs:
            source = doc.get("_source") or {}
            for comment in deepsearch.select_comments(
                source.get("comment_comments"),
                text=text or None,
                author=author,
                uploader_only=uploader_only,
                min_likes=min_likes,
                limit=limit,
            ):
                comment["youtube_id"] = source.get("youtube_id")
                comment["link"] = deepsearch.player_link(source.get("youtube_id"))
                found.append(comment)

        found.sort(key=lambda c: c["likes"], reverse=True)
        found = found[:limit]

        titles = {}
        ids = sorted({f["youtube_id"] for f in found if f.get("youtube_id")})
        if ids:
            mget, m_status = ElasticWrap("ta_video/_mget").get(
                data={"ids": ids}, timeout=15
            )
            if m_status == 200:
                for hit in mget.get("docs") or []:
                    if hit.get("found"):
                        titles[hit.get("_id")] = (hit.get("_source") or {}).get("title")
        for comment in found:
            comment["title"] = titles.get(comment.get("youtube_id"))

        return Response(
            {
                "query": text or None,
                "author": author,
                "scanned_videos": len(docs),
                "count": len(found),
                "hits": found,
            }
        )
