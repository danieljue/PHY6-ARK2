"""The shell's one script: what it is allowed to be, and what it may never become.

The thesis of this UI is that a page is a server-rendered document, not an application. That
holds only while the exception stays an exception, and discipline is not a mechanism. These
tests are the mechanism:

  * exactly one template ships a <script>, so a second one cannot appear unnoticed;
  * the script has no build step and no imports, so there is nothing to drift out of sync;
  * it stays small enough to read in one sitting, measured in bytes rather than promised;
  * it is inert without the server's data attributes -- the server names the URL, the script
    never constructs one.

The rendered half of the contract (the attributes are present and the URL resolves) lives in
`test_video.py`, beside the fixtures that render the watch page.
"""

import gzip
from pathlib import Path

import ui

SCRIPT = Path(ui.__file__).parent / "static" / "ui" / "enhance.js"
TEMPLATES = Path(ui.__file__).parent / "templates" / "ui"

#: Raw bytes. Generous on purpose: the comments are most of the file and are the reason a
#: stranger can maintain it. The number is a ceiling, not a target.
MAX_RAW_BYTES = 6_000
#: What it costs on the wire next to 154 KB of SPA JavaScript.
MAX_GZ_BYTES = 2_000


def _source() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def test_the_script_exists_where_the_page_points_at_it():
    assert SCRIPT.is_file(), f"the watch page links ui/enhance.js, missing at {SCRIPT}"


def test_it_stays_inside_a_size_a_person_can_read():
    raw = SCRIPT.stat().st_size
    gz = len(gzip.compress(SCRIPT.read_bytes(), compresslevel=9, mtime=0))
    assert raw < MAX_RAW_BYTES, f"{raw} bytes raw (ceiling {MAX_RAW_BYTES})"
    assert gz < MAX_GZ_BYTES, f"{gz} bytes gzipped (ceiling {MAX_GZ_BYTES})"


def test_there_is_no_build_step_to_drift():
    """No imports, no require, no bundler syntax: the browser loads this file as written."""
    source = _source()
    for forbidden in ("import ", "require(", "export ", "process.env", "node_modules"):
        assert (
            forbidden not in source
        ), f"{forbidden!r} means a toolchain; there is none"


def test_it_renders_nothing_and_keeps_no_state():
    """It may report a fact; it may not build markup or hold a cache."""
    source = _source()
    for forbidden in (
        "innerHTML",
        "insertAdjacentHTML",
        "localStorage",
        "sessionStorage",
    ):
        assert forbidden not in source, f"{forbidden!r} is rendering or client state"


def test_only_one_page_in_the_shell_ships_a_script():
    """A second <script> is a design decision, and it has to edit this test to happen."""
    with_script = sorted(
        str(path.relative_to(TEMPLATES))
        for path in TEMPLATES.rglob("*.html")
        if "<script" in path.read_text(encoding="utf-8")
    )
    assert with_script == ["video/page.html"], with_script


def test_the_base_template_never_gains_one():
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert "<script" not in base
