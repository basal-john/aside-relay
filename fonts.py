"""웹폰트 프록시 + 로컬 캐시.

왜 프록시하나:
  · 윈도우에는 쓸 만한 한글 세리프가 없다. Georgia 에 한글 글리프가 없어서
    한글만 시스템 세리프(바탕체)로 떨어진다 — 이게 "윈도우에서 세리프가 별로"의 정체다.
    해결책은 웹폰트뿐인데,
  · 브라우저가 직접 fonts.googleapis.com 을 때리면 서드파티로 요청이 새어나간다.
    브리지가 대신 받아서 캐시하면 브라우저는 같은 오리진만 보고, 한 번 받은 뒤엔 오프라인에서도 뜬다.

구글 CSS 는 unicode-range 로 쪼갠 @font-face 를 수백 개 담고 있다(Noto Serif KR = 248개).
브라우저는 화면에 실제로 쓰인 글자 범위의 조각(25~42KB)만 내려받는다. 그래서 전부 미러링할 필요가 없다.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from urllib.parse import urljoin

import httpx

import config

log = logging.getLogger("aside-relay.fonts")

CACHE = config.CACHE_DIR / "fonts"
CACHE.mkdir(parents=True, exist_ok=True)

# 구글이 woff2(가장 작은 포맷)를 주도록 최신 크롬 UA 를 쓴다. UA 를 안 주면 ttf 를 준다.
# Wanted Sans uses fixed WOFF2 assets and needs no browser-specific User-Agent.

# 화이트리스트 — 임의 URL 프록시가 되지 않게 정확히 아는 것만 허용한다.
WANTED_SANS_ROOT = ("https://cdn.jsdelivr.net/gh/wanteddev/wanted-sans@v1.0.3/"
                    "packages/wanted-sans/fonts/webfonts/variable/split/")
FAMILIES: dict[str, str] = {
    "wanted-sans": WANTED_SANS_ROOT + "WantedSansVariable.min.css",
    **{font_id: "https://fonts.googleapis.com/css2?family=" + family + "&display=swap"
       for font_id, family in {
           "newsreader": "Newsreader:ital,opsz,wght@0,6..72,400..600;1,6..72,400",
           "instrument-serif": "Instrument+Serif:ital@0;1",
           "inter": "Inter:wght@100..900", "geist": "Geist:wght@100..900",
           "noto-sans-kr": "Noto+Sans+KR:wght@100..900", "noto-serif-kr": "Noto+Serif+KR:wght@200..900",
           "ibm-plex-sans": "IBM+Plex+Sans:wght@100..700", "jetbrains-mono": "JetBrains+Mono:wght@100..800",
           "fira-code": "Fira+Code:wght@300..700", "geist-mono": "Geist+Mono:wght@100..900",
       }.items()},
}

_FONT_ROOTS = (WANTED_SANS_ROOT, *(
    "https://fonts.gstatic.com/s/" + name + "/"
    for name in ("inter", "geist", "notosanskr", "notoserifkr", "ibmplexsans", "jetbrainsmono", "firacode", "geistmono", "newsreader", "instrumentserif")
))
_FONT_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"}
_URL_RE = re.compile(r"url\((https://[^)]+)\)")


def _key(url: str, ext: str) -> Path:
    return CACHE / (hashlib.sha256(url.encode()).hexdigest()[:32] + ext)


# 짧은 id -> 원본 URL. 재기동 후에도 /api/font/file/<id> 가 살아있어야 하므로 디스크에 남긴다.
_INDEX_FILE = CACHE / "index.json"
try:
    _index: dict[str, str] = json.loads(_INDEX_FILE.read_text())
except Exception:
    _index = {}


async def css(client: httpx.AsyncClient, font_id: str) -> str:
    """폰트 CSS 를 받아 폰트 파일 URL 을 브리지 경유 경로로 바꿔서 돌려준다."""
    url = FAMILIES.get(font_id)
    if not url:
        return "/* system font — no webfont */"
    cached = _key(url if font_id == "wanted-sans" else url + _FONT_HEADERS["User-Agent"], ".css")
    if cached.exists():
        text = cached.read_text()
    else:
        r = await client.get(url, timeout=20, headers=_FONT_HEADERS, follow_redirects=True)
        r.raise_for_status()
        text = r.text
        cached.write_text(text)

    def sub(m: re.Match) -> str:
        url = m.group(1)
        return f"url(/api/font/file/{_register(url)})"

    # jsDelivr 쪽은 `../../../` 같은 상대경로를 쓴다. 문자열로 이어붙이면 깨지므로 urljoin 으로 푼다.
    text = re.sub(r"""url\((?!https?:|data:)['"]?([^)'"]+)['"]?\)""",
                  lambda m: f"url({urljoin(url, m.group(1))})", text)
    return _URL_RE.sub(sub, text)


def _register(url: str) -> str:
    fid = hashlib.sha256(url.encode()).hexdigest()[:24]
    if _index.get(fid) != url:
        _index[fid] = url
        try:
            _INDEX_FILE.write_text(json.dumps(_index))
        except OSError:
            log.warning("font index write failed")
    return fid


async def file(client: httpx.AsyncClient, fid: str) -> tuple[bytes, str] | None:
    url = _index.get(fid)
    if not url or not url.startswith(_FONT_ROOTS):
        return None
    ext = ".woff2" if url.endswith(".woff2") else ".bin"
    cached = _key(url, ext)
    if cached.exists():
        return cached.read_bytes(), "font/woff2"
    r = await client.get(url, timeout=30, follow_redirects=True)
    r.raise_for_status()
    cached.write_bytes(r.content)
    log.info("font cached %s (%dB)", url.rsplit("/", 1)[-1][:24], len(r.content))
    return r.content, r.headers.get("content-type", "font/woff2")
