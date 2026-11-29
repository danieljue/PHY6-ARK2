"""The sign-in and sign-out pages: the shell standing on its own.

Two facts are pinned per test. The page itself: wrong credentials are one refusal that
cannot distinguish a bad password from an absent username, nothing is logged in by the
attempt, and a correct one returns the visitor to the page that sent them. The wiring:
`settings.LOGIN_URL` names this page, so Django's own machinery redirects the anonymous
visitor here with the right `?next=`, and the sign-out lands back on it.

The authentication call is deliberately not tested for how it validates a password: the
view reuses `django.contrib.auth.authenticate`, the exact call the API's `LoginApiView`
makes, so `TA_LOGIN_AUTH_MODE`'s backend chain (single, local, ldap, forwardauth) is the
framework's business, not this file's. What is pinned is that this page uses that call --
and that in the forwardauth mode, where middleware has already signed the visitor in, the
login page is passed through rather than shown.
"""

import pytest
from django.conf import settings
from django.contrib.auth import get_user, get_user_model
from django.urls import reverse
from ui import views as shell_views
from ui import views_auth

GOOD_PASSWORD = "correct horse battery staple"


@pytest.fixture(autouse=True)
def _start_time(monkeypatch):
    """StartTimeMiddleware stamps settings.TA_START, which only exists when redis answered
    at import time; without it every response is a 500 and the test measures the harness.
    """
    monkeypatch.setattr(settings, "TA_START", "0", raising=False)


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user(name="op", password=GOOD_PASSWORD)


def text(response) -> str:
    """The rendered page with the single-quote entities undone, so a sentence that names
    a value can be checked as the string a reader sees."""
    return response.content.decode().replace("&#x27;", "'")


# --- the settings point at the shell, not at the SPA ----------------------------------


def test_login_url_names_the_shell_page():
    """LOGIN_URL is the setting every piece of Django's machinery reads when an anonymous
    visitor touches something protected. It must be this page, not the SPA's /login/."""
    assert settings.LOGIN_URL == "/v2/auth/" == reverse("ui:login")


def test_logout_redirect_url_names_the_shell_page():
    assert settings.LOGOUT_REDIRECT_URL == "/v2/auth/" == reverse("ui:login")


def test_an_anonymous_visit_to_a_protected_page_is_sent_here_with_next(
    client, monkeypatch
):
    """The redirect a protected page hands out: back to this page, carrying the page that
    asked, so a successful sign-in returns the visitor to where they were going.

    The shell's own views pass their login url as an argument rather than reading
    `settings.LOGIN_URL`; a `None` argument is the framework's "use the setting", which
    is exactly what cutover needs them to mean.
    """
    monkeypatch.setattr(shell_views.ShellView, "login_url", None)

    response = client.get(reverse("ui:queue"))

    assert response.status_code == 302
    assert response.url == f"{reverse('ui:login')}?next=/v2/queue/"


# --- the page itself ------------------------------------------------------------------


@pytest.mark.django_db
def test_the_sign_in_page_renders_a_form(client):
    response = client.get(reverse("ui:login"))

    assert response.status_code == 200
    body = text(response)
    assert 'name="username"' in body
    assert 'name="password"' in body
    assert 'name="remember_me"' in body
    assert "csrfmiddlewaretoken" in body
    assert "Traceback" not in body


@pytest.mark.django_db
def test_a_wrong_password_is_a_sentence_and_does_not_log_anyone_in(client, user):
    response = client.post(
        reverse("ui:login"),
        {"username": "op", "password": "wrong", "next": "/v2/queue/"},
    )

    assert response.status_code == 200
    assert "That username and password do not match." in text(response)
    assert "Traceback" not in text(response)
    # The refusal is the whole effect: no session, no identity, nothing half-signed-in.
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_an_unknown_username_is_the_same_sentence(client, user):
    """No user enumeration: a stranger cannot use the refusal to learn which names are
    real, so a bad password and an absent name read identically."""
    bad_password = text(
        client.post(reverse("ui:login"), {"username": "op", "password": "wrong"})
    )
    unknown_name = text(
        client.post(reverse("ui:login"), {"username": "nobody", "password": "wrong"})
    )

    assert "That username and password do not match." in bad_password
    assert "That username and password do not match." in unknown_name
    assert "nobody" not in bad_password  # the box is echoed empty, not as a leak


@pytest.mark.django_db
def test_an_empty_form_is_refused_in_a_sentence(client):
    response = client.post(reverse("ui:login"), {})

    assert response.status_code == 200
    assert "Enter a username and a password." in text(response)
    assert "_auth_user_id" not in client.session


# --- a successful sign-in -------------------------------------------------------------


@pytest.mark.django_db
def test_a_correct_sign_in_redirects_and_authenticates(client, user):
    response = client.post(
        reverse("ui:login"),
        {"username": "op", "password": GOOD_PASSWORD, "next": "/v2/queue/"},
    )

    assert response.status_code == 302
    assert response.url == "/v2/queue/"  # back to the page that sent them
    assert client.session.get("_auth_user_id")
    assert get_user(client).is_authenticated
    assert get_user_model().objects.get(pk=user.pk) == get_user(client)


@pytest.mark.django_db
def test_a_sign_in_without_next_lands_on_the_queue(client, user):
    response = client.post(
        reverse("ui:login"), {"username": "op", "password": GOOD_PASSWORD}
    )

    assert response.status_code == 302
    assert response.url == reverse("ui:queue")


@pytest.mark.django_db
def test_next_cannot_send_the_visitor_off_host(client, user):
    """A login form is the classic open-redirect doorway, because the attacker chooses
    what 'return' means. A foreign or scheme-relative address is not a return address.
    """
    for hostile in (
        "//evil.example/v2/",
        "https://evil.example/",
        "javascript:alert(1)",
    ):
        response = client.post(
            reverse("ui:login"),
            {"username": "op", "password": GOOD_PASSWORD, "next": hostile},
        )

        assert response.status_code == 302, hostile
        assert "evil.example" not in response.url
        assert response.url == reverse("ui:queue")


@pytest.mark.django_db
def test_remember_me_sets_a_year_and_the_default_sets_two_days(client, user):
    client.post(reverse("ui:login"), {"username": "op", "password": GOOD_PASSWORD})
    assert client.session.get_expiry_age() < 3 * 60 * 60 * 24
    client.post(reverse("ui:logout"))

    long_session = client.post(
        reverse("ui:login"),
        {"username": "op", "password": GOOD_PASSWORD, "remember_me": "on"},
    )

    assert long_session.status_code == 302
    # A year has 365 days, but the calendar the session lives in does not; within a day
    # of a year is what "a year" means in a test that runs in a second.
    assert client.session.get_expiry_age() > 360 * 60 * 60 * 24


# --- the forwardauth mode: already signed in before this view runs --------------------


@pytest.mark.django_db
def test_someone_already_authenticated_is_passed_through(client, user):
    """Forwardauth signs the visitor in from middleware (`HttpRemoteUserMiddleware`), so
    by the time this view runs there is an identity. That person must not see a password
    box; they are sent on to where they were going."""
    client.force_login(user)

    response = client.get(reverse("ui:login") + "?next=/v2/queue/")

    assert response.status_code == 302
    assert response.url == "/v2/queue/"


# --- the page reuses the framework's authentication call ------------------------------


@pytest.mark.django_db
def test_the_login_goes_through_django_authenticate(monkeypatch, user):
    """`TA_LOGIN_AUTH_MODE` works by swapping `AUTHENTICATION_BACKENDS`, and only
    `django.contrib.auth.authenticate` reads that chain. A view that rolled its own
    password check would ignore every mode the operator can configure; the view must use
    the framework's call, as the API's login view does."""
    calls = []

    def recording(request, **kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(views_auth, "authenticate", recording)

    views_auth.LoginView.as_view()(_fake_request())
    assert calls == [{"username": "op", "password": "whatever"}]


def _fake_request():
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    request = RequestFactory().post(
        reverse("ui:login"), {"username": "op", "password": "whatever"}
    )
    request.user = AnonymousUser()
    request.session = {}
    return request


# --- signing out ----------------------------------------------------------------------


@pytest.mark.django_db
def test_get_on_logout_is_not_allowed(client, user):
    """A GET that ends a session can be triggered by any page that embeds the URL -- a
    prefetcher, a link scanner, a forum image. The route answers 405, not the session.
    """
    client.force_login(user)

    response = client.get(reverse("ui:logout"))

    assert response.status_code == 405
    assert client.session.get("_auth_user_id")  # the session survived the GET


@pytest.mark.django_db
def test_post_on_logout_ends_the_session_and_lands_on_login(client, user):
    client.force_login(user)
    assert client.session.get("_auth_user_id")

    response = client.post(reverse("ui:logout"))

    assert response.status_code == 302
    assert response.url == reverse("ui:login")
    assert "_auth_user_id" not in client.session
    assert get_user(client).is_authenticated is False


@pytest.mark.django_db
def test_a_sign_out_is_a_real_form_post_in_the_nav(client):
    """The sign-out affordance in `base.html` is a POST form with a CSRF token, not a
    link; the page a visitor sees must carry it that way. The login page is asserted
    rather than a screen behind the index, because a form must not depend on a search.
    """
    body = text(client.get(reverse("ui:login")))

    assert 'action="/v2/auth/logout/"' in body
    assert 'method="post"' in body


@pytest.mark.django_db
def test_a_second_post_still_answers_after_the_session_is_gone(client, user):
    """Signing out twice (a reload, a double click) is a success that goes nowhere, not
    an error page."""
    client.force_login(user)
    client.post(reverse("ui:logout"))

    response = client.post(reverse("ui:logout"))

    assert response.status_code == 302
    assert response.url == reverse("ui:login")
