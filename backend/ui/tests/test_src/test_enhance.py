"""The shell's script layer: what it is allowed to be, and what it may never become.

The thesis of this UI is that a page is a server-rendered document, not an application. That
holds only while the exception stays an exception, and discipline is not a mechanism. These
tests are the mechanism:

  * exactly the pages that need one ship a <script> (watch: progress heartbeat; queue:
    submit-on-change selects), so a third cannot appear unnoticed;
  * the layer is exactly one file, so nothing can be shipped that no template loads;
  * the scripts have no build step and no imports, so there is nothing to drift out of sync;
  * the layer stays small enough to read in one sitting, measured in bytes not promised;
  * every behaviour is inert without the server's data attributes -- the server names the URL,
    the script never constructs one.

The rendered half of the contract (the attributes are present and the URL resolves) lives in
`test_video.py`, beside the fixtures that render the watch page.
"""

import gzip
from pathlib import Path

import ui

SCRIPT = Path(ui.__file__).parent / "static" / "ui" / "enhance.js"
STATIC_UI = Path(ui.__file__).parent / "static" / "ui"
TEMPLATES = Path(ui.__file__).parent / "templates" / "ui"

#: Raw bytes, summed across every file in the script layer. Generous on purpose: the comments
#: are most of the files and are the reason a stranger can maintain them. A ceiling, not a target.
MAX_RAW_BYTES = 6_000
#: What the layer costs on the wire next to 154 KB of SPA JavaScript. Raised from 2,000 to
#: 2,100 when the fourth behaviour (form[data-autosubmit] select, the queue page's
#: submit-on-change dropdowns) joined: the file measures 4,962 raw / 2,025 gzip with it.
MAX_GZ_BYTES = 2_100

#: Every behaviour is invited by one attribute the server renders. The script must contain
#: these exact gates, in this section order, so a behaviour cannot escape its invitation.
GATES = (
    "video[data-progress-url]",
    "[data-poll-url][data-poll-ms]",
    "form[data-confirm]",
    "form[data-autosubmit] select",
)

#: The named entry points of the new behaviours, so a rename is a deliberate test edit.
BEHAVIOURS = ("startPoll", "autoSubmit")


def _js_files() -> list[Path]:
    return sorted(STATIC_UI.rglob("*.js"))


def test_the_script_exists_where_the_page_points_at_it():
    assert SCRIPT.is_file(), f"the watch page links ui/enhance.js, missing at {SCRIPT}"


def test_the_layer_is_exactly_one_file():
    """Only one template loads a script; a second file would be shipped and never run."""
    names = [path.name for path in _js_files()]
    assert names == ["enhance.js"], names


def test_the_layer_stays_inside_a_size_a_person_can_read():
    raw = sum(path.stat().st_size for path in _js_files())
    gz = sum(
        len(gzip.compress(path.read_bytes(), compresslevel=9, mtime=0))
        for path in _js_files()
    )
    assert raw < MAX_RAW_BYTES, f"{raw} bytes raw (ceiling {MAX_RAW_BYTES})"
    assert gz < MAX_GZ_BYTES, f"{gz} bytes gzipped (ceiling {MAX_GZ_BYTES})"


def test_there_is_no_build_step_to_drift():
    """No imports, no require, no bundler syntax: the browser loads these files as written."""
    for path in _js_files():
        source = path.read_text(encoding="utf-8")
        for forbidden in (
            "import ",
            "require(",
            "export ",
            "process.env",
            "node_modules",
        ):
            assert (
                forbidden not in source
            ), f"{forbidden!r} in {path.name} means a toolchain; there is none"


def test_it_renders_nothing_and_keeps_no_state():
    """It may report a fact and swap server markup; it may not build markup or hold a cache."""
    for path in _js_files():
        source = path.read_text(encoding="utf-8")
        for forbidden in (
            "innerHTML",
            "insertAdjacentHTML",
            "document.write",
            "localStorage",
            "sessionStorage",
        ):
            assert (
                forbidden not in source
            ), f"{forbidden!r} in {path.name} is rendering or state"


def test_only_the_pages_that_need_it_ship_a_script():
    """A second <script> is a design decision, and it has to edit this test to happen.

    Two pages carry the layer now: the watch page for the progress heartbeat, and the
    queue page since its filter chips became submit-on-change selects (the operator's
    ask: one dropdown per control that refreshes on change). Both still link the one
    file, and every behaviour in it stays inert without its data- attribute.
    """
    with_script = sorted(
        path.relative_to(TEMPLATES).as_posix()
        for path in TEMPLATES.rglob("*.html")
        if "<script" in path.read_text(encoding="utf-8")
    )
    assert with_script == ["queue/page.html", "video/page.html"], with_script


def test_the_base_template_never_gains_one():
    base = (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert "<script" not in base


def test_every_behaviour_is_invited_by_its_attribute():
    """Inert unless invited: each behaviour sits behind its documented gate, in order."""
    source = SCRIPT.read_text(encoding="utf-8")
    marks = [source.index(gate) for gate in GATES]
    assert marks == sorted(marks), f"behaviour gates out of order: {GATES}"
    # The one timer in the layer belongs to the polling gate; nothing else may poll.
    assert source.index("setInterval") > marks[1]


def test_the_new_behaviours_are_named():
    source = SCRIPT.read_text(encoding="utf-8")
    for name in BEHAVIOURS:
        assert name in source, f"behaviour {name!r} renamed or gone"
