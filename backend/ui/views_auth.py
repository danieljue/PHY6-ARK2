"""Authentication -- work package AUTH.

Mounted from `ui/urls.py` at `auth/`. This module deliberately does NOT set `app_name`:
it is inside the shell's `ui` namespace, so its routes are `ui:login` and `ui:logout`
like every other page, and those two names are pinned by the nav's sign-out form and by
`ui/tests/test_src/test_policy.py`.

The views are class-based for the same reason every shell view is: `http_method_names`
is the only place Django records what a view will actually answer, and `ui.src.policy`
audits that attribute when the URLconf loads. Login declares GET+POST (the policy names
`ui:login` in `ALLOWED_NON_SAFE`), logout declares POST only.

Authentication reuses `django.contrib.auth.authenticate`, the exact call the API's
`LoginApiView` makes. That is not a shortcut but the requirement: `TA_LOGIN_AUTH_MODE`
swaps `AUTHENTICATION_BACKENDS` (single/local/ldap/forwardauth), and the backend chain --
not this view -- is where the mode lives. This page would work unchanged under LDAP;
forwardauth never reaches it, because `HttpRemoteUserMiddleware` has already signed the
visitor in before the request gets here, and `get` sends someone already authenticated
straight on to their destination.

The refusal is one sentence that never says which field was wrong: "which password this
deployment uses" and "which username exists here" are leaks of the same kind, and a page
that tells an anonymous stranger which usernames are real has made its own enumeration.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate
from django.contrib.auth import login as sign_in
from django.contrib.auth import logout as sign_out
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View

logger = logging.getLogger(__name__)

#: The same session lifetimes the API's `LoginApiView` sets: two days by default, a year
#: when the box says remember. One source of the numbers, not two that drift.
SEC_IN_DAY = 60 * 60 * 24
SEC_IN_YEAR = SEC_IN_DAY * 365

#: The longest `?next=` this page will honour. A login form is the classic open-redirect
#: doorway, because the attacker supplies the "return" address.
MAX_NEXT_LENGTH = 2048


def _safe_next(request) -> str:
    """The page that sent the visitor here, or the empty string.

    Only a fully qualified path on this host is honoured: `//evil.example` and
    `https://evil.example` are refused by `url_has_allowed_host_and_scheme`, and a
    value longer than anyone needs is treated as a payload rather than a redirect.
    """
    wanted = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if not wanted or len(wanted) > MAX_NEXT_LENGTH:
        return ""
    if not url_has_allowed_host_and_scheme(wanted, allowed_hosts={request.get_host()}):
        return ""
    return wanted


class LoginView(View):
    """Sign in: the shell's front door when no proxy has already opened it."""

    http_method_names = ["get", "head", "options", "post"]

    def _destination(self, request):
        """Where a signed-in visitor goes: back to where they were asked from."""
        back = _safe_next(request)
        if back:
            return HttpResponseRedirect(back)
        return redirect("ui:queue")

    def get(self, request):
        if request.user.is_authenticated:
            # The forwardauth mode signs the visitor in from middleware before this view
            # runs; a person already inside has no business seeing a password box.
            return self._destination(request)
        return _render_login(request, error=None)

    def post(self, request):
        if request.user.is_authenticated:
            return self._destination(request)

        username = (request.POST.get("username") or "").strip()
        password = request.POST.get("password") or ""
        if not username or not password:
            return _render_login(request, error="Enter a username and a password.")

        # The same call the API's login view makes, so the configured backend chain --
        # single, local, ldap, or whatever `TA_LOGIN_AUTH_MODE` selected -- decides.
        user = authenticate(request, username=username, password=password)
        if user is None:
            # One refusal for every cause. It cannot name whether the username or the
            # password was wrong without also telling a guesser which ones exist.
            return _render_login(
                request, error="That username and password do not match."
            )

        remember = (request.POST.get("remember_me") or "").strip()
        lifetime = SEC_IN_YEAR if remember == "on" else SEC_IN_DAY * 2
        request.session.set_expiry(lifetime)
        logger.info(f"[ui] expire session in {request.session.get_expiry_age()} secs")

        sign_in(request, user)
        messages.success(request, f"Signed in as {user.get_username()}.")
        return self._destination(request)


class LogoutView(View):
    """Sign out: POST only, because a GET that ends a session is a link away from abuse.

    The session itself is discarded by `logout()` -- the row, not merely its flag -- so
    a stolen session id cannot be replayed against the shell after the sign-out. The
    visitor is sent to `settings.LOGOUT_REDIRECT_URL`, which is the login page: the one
    screen that is right for someone who has just stopped being anyone.
    """

    http_method_names = ["post", "options"]

    def post(self, request):
        if request.user.is_authenticated:
            logger.info(f"[ui] sign out: {request.user.get_username()}")
        sign_out(request)
        messages.info(request, "You are signed out.")
        return HttpResponseRedirect(settings.LOGOUT_REDIRECT_URL)


def _render_login(request, error: str | None):
    """The sign-in page. A module-level function because both GET and POST render it
    after a refusal, and `render` needs the request either way."""
    return render(
        request,
        "ui/auth/login.html",
        {"error": error, "next": _safe_next(request)},
    )
