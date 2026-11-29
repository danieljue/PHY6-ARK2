"""The house mark: the section sign is PHY6's, and the shell must not borrow a logo.

Why this is a test and not a comment: the mark is one line in the base template, one file in
static, and one CSS rule. All three are the kind of thing a refactor drops without noticing,
and the failure is silent -- a header that quietly says "PHY6 ARK2" with no mark, or a favicon
that 404s only on the deployed host because the file it pointed at lived in the React app's
public directory, which is being deleted.

The third test is the one that matters most right now: the theme used to take its logo from
`/img/ark2-mark-*.svg`, served out of `frontend/public/`. That path works today and dies at
the cutover, which is exactly the class of breakage a suite this size should catch before a
user does.
"""

from __future__ import annotations

import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders

MARK = "§"


def test_the_header_carries_the_section_mark():
    base = Path(settings.BASE_DIR) / "ui" / "templates" / "ui" / "base.html"
    html = base.read_text(encoding="utf-8")
    assert 'class="brand-mark"' in html
    assert MARK in html


def test_the_favicon_is_the_mark_and_ships_with_the_shell():
    icon = finders.find("img/ark2-icon.svg")
    assert (
        icon is not None
    ), "the favicon must live in the shell's static, not the SPA's"
    assert MARK in Path(icon).read_text(encoding="utf-8")


def test_the_theme_no_longer_borrows_a_logo_from_the_react_app():
    # The property, not the path: the comment that records why the variables went names the
    # path, so a substring search for "/img/ark2-mark" would fail on its own explanation.
    declared = re.compile(r"--(?:banner|logo)\s*:")
    theme = Path(settings.BASE_DIR) / "ui" / "static" / "ui" / "theme"
    for css in sorted(theme.glob("*.css")):
        text = css.read_text(encoding="utf-8")
        assert not declared.search(
            text
        ), f"{css.name} still declares a logo/banner variable"
