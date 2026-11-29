"""`GET /v2/integrity/`: does the archive still match what it claims. Staff only.

Four sections, each with its own read and its own failure line, in the shape the status
page set: a failed read is a 503 that names the read, the other sections still render,
and a number that could not be read prints `unknown` -- never `0`.

    Counts          one `_count` per counted index, plus the added-since count
    Mapping drift   one `_mapping` per live `ta_*` index, against the template
    Shards/aliases  `_cluster/health` and one `_alias` for every index at once
    The fence       no read at all: the protected names, and why they are protected

Everything here reads. The page never emits a removal: drift is stated, not acted on.
"""

from __future__ import annotations

import logging

from django.http import HttpResponseForbidden
from django.shortcuts import render
from ui.src import integrity
from ui.views import ShellView

logger = logging.getLogger(__name__)

TEMPLATE = "ui/integrity/page.html"


def _read(label: str, fetch, *args):
    """Run one read and, if it fails, say which one broke. Returns (data, failure)."""
    try:
        data, code = fetch(*args)
    except Exception as error:  # a stalled cluster, a non-JSON body, a dead connection
        logger.warning(f"[ui] integrity page: {label} read failed: {error}")
        return None, f"The {label} read failed: {error}"
    if code != 200:
        logger.warning(f"[ui] integrity page: {label} read failed with status {code}")
        return None, f"The {label} read failed (status {code})"
    return data, None


class IntegrityView(ShellView):
    """The integrity page. Staff only, GET only, every read named if it fails."""

    http_method_names = ["get", "head", "options"]

    def dispatch(self, request, *args, **kwargs):
        # The same two lines the gate draws: `ShellView` sends an anonymous visitor to the
        # login page, and a signed-in non-administrator is refused here, before any read.
        if request.user.is_authenticated and not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can see the archive's integrity"
            )
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        failures: list[str] = []

        # --- counts, against the recorded baseline ------------------------------------
        baseline, baseline_notice = integrity.load_baseline()
        if baseline_notice:
            failures.append(baseline_notice)

        live_counts: dict = {}
        added_counts: dict = {}
        epoch = integrity.baseline_epoch((baseline or {}).get("taken") or "")
        for index, date_field, _label in integrity.COUNTED:
            # `_count` and `_added` name their own failures; they return (value, failure)
            # rather than (data, code), so they are called directly, not through `_read`.
            count, failure = integrity._count(index)
            if failure:
                failures.append(failure)
            live_counts[index] = count
            added, added_failure = integrity._added(index, date_field, epoch)
            if added_failure:
                failures.append(added_failure)
            added_counts[index] = added

        # --- mapping drift, against the template --------------------------------------
        live_mappings: dict = {}

        alias_data, alias_failure = _read("alias", integrity.aliases_response)
        if alias_failure:
            failures.append(alias_failure)

        live_index_names = sorted(
            name
            for name in (alias_data or {})
            if isinstance(name, str) and name.startswith("ta_")
        )
        for index in live_index_names:
            mapping, failure = _read(
                f"{index} mapping", integrity.mapping_response, index
            )
            if failure:
                failures.append(failure)
            live_mappings[index] = mapping

        # --- cluster health ------------------------------------------------------------
        health_data, health_failure = _read(
            "Elasticsearch health", integrity.health_response
        )
        if health_failure:
            failures.append(health_failure)

        counts = integrity.count_rows(live_counts, added_counts, baseline)
        drift = integrity.drift_rows(live_mappings)
        aliases = integrity.alias_rows(alias_data or {})
        context = {
            "failures": failures,
            "baseline_notice": baseline_notice,
            "counts": counts,
            "drift": drift,
            "aliases": aliases,
            "health": integrity.health_words(health_data) if health_data else None,
            "health_failure": health_failure,
            "fence": integrity.fence_rows(),
        }

        response = render(request, TEMPLATE, context)
        if failures:
            # The page still renders: what it could read is shown, what it could not is
            # named, and the status code says one of the reads refused.
            response.status_code = 503
        return response
