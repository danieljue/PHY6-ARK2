"""backfill required playlist fields missing from <=0.4.x archives

Same class of bug as ta_backfill_channel_tabs: 0.6.0's PlaylistSerializer declares fields
that the 0.4.x indexer never wrote, and no migration in 0.6.0 backfills them, so
/api/playlist/<id>/ raises KeyError and returns HTTP 500.

playlist_sort_order is a ChoiceField(["top", "bottom"]) that upstream itself defaults to
"top" at index time (playlist/src/index.py), so that is the faithful value to use.

Idempotent: only documents actually missing a field are touched.
"""

from common.src.es_connect import ElasticWrap
from django.core.management.base import BaseCommand

# defaults mirror what upstream writes when creating these documents
DEFAULTS = {
    "playlist_sort_order": "top",  # see playlist/src/index.py
    "playlist_type": "regular",
    "playlist_entries": [],
    "playlist_active": True,
    "playlist_subscribed": False,
}


class Command(BaseCommand):
    """backfill playlist fields required by 0.6.0 but never written by 0.4.x"""

    help = "backfill required ta_playlist fields on archives upgraded from <=0.4.x"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="count without writing"
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]

        missing = {}
        for field in DEFAULTS:
            response, _ = ElasticWrap("ta_playlist/_count").get(
                data={"query": {"bool": {"must_not": [{"exists": {"field": field}}]}}}
            )
            count = response.get("count") or 0
            if count:
                missing[field] = count
                self.stdout.write(f"  {field:22} missing on {count}")

        if not missing:
            self.stdout.write(self.style.SUCCESS("nothing missing, nothing to do"))
            return
        if dry_run:
            self.stdout.write(self.style.WARNING("dry run: nothing written"))
            return

        for field, _count in missing.items():
            data = {
                "query": {"bool": {"must_not": [{"exists": {"field": field}}]}},
                "script": {
                    "source": f"if (!ctx._source.containsKey('{field}')) "
                    f"ctx._source.{field} = params.v",
                    "lang": "painless",
                    "params": {"v": DEFAULTS[field]},
                },
            }
            response, _ = ElasticWrap("ta_playlist/_update_by_query?refresh=true").post(
                data=data
            )
            if isinstance(response, tuple):
                response = response[0]
            self.stdout.write(
                f"  backfilled {field:22} -> {response.get('updated')} docs "
                f"(failures {len(response.get('failures') or [])})"
            )

        # NOTE: an empty array reads back as "missing" to Elasticsearch's exists query,
        # so playlist_entries may still report a small count. The key is present.
        left = {}
        for field in DEFAULTS:
            response, _ = ElasticWrap("ta_playlist/_count").get(
                data={"query": {"bool": {"must_not": [{"exists": {"field": field}}]}}}
            )
            count = response.get("count") or 0
            if count:
                left[field] = count
        self.stdout.write(f"still reported missing: {left or 'none'}")
