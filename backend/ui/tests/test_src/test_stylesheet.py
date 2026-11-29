"""The stylesheet's own promises, asserted without a browser.

A CSS fault is silent by nature: the browser drops the declaration it cannot parse and paints
something else. That is exactly how the shell spent its first day in the browser's default
serif -- `font-family: var(--main-font, …)`, where `--main-font` is `#eeeeee` in the classic
theme, because the variable is a *colour* that happens to be named "font". Nothing raised;
the page simply looked wrong at arm's length and no test noticed.

These asserts are cheap, and they fail at the place where the mistake is made.
"""

import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

CSS = Path(settings.BASE_DIR, "ui", "static", "ui", "ui.css")


def _css() -> str:
    return CSS.read_text(encoding="utf-8")


def _block(pattern: str, text: str | None = None) -> str:
    """The first match's group 1, or a failure naming the selector it could not find.

    `re.search(...).group(1)` reads fine until a rule is renamed -- then the test dies with
    AttributeError on None, which says nothing about which promise broke.
    """
    match = re.search(pattern, text if text is not None else _css(), re.S)
    assert match, f"no `{pattern}` rule in ui.css"
    return match.group(1)


class TestStylesheet(SimpleTestCase):
    def test_the_reading_font_never_borrows_the_theme_colour(self):
        """`--main-font` is a colour. Naming it in a font stack is invalid CSS, and CSS has
        no way to complain -- it just renders Times. Mentioning it in a comment is fine;
        using it is not."""
        assert "var(--main-font" not in _css()

    def test_the_body_declares_one_system_stack(self):
        text = _css()

        assert "--shell-font: system-ui" in text
        assert "font-family: var(--shell-font);" in text

    def test_the_body_is_sixteen_pixels(self):
        """Under 16 px the phone zooms on the first field and never zooms back (story D1)."""
        body = re.search(r"body\.shell\s*\{(.*?)\}", _css(), re.S).group(1)

        assert "font-size: 16px;" in body
        assert "line-height: 1.5;" in body

    def test_form_controls_are_never_smaller_than_the_text_around_them(self):
        """`font: inherit` is not enough: some browsers keep the UA size on inputs."""
        block = re.search(r"\.filters input,(.*?)\}", _css(), re.S).group(1)

        assert "font-size: 1rem;" in block

    def test_the_player_is_a_block_so_the_words_start_at_the_top(self):
        """The player is a block that fills most of the column and centres itself, so the
        facts strip and the transcript start at the same left edge on every screen. The old
        layout put the transcript beside a sticky player; a transcript *below* the player
        must not stick, so this pins the new invariant instead of the old one."""
        block = _block(r"\.player\s*\{(.*?)\}")

        assert "display: block;" in block
        assert "aspect-ratio: 16 / 9;" in block
        assert "margin: 0 auto;" in block
        # 72% of the column, and never taller than the viewport allows with controls visible.
        assert "min(72%," in block
        assert "62vh" in block

    def test_nothing_in_the_watch_block_is_sticky(self):
        """The rule this replaces: a sticky element taller than the viewport traps the scroll.
        The transcript now sits under the player, so nothing in this layout may stick at any
        width; the narrow breakpoint drops the player to full width instead."""
        watch = _block(r"\.watch\s*\{(.*?)\}")
        media = _block(r"\.watch-media\s*\{(.*?)\}")
        words = _block(r"\.watch-words\s*\{(.*?)\}")

        assert "position: sticky" not in watch
        assert "position: sticky" not in media
        assert "position: sticky" not in words

        narrow = _block(r"@media \(max-width: 1100px\)\s*\{(.*?)\n\}")
        assert ".player" in narrow
        assert "width: 100%;" in narrow
