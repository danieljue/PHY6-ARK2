"""Application settings (/v2/settings/) and per-user preferences (/v2/settings/user/).

Both pages read and write the documents the application already maintains; no new
key namespace exists because of this screen. The application page reads
`ta_config/_doc/appsettings` through `AppConfig()`, fresh per request, and writes
through `AppConfig().update_config` -- the same write path the settings API uses,
so a value saved here is the value the API serves and the downloader reads. The
user page reads and writes `ta_config/_doc/user_<id>` through `UserConfig`, the
same object `/api/user/me/` uses, so a display preference saved here is the one
the SPA's replacement pages and the API both see.

The field tables live in `ui/src/appsettings.py`; this module is the page around
them. The refusals follow the shell's rules: a failed read is a 503 naming the
read, a bad value re-renders the form with the reason and the attempted values and
writes nothing, and read-only mode (`TA_UI_READ_ONLY`) blocks the write through
`ui.src.seatbelt` before anything else. The application settings are staff-only,
matching the other privileged screens; the user settings are each account's own
preferences, so any signed-in user gets theirs and nobody else's.

No JavaScript anywhere: the forms are plain POST-and-redirect.
"""

from __future__ import annotations

import logging

from appsettings.src.config import AppConfig, AppConfigType
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from ui.src import appsettings, seatbelt
from ui.src.appsettings import coerce_post
from ui.views import ShellView
from user.src.user_config import UserConfig

logger = logging.getLogger(__name__)

#: The audit action for the application settings write.
ACTION = "ui.settings_app"

#: The audit action for the per-user write.
USER_ACTION = "ui.settings_user"

#: The POST table for the application form: field name -> (document section,
#: coercer, input kind).
APP_FIELD_TABLE: dict[str, tuple] = {
    key: (section, coercer, kind)
    for section, fields in appsettings.APP_FIELDS.items()
    for key, coercer, kind, _effect in fields
}

#: The POST table for the user form: field name -> ("config", coercer, kind),
#: because the user document stores one flat `config` object.
USER_FIELD_TABLE: dict[str, tuple] = {
    key: ("config", coercer, kind)
    for key, coercer, kind, _effect in appsettings.USER_FIELDS
}


def config_response() -> AppConfigType:
    """One read of the application config document, split out for tests."""
    return AppConfig().config


def user_config_response(user_id) -> dict:
    """One read of a user's config document, split out for tests.

    `UserConfig.__init__` has already made the read, so this hands back what it
    got rather than reading the document a second time. The id is passed through
    exactly as the caller sees it, so the read and the write land on the same
    document.
    """
    manager = UserConfig(user_id)
    return manager._config


def _raw_overrides(raw_post) -> dict[str, str]:
    """The POST body as attempted values for the form, checkboxes included.

    A checkbox the browser did not tick is absent from the body, which the row
    builder reads as off -- the same deal the config document strikes with a
    missing key.
    """
    return {key: raw for key, raw in raw_post.items()}


class AppSettingsView(ShellView):
    """Read the application settings, change the ones the code actually reads.

    `http_method_names` is what the policy audit reads at import time. POST is a
    state change that cannot lose a byte: it rewrites sections of the existing
    config document through the same `update_config` the API uses.
    """

    http_method_names = ["get", "head", "options", "post"]

    def get(self, request):
        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can read the application settings"
            )
        return self._page(request, saved=False)

    def post(self, request):
        # The seatbelt is the first thing a POST meets, so read-only mode blocks the
        # write before the values are even looked at.
        if seatbelt.read_only():
            return seatbelt.refuse(request, ACTION, {"form": "settings_app"})

        if not request.user.is_staff:
            return HttpResponseForbidden(
                "only an administrator can change the application settings"
            )

        config, failure = self._read_config(request)
        if failure:
            return failure

        writes, refusals = coerce_post(APP_FIELD_TABLE, request.POST)
        if refusals:
            return self._render(
                request,
                config=config,
                saved=False,
                refusals=refusals,
                overrides=_raw_overrides(request.POST),
            )

        AppConfig().update_config(writes)
        return redirect("ui:settings_app")

    def _page(self, request, saved: bool):
        config, failure = self._read_config(request)
        if failure:
            return failure
        return self._render(request, config=config, saved=saved, refusals=[])

    def _render(
        self,
        request,
        config: dict | None,
        saved: bool,
        refusals: list[str],
        overrides: dict[str, str] | None = None,
    ):
        return render(
            request,
            "ui/settings/app/application.html",
            {
                "saved": saved,
                "refusals": refusals,
                "rows": appsettings.app_rows(config or {}, overrides),
            },
        )

    def _read_config(self, request):
        """One read of the config document, refused with its name when it fails."""
        try:
            return config_response(), None
        except Exception as error:  # a missing document, an unreachable cluster
            logger.warning(f"[ui] app settings: config read failed: {error}")
            return None, _failed_read(
                request,
                "The config read (ta_config/_doc/appsettings) failed",
                error,
                "ui/settings/app/application.html",
            )


class UserSettingsView(ShellView):
    """Read one account's display preferences and change them.

    These are the signed-in person's own preferences: no staff gate, because the
    document this page writes is `ta_config/_doc/user_<id>` and nobody else's.
    """

    http_method_names = ["get", "head", "options", "post"]

    def get(self, request):
        config, failure = self._read_config(request)
        if failure:
            return failure
        return self._render(request, config=config, saved=False, refusals=[])

    def post(self, request):
        if seatbelt.read_only():
            return seatbelt.refuse(request, USER_ACTION, {"form": "settings_user"})

        config, failure = self._read_config(request)
        if failure:
            return failure

        writes, refusals = coerce_post(USER_FIELD_TABLE, request.POST)
        if refusals:
            return self._render(
                request,
                config=config,
                saved=False,
                refusals=refusals,
                overrides=_raw_overrides(request.POST),
            )

        UserConfig(request.user.id).update_config(to_update=writes["config"])
        return redirect("ui:settings_user")

    def _render(
        self,
        request,
        config: dict | None,
        saved: bool,
        refusals: list[str],
        overrides: dict[str, str] | None = None,
    ):
        return render(
            request,
            "ui/settings/app/user.html",
            {
                "saved": saved,
                "refusals": refusals,
                "rows": appsettings.user_rows(config or {}, overrides),
            },
        )

    @staticmethod
    def _read_config(request):
        """One read of the user's config document, refused with its name."""
        try:
            return user_config_response(request.user.id), None
        except Exception as error:  # a missing document, an unreachable cluster
            logger.warning(f"[ui] user settings: config read failed: {error}")
            return None, _failed_read(
                request,
                f"The config read (ta_config/_doc/user_{request.user.id}) failed",
                error,
                "ui/settings/app/user.html",
            )


def _failed_read(request, sentence: str, error: Exception, template: str):
    """The 503 a failed read gets: the read named, never a page of zeros."""
    response = render(
        request,
        template,
        {"failure": f"{sentence}: {error}", "refusals": [], "rows": []},
    )
    response.status_code = 503
    return response
