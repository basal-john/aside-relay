"""Prove that a suggested work exists. Only its public title and creator ever leave this Mac.

A model's word is never proof. A book, video, podcast episode or article counts only when a live
source lists that title by that creator and its link opens.
"""
from __future__ import annotations

from html import unescape
import ipaddress
import json
import re
import socket
import time
import unicodedata
from urllib.parse import quote, urljoin, urlsplit

import httpx

UA = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36",
    "Accept-Language": "en",
}
TIMEOUT = 12
PAGE_SEC = 25
MAX_PAGE_BYTES = 3_000_000
MAX_MINUTES = 100
# A shorter page is a preview, a paywall or a summary.
MIN_WORDS = 600
_STOP = frozenset("a an and at by for from in is it of on or the to with".split())
# A video about a work is not the work.
_DERIVED = frozenset("reaction reacting reacts summary summarized review explained parody trailer audiobook shorts clip".split())


# Where readers' comments begin.
_COMMENTS = re.compile(r"""<(?:div|section|ol|ul|h\d)\b[^>]*\b(?:id|class)=["'][^"'>]*\b(?:comments?|commentlist|respond|disqus_thread)\b""",
                       re.IGNORECASE)
_PAYWALL = re.compile(
    r"\b(?:subscribe to (?:continue|keep) reading|member-only story|this post is for paid subscribers|"
    r"create a free account to continue reading|unlock this (?:article|story) with a subscription)\b",
    re.IGNORECASE,
)
_CHROME = re.compile(r"<(script|style|nav|header|footer|aside)\b.*?</\1>", re.IGNORECASE | re.DOTALL)


def _plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _article_text(html: str) -> tuple[str, str]:
    """Return (whole_body_text, best_article_text), preferring <article> or <main> over site chrome."""
    body = _CHROME.sub(" ", html)
    whole = _plain(body)
    best = ""
    for tag in ("article", "main"):
        for match in re.finditer(rf"<{tag}\b[^>]*>(.*?)</{tag}>", html, re.IGNORECASE | re.DOTALL):
            candidate = _plain(_COMMENTS.split(_CHROME.sub(" ", match.group(1)), maxsplit=1)[0])
            if len(candidate.split()) > len(best.split()):
                best = candidate
        if len(best.split()) >= MIN_WORDS:
            return whole, best
    fallback = _plain(_COMMENTS.split(body, maxsplit=1)[0])
    return whole, fallback if len(fallback.split()) >= len(best.split()) else best


def words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.replace("’", "").replace("'", "")).casefold()
    return re.findall(r"[^\W_]+", "".join(char for char in folded if not unicodedata.combining(char)))


def _share(wanted: list[str], found: list[str]) -> float:
    return sum(word in found for word in wanted) / len(wanted) if wanted else 0


def same_title(claimed: str, found: str) -> bool:
    """Every meaningful claimed word must be there, with one miss allowed in long titles."""
    wanted = [word for word in words(claimed) if word not in _STOP] or words(claimed)
    listed = words(found)
    if set(listed) & _DERIVED - set(wanted):
        return False
    return _share(wanted, listed) >= (.85 if len(wanted) >= 7 else 1)


def same_creator(claimed: str, found: str) -> bool:
    """One of the named people or shows must match. A first name alone is not enough."""
    listed = words(found)
    for name in re.split(r",|&|\band\b|\bwith\b|/", claimed):
        wanted = [word for word in words(name) if word not in _STOP and len(word) > 1]
        if wanted and wanted[-1] in listed and _share(wanted, listed) >= .6:
            return True
    whole = [word for word in words(claimed) if word not in _STOP]
    return bool(whole) and _share(whole, listed) == 1


def _get(client: httpx.Client, url: str) -> httpx.Response | None:
    try:
        response = client.get(url)
    except httpx.HTTPError:
        return None
    return response if response.status_code == 200 else None


def _json(client: httpx.Client, url: str) -> dict:
    response = _get(client, url)
    try:
        data = response.json() if response else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _minutes(value: float) -> str:
    return f"{max(1, round(value))} min"


def find_book(client: httpx.Client, title: str, creator: str) -> dict | None:
    """Apple Books first, because its page opens on the phone. Open Library knows older books."""
    query = f"https://itunes.apple.com/search?media=ebook&limit=10&term={quote(f'{title} {creator}')}"
    for row in _json(client, query).get("results", []):
        link = str(row.get("trackViewUrl") or "")
        if (link.startswith("https://books.apple.com/") and same_title(title, str(row.get("trackName") or ""))
                and same_creator(creator, str(row.get("artistName") or "")) and _get(client, link)):
            about = re.sub(r"<[^>]+>", " ", unescape(str(row.get("description") or "")))
            return {"link": link, "source": "Apple Books", "duration": "Book", "about": about}
    query = f"https://openlibrary.org/search.json?limit=5&title={quote(title)}&author={quote(creator)}&fields=key,title,subtitle,author_name"
    for row in _json(client, query).get("docs", []):
        found = f"{row.get('title', '')} {row.get('subtitle', '')}"
        key = row.get("key")
        if (not isinstance(key, str) or not re.fullmatch(r"/works/OL\w+", key) or not same_title(title, found)
                or not same_creator(creator, " ".join(row.get("author_name") or []))):
            continue
        link = "https://openlibrary.org" + key
        if not _get(client, link):
            continue
        about = _json(client, link + ".json").get("description", "")
        about = about.get("value", "") if isinstance(about, dict) else about
        return {"link": link, "source": "Open Library", "duration": "Book", "about": str(about)}
    return None


def find_podcast(client: httpx.Client, title: str, creator: str) -> dict | None:
    query = f"https://itunes.apple.com/search?media=podcast&entity=podcastEpisode&limit=15&term={quote(f'{title} {creator}')}"
    for row in _json(client, query).get("results", []):
        link = str(row.get("trackViewUrl") or "")
        length = (row.get("trackTimeMillis") or 0) / 60_000
        if (not link.startswith("https://podcasts.apple.com/") or not 3 <= length <= MAX_MINUTES
                or not same_title(title, str(row.get("trackName") or ""))
                or not same_creator(creator, f"{row.get('collectionName', '')} {row.get('artistName', '')}")
                or not _get(client, link)):
            continue
        return {"link": link, "source": "Apple Podcasts", "duration": _minutes(length), "about": str(row.get("description") or "")}
    return None


def _videos(node) -> list[dict]:
    """Every search result in YouTube's page data, in order."""
    if isinstance(node, dict):
        found = [node["videoRenderer"]] if isinstance(node.get("videoRenderer"), dict) else []
        return found + [row for value in node.values() for row in _videos(value)]
    return [row for value in node for row in _videos(value)] if isinstance(node, list) else []


def _runs(node) -> str:
    if not isinstance(node, dict):
        return ""
    return node.get("simpleText") or "".join(run.get("text", "") for run in node.get("runs", []) if isinstance(run, dict))


def _description(client: httpx.Client, link: str) -> str:
    """The video's own description, without its sponsor links."""
    page = _get(client, link)
    match = re.search(r'"shortDescription":("(?:[^"\\]|\\.)*")', page.text) if page else None
    try:
        text = json.loads(match[1]) if match else ""
    except ValueError:
        return ""
    return " ".join(line.strip() for line in text.splitlines() if "http" not in line and len(line.strip()) > 25)


def find_video(client: httpx.Client, title: str, creator: str) -> dict | None:
    page = _get(client, "https://www.youtube.com/results?hl=en&search_query=" + quote(f"{title} {creator}"))
    match = re.search(r"ytInitialData\s*=\s*(\{.*?\});</script>", page.text, re.DOTALL) if page else None
    try:
        rows = _videos(json.loads(match[1])) if match else []
    except (ValueError, RecursionError):
        rows = []
    for row in rows[:12]:
        video_id = str(row.get("videoId") or "")
        clock = [int(part) for part in re.findall(r"\d+", _runs(row.get("lengthText")))]
        length = sum(part * 60 ** place for place, part in enumerate(reversed(clock))) / 60
        if (not re.fullmatch(r"[\w-]{11}", video_id) or not 2 <= length <= MAX_MINUTES
                or not same_title(title, _runs(row.get("title")))):
            continue
        link = "https://www.youtube.com/watch?v=" + video_id
        # oEmbed answers only for public videos and gives the live title and channel.
        live = _json(client, "https://www.youtube.com/oembed?format=json&url=" + quote(link, safe=""))
        name, channel = str(live.get("title") or ""), str(live.get("author_name") or "")
        if same_title(title, name) and same_creator(creator, f"{name} {channel}"):
            return {"link": link, "source": "YouTube", "duration": _minutes(length),
                    "about": f"{name}. {channel}. {_description(client, link)}"}
    return None


def _public(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443):
        return False
    try:
        found = socket.getaddrinfo(parts.hostname, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(entry[4][0]).is_global for entry in found)


def _page(client: httpx.Client, url: str) -> tuple[str, str] | None:
    """Fetch a public page. Each redirect is checked before it is followed."""
    deadline = time.monotonic() + PAGE_SEC
    for _ in range(6):
        if not _public(url):
            return None
        try:
            with client.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                if response.status_code != 200 or "html" not in response.headers.get("content-type", ""):
                    return None
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_PAGE_BYTES:
                        break
                    if time.monotonic() > deadline:
                        return None
                return url, body.decode(response.encoding or "utf-8", errors="replace")
        except (httpx.HTTPError, LookupError, UnicodeError):
            return None
    return None


def find_article(client: httpx.Client, title: str, creator: str, urls: list[str]) -> dict | None:
    """Open each address a public search returned. The page itself must carry the title and the author."""
    for url in urls[:4]:
        page = _page(client, url)
        if not page:
            continue
        link, html = page
        if urlsplit(link).path.strip("/") == "":
            continue
        heads = re.findall(r"<(?:title|h1)\b[^>]*>(.*?)</(?:title|h1)>", html, re.IGNORECASE | re.DOTALL)
        heads += [tag for tag in re.findall(r"<meta\b[^>]*>", html, re.IGNORECASE) if re.search(r"(og|twitter):title", tag)]
        whole, text = _article_text(html)
        if not any(same_title(title, unescape(re.sub(r"</?\w[^>]*>", " ", head) if not head.startswith("<meta") else head)) for head in heads):
            continue
        length = len(text.split())
        if not same_creator(creator, html[:400_000]) or len(whole.split()) < MIN_WORDS or _PAYWALL.search(text[:4000]):
            continue
        return {"link": link, "source": urlsplit(link).hostname.removeprefix("www."),
                # Without a clear end of the article, an honest card names no reading time.
                "duration": _minutes(min(length / 230, 60)) if length >= MIN_WORDS else "", "about": text[:4000]}
    return None


def verify(client: httpx.Client, kind: str, title: str, creator: str, urls: list[str] = ()) -> dict | None:
    if not words(title) or not words(creator):
        return None
    if kind == "article":
        return find_article(client, title, creator, list(urls))
    finder = {"book": find_book, "podcast": find_podcast, "video": find_video}.get(kind)
    return finder(client, title, creator) if finder else None


def client() -> httpx.Client:
    return httpx.Client(headers=UA, timeout=TIMEOUT, follow_redirects=True)
