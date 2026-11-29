"""The confirmation gate a destructive action has to pass.

Nothing calls this yet. It exists so that the first delete in the new UI is written
against a mechanism that already refuses the three ways it could go wrong: no preview, a
stale preview, and a preview of a different effect.
"""

import logging

import pytest
from ui.src import destructive
from ui.src.destructive import DestructiveRefused

ACTION = "queue.ignore"
PAYLOAD = {"ids": ["aaaaaaaaaaa", "bbbbbbbbbbb"]}


def test_a_preview_token_confirms_the_effect_it_was_issued_for():
    token = destructive.issue_token(ACTION, PAYLOAD)

    destructive.verify_token(token, ACTION, PAYLOAD)  # must not raise


def test_without_a_preview_nothing_is_confirmed():
    with pytest.raises(DestructiveRefused, match="must be previewed"):
        destructive.verify_token(None, ACTION, PAYLOAD)

    with pytest.raises(DestructiveRefused, match="must be previewed"):
        destructive.verify_token("", ACTION, PAYLOAD)


def test_a_token_does_not_transfer_to_a_different_effect():
    token = destructive.issue_token(ACTION, PAYLOAD)

    with pytest.raises(DestructiveRefused, match="payload changed"):
        destructive.verify_token(token, ACTION, {"ids": ["aaaaaaaaaaa"]})

    with pytest.raises(DestructiveRefused, match="payload changed"):
        destructive.verify_token(token, "queue.delete", PAYLOAD)


def test_the_payload_digest_ignores_key_order():
    """A form and a JSON body describe the same ids in different orders; both are the
    same effect, and a token that only works for one of them would be a bug that reads
    as a refusal."""
    token = destructive.issue_token(ACTION, {"ids": ["a"], "reason": "x"})

    destructive.verify_token(token, ACTION, {"reason": "x", "ids": ["a"]})


def test_a_stale_preview_expires(monkeypatch):
    token = destructive.issue_token(ACTION, PAYLOAD, now=1_000)

    with pytest.raises(DestructiveRefused, match="expired"):
        destructive.verify_token(
            token, ACTION, PAYLOAD, now=1_000 + destructive.TOKEN_TTL + 1
        )


def test_a_token_dated_in_the_future_is_refused():
    token = destructive.issue_token(ACTION, PAYLOAD, now=2_000)

    with pytest.raises(DestructiveRefused, match="future"):
        destructive.verify_token(token, ACTION, PAYLOAD, now=1_500)


def test_a_forged_signature_is_refused():
    token = destructive.issue_token(ACTION, PAYLOAD)
    body, _signature = token.rsplit(":", 1)

    with pytest.raises(DestructiveRefused, match="not issued by this archive"):
        destructive.verify_token(body + ":" + "0" * 64, ACTION, PAYLOAD)


def test_garbage_is_refused_rather_than_crashing():
    for token in ("nonsense", "v2:1:abc:def", "v1:::", "v1:abc:def:ghi"):
        with pytest.raises(DestructiveRefused):
            destructive.verify_token(token, ACTION, PAYLOAD)


def test_the_token_is_bound_to_this_archive(settings):
    """A token minted against another instance's SECRET_KEY must not confirm here."""
    token = destructive.issue_token(ACTION, PAYLOAD)
    settings.SECRET_KEY = "a-different-archive"

    with pytest.raises(DestructiveRefused, match="not issued by this archive"):
        destructive.verify_token(token, ACTION, PAYLOAD)


# --- filesystem containment -------------------------------------------------------


def test_a_path_inside_the_media_root_is_allowed(tmp_path):
    root = tmp_path / "media"
    target = root / "UC123" / "abc.mp4"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")

    assert destructive.assert_within(target, root) == target.resolve()


def test_a_path_that_escapes_the_root_is_refused(tmp_path):
    root = tmp_path / "media"
    root.mkdir()

    with pytest.raises(DestructiveRefused, match="outside"):
        destructive.assert_within(root / ".." / "etc" / "passwd", root)

    with pytest.raises(DestructiveRefused, match="outside"):
        destructive.assert_within(root, root)


def test_a_relative_traversal_through_a_real_directory_is_refused(tmp_path):
    """`..` inside a video id is the shape this exists for: the id becomes a filename, and
    one traversal reaches the rest of the volume."""
    root = tmp_path / "media"
    (root / "UC123").mkdir(parents=True)
    (tmp_path / "outside.txt").write_bytes(b"x")

    with pytest.raises(DestructiveRefused):
        destructive.assert_within(root / "UC123" / ".." / ".." / "outside.txt", root)


# --- the audit trail --------------------------------------------------------------


class _Request:
    path = "/v2/queue/ignore/"
    POST = {}
    headers = {}
    user = type("User", (), {"username": "operator", "is_authenticated": True})()


def test_a_refusal_is_written_down(caplog):
    with caplog.at_level(logging.WARNING):
        with pytest.raises(DestructiveRefused):
            destructive.require_confirmation(_Request(), ACTION, PAYLOAD)

    refusals = [r for r in caplog.records if "destructive-attempt" in r.getMessage()]
    assert refusals, "a refused delete must leave a line"
    assert '"outcome": "refused"' in refusals[-1].getMessage()
    assert '"user": "operator"' in refusals[-1].getMessage()


def test_a_confirmed_request_is_written_down(caplog):
    request = _Request()
    request.POST = {destructive.FIELD_NAME: destructive.issue_token(ACTION, PAYLOAD)}

    with caplog.at_level(logging.INFO):
        destructive.require_confirmation(request, ACTION, PAYLOAD)

    lines = [r for r in caplog.records if "destructive-attempt" in r.getMessage()]
    assert lines and '"outcome": "confirmed"' in lines[-1].getMessage()


def test_the_header_form_of_the_token_also_works():
    request = _Request()
    request.headers = {"X-Confirm-Effect": destructive.issue_token(ACTION, PAYLOAD)}

    destructive.require_confirmation(request, ACTION, PAYLOAD)  # must not raise


# --- who the record says asked ---------------------------------------------------------


def test_an_authenticated_attempt_is_recorded_under_the_name_the_model_uses(caplog):
    """The audit line exists to answer "who asked", and it answered "anonymous" for every
    signed-in attempt because this archive's user model is keyed by `name`, not `username`.
    """
    from django.test import RequestFactory

    class Operator:
        name = "op"
        username = ""

        def __init__(self):
            self.is_authenticated = True

        def get_username(self):
            return self.name

    request = RequestFactory().post("/v2/act/ignore/abc/")
    request.user = Operator()

    with caplog.at_level("WARNING"):
        destructive.audit(
            request, "queue.ignore", {"video_id": "abc"}, outcome="refused"
        )

    assert '"user": "op"' in caplog.text
    assert "anonymous" not in caplog.text


def test_a_signed_out_attempt_is_still_anonymous(caplog):
    from django.test import RequestFactory

    class Nobody:
        is_authenticated = False

    request = RequestFactory().post("/v2/act/ignore/abc/")
    request.user = Nobody()

    with caplog.at_level("WARNING"):
        destructive.audit(
            request, "queue.ignore", {"video_id": "abc"}, outcome="refused"
        )

    assert '"user": "anonymous"' in caplog.text
