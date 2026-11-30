"""Capture current shell screenshots for the README.

Uses the real Chrome (channel="chrome"), a minted session cookie, and no password:

    ARK2_BASE=http://archive.lan:8000 ARK2_SESSION=<sessionid> \\
        uv run --with playwright python tools/shots.py

No host is baked in: the base URL and the UI prefix come from the environment, so this file
carries no deployment's address and works against any instance. The prefix is a variable
because the shell lives under /v2/ until the cutover moves it to the root.
"""

import os
import re
import sys
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

BASE = os.environ.get("ARK2_BASE", "http://localhost:8000").rstrip("/")
SID = os.environ["ARK2_SESSION"]
PREFIX = os.environ.get("ARK2_UI_PREFIX", "/v2").rstrip("/")
HOST = urlparse(BASE).hostname or "localhost"
OUT = os.path.join("assets", "v2")

SHOTS = [
    # Home is a page again: the newest downloads, the reader's continue strip when
    # the store has positions, and -- grid view by default -- posters served from
    # this archive's own cache.
    ("home", f"{PREFIX}/"),
    ("find", f"{PREFIX}/find/?q=torque"),
    ("queue", f"{PREFIX}/queue/"),
    ("library", f"{PREFIX}/library/"),
    ("channels", f"{PREFIX}/channels/"),
    ("status", f"{PREFIX}/status/"),
    ("logs", f"{PREFIX}/logs/"),
    ("asr", f"{PREFIX}/asr/"),
]


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    made = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=1,
            reduced_motion="reduce",
        )
        ctx.add_cookies(
            [
                {
                    "name": "sessionid",
                    "value": SID,
                    "domain": HOST,
                    "path": "/",
                }
            ]
        )
        page = ctx.new_page()
        for name, path in SHOTS:
            resp = page.goto(BASE + path, wait_until="load", timeout=45000)
            page.wait_for_timeout(600)
            status = resp.status if resp else "?"
            title = page.title()
            # A login wall would show the auth form; refuse to save that as a screenshot.
            if "/auth" in page.url or "Sign in" in title:
                print(f"SKIP {name}: landed on login ({page.url})", file=sys.stderr)
                continue
            body_len = len(page.inner_text("body"))
            target = os.path.join(OUT, f"{name}.png")
            page.screenshot(path=target, full_page=False)
            size = os.path.getsize(target)
            made.append((name, status, body_len, size, title))
            print(f"{name}: http={status} text={body_len}B file={size // 1024}KB")

        # One video page: take the first real link the find screen produced.
        page.goto(BASE + f"{PREFIX}/find/?q=torque", wait_until="load", timeout=45000)
        hrefs = page.eval_on_selector_all(
            "a[href*='/video/']", "els => els.map(e => e.getAttribute('href'))"
        )
        vid = None
        for href in hrefs or []:
            m = re.search(r"/video/([A-Za-z0-9_-]{6,})/", href or "")
            if m:
                vid = m.group(1)
                break
        if vid:
            page.goto(f"{BASE}{PREFIX}/video/{vid}/", wait_until="load", timeout=45000)
            page.wait_for_timeout(900)
            # The player fills the first screen and the point of the page is further down:
            # the cue list, where every line is a link that starts playback at that second.
            # Scroll so the transcript heading sits near the top of the frame.
            page.evaluate("""() => {
                    const ol = document.querySelector('ol.transcript');
                    if (ol) {
                        const y = ol.getBoundingClientRect().top + window.scrollY - 150;
                        window.scrollTo(0, y);
                    }
                }""")
            page.wait_for_timeout(400)
            target = os.path.join(OUT, "video.png")
            page.screenshot(path=target, full_page=False)
            cues = page.eval_on_selector_all(
                "ol.transcript li.cue", "els => els.length"
            )
            print(
                f"video ({vid}): cues={cues} text={len(page.inner_text('body'))}B "
                f"file={os.path.getsize(target) // 1024}KB"
            )
            made.append(("video", 200, cues, os.path.getsize(target), vid))
        else:
            print("no video link found on the find screen", file=sys.stderr)

        ctx.close()
        browser.close()

    print(f"\ncaptured {len(made)} of {len(SHOTS) + 1}")
    return 0 if len(made) >= len(SHOTS) - 1 else 1


if __name__ == "__main__":
    raise SystemExit(main())
