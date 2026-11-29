"""Render the brand palette as an SVG strip, read out of assets/BRAND.md.

The point is that the image has no independent copy of the numbers: it is derived from the
cheatsheet, and test_brand_palette.py asserts the cheatsheet matches the stylesheets. Change a
colour in the CSS, update BRAND.md, re-run this, and the picture follows.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "assets" / "BRAND.md"
OUT = ROOT / "assets" / "phy6-ark2-palette.svg"

BRAND_ROW = re.compile(r"^\| `(brand-[a-z]+)` \| `(#[0-9a-f]{6,8})` \|")
THEME_ROW = re.compile(
    r"^\| `(--[a-z-]+)` \| `(#[0-9a-f]{6,8})` \| `(#[0-9a-f]{6,8})` \|"
)

W, GAP, PAD = 160, 14, 40
H = 78
INK, MUTED, PAPER = "#e6e8f2", "#8a8f9e", "#0b0d17"


def _fill(hexcode: str) -> tuple[str, str]:
    """#rrggbbaa is not SVG 1.1: split it into an opaque fill plus fill-opacity."""
    if len(hexcode) == 9:
        alpha = int(hexcode[7:9], 16) / 255
        return hexcode[:7], f' fill-opacity="{alpha:.2f}"'
    return hexcode, ""


def _band(title: str, rows: list[tuple[str, str]], y: int) -> tuple[str, int]:
    out = [f'<text x="{PAD}" y="{y}" class="cap">{title}</text>']
    for i, (label, hexcode) in enumerate(rows):
        x = PAD + i * (W + GAP)
        fill, opacity = _fill(hexcode)
        out.append(
            f'<rect x="{x}" y="{y + 14}" width="{W}" height="{H}" rx="6" '
            f'fill="{fill}"{opacity} stroke="#2a2e42" stroke-width="1"/>'
        )
        out.append(f'<text x="{x}" y="{y + H + 32}" class="hex">{hexcode}</text>')
        out.append(f'<text x="{x}" y="{y + H + 48}" class="tok">{label}</text>')
    return "\n  ".join(out), y + H + 74


def main() -> int:
    brand: list[tuple[str, str]] = []
    dark: list[tuple[str, str]] = []
    light: list[tuple[str, str]] = []
    for line in DOC.read_text(encoding="utf-8").splitlines():
        if m := BRAND_ROW.match(line):
            brand.append((m.group(1).removeprefix("brand-"), m.group(2)))
        elif m := THEME_ROW.match(line):
            dark.append((m.group(1), m.group(2)))
            light.append((m.group(1), m.group(3)))
    if not (brand and dark and light):
        print("could not parse BRAND.md tables", file=sys.stderr)
        return 1

    body, y = _band("Brand constants — never themed", brand, 46)
    more, y = _band("Dark theme", dark, y)
    more2, y = _band("Light theme", light, y)
    height = y - 34

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{PAD * 2 + 8 * (W + GAP) - GAP}"
     height="{height}" viewBox="0 0 {PAD * 2 + 8 * (W + GAP) - GAP} {height}">
  <style>
    .cap {{ fill: {INK}; font: 600 15px 'Helvetica Neue', Arial, sans-serif; }}
    .hex {{ fill: {INK}; font: 13px ui-monospace, 'Consolas', monospace; }}
    .tok {{ fill: {MUTED}; font: 9.5px ui-monospace, 'Consolas', monospace; }}
  </style>
  <rect width="100%" height="100%" fill="{PAPER}"/>
  {body}
  {more}
  {more2}
</svg>
"""
    OUT.write_text(svg, encoding="utf-8")
    print(
        f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size} bytes, {len(brand)}+{len(dark)}+{len(light)} swatches)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
