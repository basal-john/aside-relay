"""Install ad hoc iPhone builds from the current and previous release slots."""
from __future__ import annotations

import hashlib
import json
import plistlib
import re
from collections.abc import Iterator
from functools import partial
from html import escape
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

import config

downloads = APIRouter(prefix="/ota", include_in_schema=False)
_BUILD_FIELDS = ("bundleId", "version", "build", "title", "builtAt", "profileExpires", "sha256")


def _builds() -> Iterator[tuple[str, dict, Path]]:
    """Yield complete builds from the two published slots, in install order."""
    root = config.OTA_DIR.resolve()
    for slot in ("current", "previous"):
        try:
            directory = (root / slot).resolve(strict=True)
            directory.relative_to(root)
            ipa = directory / "Aside.ipa"
            metadata = directory / "build.json"
            if ipa.is_symlink() or metadata.is_symlink() or not ipa.is_file():
                continue
            data = json.loads(metadata.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and data[k] for k in _BUILD_FIELDS):
                continue
            data["sha256"] = data["sha256"].lower()
            if re.fullmatch(r"[0-9a-f]{64}", data["sha256"]):
                yield slot, data, ipa
        except (OSError, ValueError, RuntimeError):
            continue


def _lookup(slug: str) -> tuple[dict, Path] | None:
    """Match only the truncated SHA-256 of a published build."""
    if re.fullmatch(r"[0-9a-f]{32}", slug):
        for _, data, ipa in _builds():
            if data["sha256"][:32] == slug:
                return data, ipa
    return None


def _base_url(request: Request, slug: str) -> str:
    """Build an HTTPS capability URL using the public proxy authority."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    host = host.partition(",")[0].strip()
    if not re.fullmatch(r"(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?", host):
        raise HTTPException(400, "Invalid host")
    return f"https://{host}/ota/{slug}"


def install(request: Request) -> HTMLResponse:
    """Render the authenticated install page, including any previous build."""
    current = "<p>No build yet</p>"
    previous = ""
    for slot, data, _ in _builds():
        url = _base_url(request, data["sha256"][:32]) + "/manifest.plist"
        href = "itms-services://?action=download-manifest&amp;url=" + quote(url, safe="")
        if slot == "previous":
            previous = f'<p><a href="{href}">Install previous build</a></p>'
            continue
        fields = (("Version", "version"), ("Build", "build"), ("Built at", "builtAt"),
                  ("Profile expires", "profileExpires"))
        details = "".join(f"<dt>{label}</dt><dd>{escape(data[key])}</dd>" for label, key in fields)
        current = f'<dl>{details}</dl><a class="install" href="{href}">Install</a>'

    assets = config.BASE_DIR / "web/dist/assets"
    css = "".join(f'<link rel="stylesheet" href="/assets/{quote(p.name)}">' for p in sorted(assets.glob("index-*.css")))
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Install Aside</title>{css}<style>
html, body {{ overflow: auto; height: auto }}
body {{ margin: 0; background: var(--canvas, white); color: var(--text, black); font-family: var(--font-sans, system-ui) }}
main {{ max-width: 28rem; margin: 8vh auto; padding: 1.5rem }}
dl {{ display: grid; grid-template-columns: auto 1fr; gap: .75rem 1rem }}
dt {{ color: var(--muted, dimgray) }}
dd {{ margin: 0; overflow-wrap: anywhere }}
.install {{ display: inline-block; padding: .8rem 1.4rem; border-radius: .75rem;
  background: var(--text, black); color: var(--canvas, white); text-decoration: none }}
a:focus-visible {{ outline: 2px solid var(--primary, Highlight) }}
@media (prefers-color-scheme: dark) {{
  html {{ --canvas: black; --text: rgb(243 243 243); --muted: rgb(153 153 153); color-scheme: dark }}
}}
</style></head><body><main><h1>Install Aside</h1>{current}{previous}</main></body></html>""",
                        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@downloads.get("/{slug}/manifest.plist")
def manifest(request: Request, slug: str) -> Response:
    """Describe the signed package using only the fields needed by the installer."""
    build = _lookup(slug)
    if build is None:
        return Response(status_code=404)
    data, _ = build
    item = {
        "assets": [{"kind": "software-package", "url": _base_url(request, slug) + "/Aside.ipa"}],
        "metadata": {"kind": "software", "bundle-identifier": data["bundleId"],
                     "bundle-version": data["version"], "title": data["title"]},
    }
    return Response(plistlib.dumps({"items": [item]}), media_type="application/xml",
                    headers={"Cache-Control": "no-store"})


@downloads.get("/{slug}/Aside.ipa")
def package(slug: str) -> Response:
    """Verify and stream one open file so slot rotation cannot substitute a new build."""
    build = _lookup(slug)
    if build is None:
        return Response(status_code=404)
    data, path = build
    try:
        stream = path.open("rb")
    except OSError:
        return Response(status_code=404)
    try:
        if hashlib.file_digest(stream, "sha256").hexdigest() != data["sha256"]:
            stream.close()
            return Response(status_code=404)
        size = stream.seek(0, 2)
        stream.seek(0)
    except OSError:
        stream.close()
        return Response(status_code=404)
    return StreamingResponse(iter(partial(stream.read, 64 * 1024), b""), media_type="application/octet-stream",
                             headers={"Content-Length": str(size), "Cache-Control": "no-store"},
                             background=BackgroundTask(stream.close))
