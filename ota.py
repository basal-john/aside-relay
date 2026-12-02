"""Install ad hoc iPhone builds from the current and previous release slots."""
from __future__ import annotations

import hashlib
import json
import os
import plistlib
import re
from collections import OrderedDict
from collections.abc import Iterator
from html import escape
from pathlib import Path
from threading import Lock
from typing import BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

import config

downloads = APIRouter(prefix="/ota", include_in_schema=False)
_BUILD_FIELDS = ("bundleId", "version", "build", "title", "builtAt", "profileExpires", "sha256")


_digests: OrderedDict[tuple[int, int, int], str] = OrderedDict()
_digest_lock = Lock()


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


def _base_url(slug: str) -> str:
    """Build capability URLs from the owner's configured HTTPS origin."""
    origin = config.PUBLIC_ORIGIN
    if not re.fullmatch(r"https://(?:[a-zA-Z0-9.-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?", origin):
        raise HTTPException(503, "Invalid OTA public origin")
    return f"{origin}/ota/{slug}"


def install() -> HTMLResponse:
    """Render the authenticated install page, including any previous build."""
    current = "<p>No build yet</p>"
    previous = ""
    builds = list(_builds())
    seen = set()
    for slot, data, _ in builds:
        digest = data["sha256"]
        if digest in seen:
            continue
        seen.add(digest)
        url = _base_url(digest[:32]) + "/manifest.plist"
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
def manifest(slug: str) -> Response:
    """Describe the signed package using only the fields needed by the installer."""
    build = _lookup(slug)
    if build is None:
        return Response(status_code=404)
    data, _ = build
    item = {
        "assets": [{"kind": "software-package", "url": _base_url(slug) + "/Aside.ipa"}],
        "metadata": {"kind": "software", "bundle-identifier": data["bundleId"],
                     "bundle-version": data["version"], "title": data["title"]},
    }
    return Response(plistlib.dumps({"items": [item]}), media_type="application/xml",
                    headers={"Cache-Control": "no-store"})


def _digest(stream: BinaryIO, stat: os.stat_result) -> str:
    """Share a digest across requests for the same open-file identity."""
    key = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    with _digest_lock:
        if key not in _digests:
            _digests[key] = hashlib.file_digest(stream, "sha256").hexdigest()
            if len(_digests) > 2:
                _digests.popitem(last=False)
        _digests.move_to_end(key)
        return _digests[key]


class _IpaResponse(StreamingResponse):
    """Own the verified file through response startup, streaming and cancellation."""

    def __init__(self, stream: BinaryIO, size: int):
        """Keep the original file open across release rotation."""
        self.stream = stream
        super().__init__(self._chunks(), media_type="application/octet-stream",
                         headers={"Content-Length": str(size), "Cache-Control": "no-store"})

    def _chunks(self) -> Iterator[bytes]:
        """Release the file on exhaustion or generator close."""
        try:
            while chunk := self.stream.read(64 * 1024):
                yield chunk
        finally:
            self.stream.close()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Also close on a failed send, including disconnects before the first read."""
        with self.stream:
            await super().__call__(scope, receive, send)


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
        stat = os.fstat(stream.fileno())
        if _digest(stream, stat) != data["sha256"]:
            stream.close()
            return Response(status_code=404)
        stream.seek(0)
    except OSError:
        stream.close()
        return Response(status_code=404)
    return _IpaResponse(stream, stat.st_size)
