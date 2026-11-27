"""backfill channel_tabs on archives upgraded from <=0.4.x

0.6.0's ChannelSerializer declares `channel_tabs` as a required ListField, computed by
ChannelIndexer.get_channel_tabs() at index time. Nothing in 0.6.0's migration list adds
it to documents indexed by older versions, so a 0.4.x archive serialises the embedded
channel object with KeyError: 'channel_tabs' and every /api/video/<id>/ request 500s.

Two places need the field:
  * ta_channel docs (the channel itself)
  * ta_video docs, which carry their own frozen copy of the channel object

Tabs are derived from what each channel actually contains (vid_type over ta_video)
rather than flattened to a default, so the embedded copies stay faithful.

Idempotent: only documents missing the field are touched.
"""

from common.src.es_connect import ElasticWrap
from django.core.management.base import BaseCommand
from video.src.constants import VideoTypeEnum

PAGE = 5000


class Command(BaseCommand):
    """backfill channel_tabs on channels and the copies embedded in videos"""

    help = "backfill channel_tabs (required by 0.6.0) on archives upgraded from <=0.4.x"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="count without writing"
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        known = set(VideoTypeEnum.values_known())
        self.stdout.write(f"known video types: {sorted(known)}")

        tabs_by_channel = self._tabs_from_videos(known)
        self.stdout.write(f"channels with videos: {len(tabs_by_channel)}")
        if dry_run:
            self.stdout.write(self.style.WARNING("dry run: nothing written"))
            return

        self._write_channel_docs(tabs_by_channel)
        self._write_video_embeds(tabs_by_channel)
        self._report()

    def _tabs_from_videos(self, known):
        """aggregate vid_type per channel so the tabs reflect reality"""
        data = {
            "size": 0,
            "query": {"match_all": {}},
            "aggs": {
                "by_channel": {
                    "terms": {"field": "channel.channel_id", "size": 20000},
                    "aggs": {"types": {"terms": {"field": "vid_type", "size": 10}}},
                }
            },
        }
        response, _ = ElasticWrap("ta_video/_search").get(data=data)
        buckets = (
            response.get("aggregations", {}).get("by_channel", {}).get("buckets", [])
        )
        out = {}
        for bucket in buckets:
            types = {t["key"] for t in bucket["types"]["buckets"]}
            out[bucket["key"]] = tuple(sorted(t for t in types if t in known)) or (
                "videos",
            )
        return out

    def _write_channel_docs(self, tabs_by_channel):
        lines = []
        for channel_id, tabs in tabs_by_channel.items():
            lines.append(
                '{"update": {"_index": "ta_channel", "_id": "%s"}}' % channel_id
            )
            lines.append(
                '{"script": {"source": "ctx._source.channel_tabs = params.tabs", '
                '"lang": "painless", "params": {"tabs": %s}}}'
                % list(tabs).__repr__().replace("'", '"')
            )
        if not lines:
            return
        result = ElasticWrap("_bulk").post(data="\n".join(lines) + "\n", ndjson=True)
        if isinstance(result, tuple):
            result = result[0]
        self.stdout.write(f"ta_channel bulk: errors={result.get('errors')}")
        # empty channels have no videos to derive from - give them the neutral default
        self._catch_all("ta_channel", "channel_tabs", ["videos"])

    def _write_video_embeds(self, tabs_by_channel):
        groups = {}
        for channel_id, tabs in tabs_by_channel.items():
            groups.setdefault(tabs, []).append(channel_id)
        total = 0
        for tabs, ids in groups.items():
            for start in range(0, len(ids), PAGE):
                batch = ids[start : start + PAGE]
                data = {
                    "query": {
                        "bool": {
                            "filter": [{"terms": {"channel.channel_id": batch}}],
                            # only docs that actually lack the field: keeps a re-run a true no-op
                            "must_not": [{"exists": {"field": "channel.channel_tabs"}}],
                        }
                    },
                    "script": {
                        "source": "if (ctx._source.channel != null) "
                        "{ ctx._source.channel.channel_tabs = params.tabs }",
                        "lang": "painless",
                        "params": {"tabs": list(tabs)},
                    },
                }
                response, _ = ElasticWrap("ta_video/_update_by_query").post(data=data)
                if isinstance(response, tuple):
                    response = response[0]
                total += response.get("updated", 0)
                self.stdout.write(
                    f"  tabs={list(tabs)} batch={len(batch)} updated={response.get('updated')}"
                )
        self.stdout.write(f"ta_video docs rewritten: {total}")
        self._catch_all("ta_video", "channel.channel_tabs", ["videos"])

    def _catch_all(self, index, field, tabs):
        data = {
            "query": {"bool": {"must_not": [{"exists": {"field": field}}]}},
            "script": {
                "source": (
                    f"if (ctx._source.get('{field.split('.')[0]}') != null) "
                    f"{{ ctx._source.{field} = params.tabs }}"
                    if "." in field
                    else "ctx._source.%s = params.tabs" % field
                ),
                "lang": "painless",
                "params": {"tabs": tabs},
            },
        }
        response, _ = ElasticWrap(f"{index}/_update_by_query?refresh=true").post(
            data=data
        )
        if isinstance(response, tuple):
            response = response[0]
        self.stdout.write(
            f"{index} catch-all: updated={response.get('updated')} "
            f"failures={len(response.get('failures') or [])}"
        )

    def _report(self):
        for index, field in (
            ("ta_channel", "channel_tabs"),
            ("ta_video", "channel.channel_tabs"),
        ):
            response, _ = ElasticWrap(f"{index}/_count").get(
                data={"query": {"bool": {"must_not": [{"exists": {"field": field}}]}}}
            )
            self.stdout.write(
                f"{index}: still missing {field} -> {response.get('count')}"
            )
