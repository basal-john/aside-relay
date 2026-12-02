#!/usr/bin/env python3
"""Regenerates the Saul portrait icons, iOS launch screens and matching launch layer in web/index.html.

One SVG composition drives both the launch image and the first frame the page paints.
Run with a Python that has Pillow installed and rsvg-convert (Homebrew librsvg) on PATH.
"""
import math
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "web" / "icons"
INDEX = ROOT / "web" / "index.html"

DEVICES = [
    (440, 956, 3), (402, 874, 3), (430, 932, 3), (393, 852, 3), (420, 912, 3), (428, 926, 3),
    (390, 844, 3), (375, 812, 3), (414, 896, 3), (414, 896, 2), (375, 667, 2),
]

THEMES = {
    "light": {"bg": "#ffffff", "ink": "#171717"},
    "dark": {"bg": "#000000", "ink": "#f3f3f3"},
}

STEP = 5.4
FIELD_RADIUS = 5.2
DOT_RADIUS = 0.55
DOT_OPACITY = 0.16
WAVE_PERIOD_S = 1.4


def art(theme: str, attrs: str) -> str:
    """Returns the launch composition in a 100 x 300 box that is cropped to fill any portrait screen.

    A round field of faint dots on the app canvas. Each dot carries the delay of the wave that index.html plays over it,
    so the still image is the first frame of the loading motion.
    """
    c = THEMES[theme]
    cx, cy = 50, 150
    dots = "".join(
        f'<circle class="boot-dot" cx="{round(cx + x * STEP, 2):g}" cy="{round(cy + y * STEP, 2):g}" r="{DOT_RADIUS}" fill="{c["ink"]}" '
        f'opacity="{DOT_OPACITY}" style="animation-delay:{math.hypot(x, y) / FIELD_RADIUS * WAVE_PERIOD_S:.2f}s"/>'
        for y in range(-5, 6)
        for x in range(-5, 6)
        if math.hypot(x, y) <= FIELD_RADIUS
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 300" preserveAspectRatio="xMidYMid slice" {attrs}>'
        f'<rect x="-100" y="-100" width="300" height="500" fill="{c["bg"]}"/>'
        f'{dots}'
        f'</svg>'
    )


def render(svg: str, out: Path) -> None:
    subprocess.run(["rsvg-convert", "-o", str(out)], input=svg.encode(), check=True)


def replace_block(html: str, name: str, body: str) -> str:
    pattern = re.compile(rf"(<!-- {name}:start -->)(.*?)(\s*<!-- {name}:end -->)", re.S)
    html, count = pattern.subn(lambda m: m.group(1) + "\n" + body + m.group(3), html)
    assert count == 1, f"expected one {name} block in index.html, found {count}"
    return html


def write_icons() -> None:
    """Center the portrait on opaque black with extra padding for system masks."""
    with Image.open(Path(__file__).with_name("saul-noir-icon.png")) as source:
        portrait = ImageOps.grayscale(source)
    for name, size, scale in (
        ("apple-touch-icon.png", 180, 0.92),
        ("icon-192.png", 192, 0.92),
        ("icon-512.png", 512, 0.92),
        ("icon-maskable-512.png", 512, 0.78),
    ):
        side = round(size * scale)
        inset = (size - side) // 2
        canvas = Image.new("RGB", (size, size), "black")
        canvas.paste(portrait.resize((side, side), Image.Resampling.LANCZOS), (inset, inset))
        canvas.save(ICONS / name)
        if name == "icon-512.png":
            canvas.save(ICONS / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])


def main() -> None:
    write_icons()
    links = []
    for w, h, dpr in DEVICES:
        pw, ph = w * dpr, h * dpr
        for theme in THEMES:
            name = f"splash-{pw}x{ph}{'' if theme == 'light' else '-dark'}.png"
            render(art(theme, f'width="{pw}" height="{ph}"'), ICONS / name)
            links.append(
                f'    <link rel="apple-touch-startup-image" media="(prefers-color-scheme: {theme}) and (device-width: {w}px) and (device-height: {h}px) '
                f'and (-webkit-device-pixel-ratio: {dpr}) and (orientation: portrait)" href="/icons/{name}" />'
            )
    html = INDEX.read_text()
    html = replace_block(html, "splash", "\n".join(links))
    boot = "\n".join("      " + art(theme, 'class="boot-%s" aria-hidden="true"' % theme) for theme in THEMES)
    html = replace_block(html, "boot", boot)
    INDEX.write_text(html)
    print(f"wrote portrait icons, {len(links)} launch screens and the index.html launch layer")


if __name__ == "__main__":
    main()
