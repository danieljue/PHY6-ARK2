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
        block = re.search(r"\.player\s*\{(.*?)\}", _css(), re.S).group(1)

        assert "display: block;" in block
        assert "max-height:" in block

    def test_the_player_releases_its_hold_on_a_narrow_screen(self):
        """A sticky element taller than the viewport traps the scroll; below the breakpoint
        the layout stacks and the stickiness has to go with it."""
        narrow = re.search(
            r"@media \(max-width: 1100px\)\s*\{(.*?)\n\}", _css(), re.S
        ).group(1)

        assert ".watch-media" in narrow
        assert "position: static;" in narrow
