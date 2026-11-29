"""The palette has one source, and the stylesheets, the fallbacks and the swatch strip must
agree with it.

Why this is a test and not a comment: the theme is a handful of custom properties, a fallback
copy of them in ui.css, a table in assets/BRAND.md and a generated swatch strip. Every one of
those can be edited alone, and the failure is invisible -- a hue nudged in dark.css leaves the
documented hex a lie, a refreshed stylesheet leaves the swatch strip showing last month's
colours, and a fallback left on the old palette only shows up when the theme fails to load,
which is exactly when nobody is looking. None of it breaks a page, so nothing catches it except
a test that compares the copies.

The strip is asserted against the same numbers as the stylesheets because it is generated from
the docs: if someone edits the table and forgets to re-run tools/palette.py, this fails rather
than shipping a picture that disagrees with the product.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders

BRAND_ROW = re.compile(r"^\| `(brand-[a-z]+)` \| `(#[0-9a-f]{6,8})` \|")
THEME_ROW = re.compile(
    r"^\| `(--[a-z-]+)` \| `(#[0-9a-f]{6,8})` \| `(#[0-9a-f]{6,8})` \|"
)
CSS_VAR = re.compile(r"(--[a-z-]+):\s*(#[0-9a-f]{6,8})")
FALLBACK = re.compile(r"var\((--[a-z-]+),\s*(#[0-9a-f]{6,8})\)")

# The palette the shell wore before the hero was sampled. Its absence is the proof that the
# fallbacks were migrated rather than left behind.
RETIRED = ("#01202e", "#032a3d", "#4a6b7c", "#d4664a")


def _repo_root() -> Path | None:
    base = Path(settings.BASE_DIR)
    for candidate in (base, base.parent):
        if (candidate / "assets" / "BRAND.md").is_file():
            return candidate
    return None


@pytest.fixture(scope="module")
def doc() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    root = _repo_root()
    if root is None:
        pytest.skip("assets/BRAND.md is not mounted in this environment")
    brand: dict[str, str] = {}
    dark: dict[str, str] = {}
    light: dict[str, str] = {}
    for line in (root / "assets" / "BRAND.md").read_text(encoding="utf-8").splitlines():
        if m := BRAND_ROW.match(line):
            brand[m.group(1)] = m.group(2)
        elif m := THEME_ROW.match(line):
            dark[m.group(1)] = m.group(2)
            light[m.group(1)] = m.group(3)
    assert brand and dark and light, "BRAND.md no longer has parseable palette tables"
    return brand, dark, light


def _theme(name: str) -> dict[str, str]:
    found = finders.find(f"ui/theme/{name}.css")
    assert found, f"theme/{name}.css is not findable through staticfiles"
    return dict(CSS_VAR.findall(Path(found).read_text(encoding="utf-8")))


@pytest.mark.parametrize("name", ["dark", "light"])
def test_the_document_and_the_stylesheet_describe_the_same_variables(
    doc, name: str
) -> None:
    """Neither side may carry a colour the other has never heard of."""
    documented = doc[1] if name == "dark" else doc[2]
    assert set(documented) == set(_theme(name))


@pytest.mark.parametrize("name", ["dark", "light"])
def test_every_documented_hex_is_the_one_the_stylesheet_sets(doc, name: str) -> None:
    documented = doc[1] if name == "dark" else doc[2]
    stylesheet = _theme(name)
    wrong = {
        var: (documented[var], stylesheet[var])
        for var in documented
        if documented[var] != stylesheet.get(var)
    }
    assert not wrong, f"BRAND.md disagrees with theme/{name}.css: {wrong}"


def test_the_fallbacks_in_ui_css_are_the_dark_theme(doc) -> None:
    """A stylesheet that fails to load must degrade to this palette, not to the old one."""
    _, dark, _ = doc
    found = finders.find("ui/ui.css")
    assert found, "ui/ui.css is not findable through staticfiles"
    text = Path(found).read_text(encoding="utf-8")
    fallbacks = dict(FALLBACK.findall(text))
    assert fallbacks, "ui.css no longer carries var() fallbacks at all"
    wrong = {
        var: (value, dark.get(var))
        for var, value in fallbacks.items()
        if var in dark and dark[var] != value
    }
    assert not wrong, f"ui.css falls back to a stale palette: {wrong}"


def test_the_retired_palette_is_gone_from_ui_css() -> None:
    text = Path(finders.find("ui/ui.css")).read_text(encoding="utf-8").lower()
    survivors = [hexcode for hexcode in RETIRED if hexcode in text]
    assert not survivors, f"old palette colours survive in ui.css: {survivors}"


def test_the_house_mark_wears_the_brand_mint(doc) -> None:
    """The mark is the one colour that must not follow the theme."""
    brand, dark, light = doc
    mint = brand["brand-mint"]
    text = Path(finders.find("ui/ui.css")).read_text(encoding="utf-8")
    rule = re.search(r"\.shell-brand \.brand-mark \{([^}]*)\}", text)
    assert rule, "the .brand-mark rule is gone"
    assert mint in rule.group(1), "the mark no longer uses the brand mint"
    assert mint not in (dark["--accent-font-dark"], light["--accent-font-dark"])


def test_the_swatch_strip_shows_every_documented_colour(doc) -> None:
    """tools/palette.py derives the strip from BRAND.md; this proves it was re-run."""
    root = _repo_root()
    if root is None:
        pytest.skip("assets/ does not exist in this environment")
    strip = (root / "assets" / "phy6-ark2-palette.svg").read_text(encoding="utf-8")
    brand, dark, light = doc
    every = {*brand.values(), *dark.values(), *light.values()}
    # #rrggbbaa cannot be written in SVG 1.1, so the strip carries the six-digit fill plus an
    # opacity; compare on the fill, which is what the eye sees.
    missing = [hexcode for hexcode in sorted(every) if hexcode[:7] not in strip]
    assert (
        not missing
    ), f"the swatch strip is stale, missing: {missing}. Run tools/palette.py"
