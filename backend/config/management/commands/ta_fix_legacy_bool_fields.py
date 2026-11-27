"""fix booleans written where a list or string is expected (archives from <=0.4.x)

0.4.5 stored `false` for "no value" in several embedded channel fields. 0.6.0's
ChannelSerializer declares channel_tags as a ListField(required=False), so a bool makes
DRF do `for item in False` and raise TypeError: 'bool' object is not iterable — an HTTP 500
on every video page whose embedded channel carries it. channel_description is a CharField
and silently renders the string "False" instead, which is wrong data rather than a crash.

Upstream's 0.5.9 migrations remove `false` from channel_{banner,thumb,tvart}_url but never
touched channel_tags or channel_description, so these survived the upgrade.

Removing the key is the faithful fix: both fields are required=False upstream, and upstream
itself pops channel_description rather than blanking it. Idempotent.
"""

from common.src.es_connect import ElasticWrap
from django.core.management.base import BaseCommand

# (index, field): remove the field wherever it holds a bool
TARGETS = [
    ("ta_channel", "channel_tags"),
    ("ta_channel", "channel_description"),
    ("ta_video", "channel.channel_tags"),
    ("ta_video", "channel.channel_description"),
]


def _count(index, field):
    """count docs holding a bool in `field`

    A bool inside a keyword-mapped list field is not matchable with a term query (ES never
    indexes it), so fall back to a match query. The update script itself is type-guarded,
    so a loose candidate query cannot damage documents that hold real values.
    """
    response, _ = ElasticWrap(f"{index}/_count").get(
        data={"query": {"term": {field: False}}}
    )
    count = response.get("count") or 0
    if count:
        return count
    fallback, _ = ElasticWrap(f"{index}/_count").get(
        data={"query": {"match": {field: "false"}}}
    )
    return fallback.get("count") or 0


class Command(BaseCommand):
    """remove booleans where 0.6.0 expects a list or a string"""

    help = "fix bool-typed legacy fields that make video serialisation raise"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        found = {}
        for index, field in TARGETS:
            count = _count(index, field)
            if count:
                found[(index, field)] = count
                self.stdout.write(f"  {index:12} {field:34} holds false on {count}")

        if not found:
            self.stdout.write(self.style.SUCCESS("nothing to fix"))
            return
        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("dry run: nothing written"))
            return

        for (index, field), _counted in found.items():
            parent, _, leaf = field.rpartition(".")
            if parent:
                guard = (
                    f"ctx._source.containsKey('{parent}') && "
                    f"ctx._source.{parent} != null && "
                    f"ctx._source.{parent}.containsKey('{leaf}') && "
                    f"ctx._source.{parent}.{leaf} instanceof Boolean"
                )
                source = f"if ({guard}) {{ ctx._source.{parent}.remove('{leaf}') }}"
            else:
                guard = (
                    f"ctx._source.containsKey('{field}') && "
                    f"ctx._source.{field} instanceof Boolean"
                )
                source = f"if ({guard}) {{ ctx._source.remove('{field}') }}"

            # pick the query that actually matched: bool-safe term, else the match fallback
            term_count, _ = ElasticWrap(f"{index}/_count").get(
                data={"query": {"term": {field: False}}}
            )
            query = (
                {"term": {field: False}}
                if (term_count.get("count") or 0) > 0
                else {"match": {field: "false"}}
            )
            data = {"query": query, "script": {"source": source, "lang": "painless"}}
            response, _ = ElasticWrap(f"{index}/_update_by_query?refresh=true").post(
                data=data
            )
            if isinstance(response, tuple):
                response = response[0]
            self.stdout.write(
                f"  fixed {index}.{field:34} -> {response.get('updated')} docs "
                f"(failures {len(response.get('failures') or [])})"
            )

        remaining = {f"{i}.{f}": _count(i, f) for i, f in TARGETS}
        leftovers = {k: v for k, v in remaining.items() if v}
        self.stdout.write(f"still holding false: {leftovers or 'none'}")
