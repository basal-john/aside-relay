"""브라우저(탭) 조작 — mcp repl 위에 얹은 얇은 레이어.

실측으로 확인한 제약 (설계가 여기에 맞춰져 있다):
  · 열린 탭 177개 중 **126개가 `status: "unloaded"`** (크롬이 메모리 회수한 잠든 탭).
    잠든 탭에 attachBrowserTab 하면 `CDP command timeout: Page.enable` 로 30초 넘게 매달리고,
    그걸 연달아 하면 확장↔데몬 브리지까지 흔들린다. → 잠든 탭은 아예 건드리지 않는다.
  · 깨우는 API 는 막혀 있다:
      "chrome.tabs.reload/update is unavailable in the REPL because it can modify
       the user's tab or window session. Use openTab(url) and closeTab(page)"
    → 잠든 탭은 `openTab(url)` 로 새로 여는 것이 유일한 경로다.
  · `chrome.tabs.query({})` 는 허용된다. status/id 를 여기서 얻어 listBrowserTabs 와 합친다.
  · attach 는 항상 타임아웃 레이스로 감싼다. repl 이 통째로 잠기는 걸 막는 유일한 방법.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

import config
from daemon import ACCOUNT_ID, daemon, repair_browser_binding
from mcp_client import mcp
import daemondb

log = logging.getLogger("aside-relay.browser")

ATTACH_TIMEOUT_MS = 12000
CURRENT_SESSION_CODE = "console.log(JSON.stringify({id: aside.sessions.current().id}));"

# 캡처는 REPL 락 하나를 다른 모든 호출과 공유한다.
# 살아있는 탭이 48개라 썸네일 요청이 한꺼번에 몰리면 탭 목록 조회까지 뒤에 밀려 타임아웃난다.
# → 동시 2개로 제한하고, 대기열이 깊으면 기다리지 말고 503 으로 즉시 돌려보낸다.
SHOT_CONCURRENCY = 2
SHOT_QUEUE_MAX = 6
_shot_sem = asyncio.Semaphore(SHOT_CONCURRENCY)
_shot_waiting = 0

_tabs_cache: tuple[float, tuple[str | None, bool], list[dict]] | None = None
_page_titles: dict[str, tuple[str, str]] = {}
_tabs_lock = asyncio.Lock()
_close_locks: dict[str, asyncio.Lock] = {}
_shot_locks: dict[str, asyncio.Lock] = {}


class TooBusy(RuntimeError):
    """캡처 대기열이 꽉 참. 클라이언트는 파비콘으로 폴백하면 된다."""


class TabAsleep(RuntimeError):
    """잠든 탭이라 조작 불가. 앱은 '열어서 보기'로 유도해야 한다."""

    def __init__(self, tab: dict) -> None:
        super().__init__("tab is unloaded")
        self.tab = tab


class TabNotClosable(RuntimeError):
    """Aside closes only tabs it opened. A close request for one of the user's own tabs leaves it open."""


class TabNotFound(RuntimeError):
    pass


def _jsq(value) -> str:
    return json.dumps(str(value))


def is_web_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 8_192:
        return False
    try:
        parsed = urlparse(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


# JS 조각: targetId 로 안전하게 attach (타임아웃 레이스)
_ATTACH = """
  const __attach = async (tid) => {
    let timer;
    try {
      return await Promise.race([
        attachBrowserTab(tid),
        new Promise((_, rj) => { timer = setTimeout(() => rj(new Error('ATTACH_TIMEOUT')), %d); }),
      ]);
    } finally { clearTimeout(timer); }
  };
""" % ATTACH_TIMEOUT_MS


async def _browser_json(code: str, *, title: str, timeout: float):
    """Emit small results inline and keep large results out of the REPL stdout buffer."""
    filename = f".relay-{uuid.uuid4().hex}.json"
    session_pwd = mcp.session_pwd

    def remember_session(pwd: str | None) -> None:
        nonlocal session_pwd
        session_pwd = pwd
    code += f"""
  const json = JSON.stringify(result);
  if (json.length <= 12000) {{
    console.log(json);
  }} else {{
    const dir = pwd + '/artifacts';
    const fp = dir + '/' + {_jsq(filename)};
    await fs.mkdir(dir, {{ recursive: true }});
    await fs.writeFile(fp, json);
    console.log(JSON.stringify({{ __relayArtifactPath: fp }}));
  }}
"""
    try:
        reply = await mcp.repl_json(code, title=title, timeout=timeout, on_session=remember_session)
    except BaseException:
        if session_pwd:
            directory = Path(session_pwd).resolve() / "artifacts"
            if directory.resolve() == directory:
                (directory / filename).unlink(missing_ok=True)
        raise
    if not isinstance(reply, dict) or "__relayArtifactPath" not in reply:
        return reply
    marker = reply["__relayArtifactPath"]
    if not isinstance(marker, str):
        raise ValueError("Invalid browser artifact path")
    path = Path(marker)
    root = Path(session_pwd).resolve() if session_pwd else path.parent.parent.resolve()
    if (not path.is_absolute() or path.name != filename or path.is_symlink()
            or path.parent.name != "artifacts" or path.parent.resolve() != root / "artifacts"):
        raise ValueError("Invalid browser artifact path")
    try:
        return json.loads(path.read_bytes())
    finally:
        path.unlink(missing_ok=True)


# --------------------------------------------------------------------- 목록
async def list_tabs(force: bool = False, session_id: str | None = None, *, show_all: bool = False) -> list[dict]:
    global _tabs_cache
    async with _tabs_lock:
        now = time.time()
        scope = (session_id, show_all)
        if not force and _tabs_cache and _tabs_cache[1] == scope and now - _tabs_cache[0] < config.TAB_CACHE_TTL:
            return _tabs_cache[2]
        binding_session = session_id or (await mcp.repl_json(CURRENT_SESSION_CODE))["id"]
        session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": binding_session})
        binding = session["browserBinding"]
        code = """
  const bt = await listBrowserTabs();
  const ct = await chrome.tabs.query({});
  const result = bt.map(t => {
    const c = ct.find(c => c.id === t.id) || ct.find(c => c.url === t.url && c.windowId === t.windowId);
    return {
      targetId: t.targetId,
      title: c?.title?.trim() || t.title || '',
      url: t.url,
      favicon: typeof t.faviconUrl === 'string' && t.faviconUrl.length <= 2048 &&
        ['http://', 'https://', 'data:image/'].some(prefix => t.faviconUrl.toLowerCase().startsWith(prefix))
        ? t.faviconUrl : null,
      active: !!t.active,
      windowId: t.windowId,
      index: c ? c.index : null,
      chromeId: c ? c.id : null,
      loaded: c ? (c.status !== 'unloaded' && !c.discarded) : null,
      status: c ? c.status : null,
      lastAccessed: c ? (c.lastAccessed || null) : null,   // 마지막 활성 시각(ms) — 최근 사용 정렬용
    };
  });
"""
        tabs = await _browser_json(code, title="Listing browser tabs", timeout=45)
        current_targets = {tab["targetId"] for tab in tabs}
        for target in list(_page_titles):
            if target not in current_targets:
                del _page_titles[target]
        for tab in tabs:
            title = tab["title"].strip()
            if not title or _title_key(title) == _title_key(tab["url"]):
                cached_url, cached_title = _page_titles.get(tab["targetId"], ("", ""))
                title = cached_title if cached_url == tab["url"] else ""
            tab["title"] = title
        if session_id and not show_all:
            session_tabs = await daemon.call("sessions.tabs.list", {"accountId": ACCOUNT_ID, "sessionId": session_id})
            owned_tabs = [tab for tab in session_tabs if tab["ownership"] == "owned" and tab.get("targetId") and tab.get("url") not in (None, "", ":", "about:blank")]
            targets = {tab["targetId"] for tab in owned_tabs}
            active_target = session.get("activeTabTargetId")
            if active_target and not any(tab.get("targetId") == active_target for tab in session_tabs):
                targets.add(active_target)
            tabs = [tab for tab in tabs if tab.get("targetId") in targets]
            created_at = {tab["targetId"]: tab["createdAt"] for tab in owned_tabs}
            tabs.sort(key=lambda tab: created_at.get(tab["targetId"], ""), reverse=True)
            for tab in tabs:
                tab["active"] = tab["targetId"] == active_target
        else:
            tabs = [tab for tab in tabs if tab["windowId"] == binding["windowId"] and not tab["url"].startswith(("chrome://", "chrome-extension://"))]
            tabs.sort(key=lambda tab: tab["index"] if tab["index"] is not None else math.inf)
        _tabs_cache = (now, scope, tabs)
        return tabs


def _title_key(value: str) -> str:
    return value.removeprefix("https://").removeprefix("http://").removeprefix("www.").rstrip("/")


async def find_tab(target_id: str, *, force: bool = False, session_id: str | None = None, show_all: bool = False) -> dict:
    for tab in await list_tabs(force=force, session_id=session_id, show_all=show_all):
        if tab.get("targetId") == target_id:
            return tab
    for tab in await list_tabs(force=True, session_id=session_id, show_all=show_all):
        if tab.get("targetId") == target_id:
            return tab
    raise TabNotFound(target_id)


async def _require_awake(target_id: str, session_id: str | None = None, *, show_all: bool = False) -> dict:
    tab = await find_tab(target_id, session_id=session_id, show_all=show_all)
    # loaded 가 None 이면 chrome.tabs 매칭 실패(중복 URL 등) — 판단 불가라 시도는 해본다.
    if tab.get("loaded") is False:
        raise TabAsleep(tab)
    return tab


# --------------------------------------------------------------------- 캡처
def _shot_path(target_id: str, full: bool, quality: int) -> Path:
    key = hashlib.sha1(f"{target_id}:{int(full)}:{quality}".encode()).hexdigest()[:20]
    return config.SHOT_DIR / f"{key}.jpg"


async def screenshot(target_id: str, *, full: bool = False, quality: int = 62,
                     max_age: float | None = None, session_id: str | None = None, show_all: bool = False) -> tuple[Path, dict]:
    """탭 스크린샷을 브리지 캐시로 가져온다.

    repl 샌드박스는 세션 디렉토리 밖으로 못 쓴다. 세션 artifacts/ 에 저장시킨 뒤
    브리지(제약 없음)가 그 경로를 직접 읽어 캐시로 옮긴다.
    """
    global _shot_waiting
    max_age = config.SHOT_CACHE_TTL if max_age is None else max_age
    tab = await _require_awake(target_id, session_id, show_all=show_all)
    dest = _shot_path(target_id, full, quality)

    # 캐시 히트는 큐를 타지 않는다.
    if dest.exists() and time.time() - dest.stat().st_mtime < max_age:
        return dest, {"cached": True}
    if _shot_waiting >= SHOT_QUEUE_MAX:
        raise TooBusy(target_id)

    lock = _shot_locks.setdefault(target_id, asyncio.Lock())
    _shot_waiting += 1
    try:
        async with _shot_sem, lock:
            tab = await _require_awake(target_id, session_id, show_all=show_all)
            if dest.exists() and time.time() - dest.stat().st_mtime < max_age:
                return dest, {"cached": True}
            return await _capture(target_id, dest, full, quality, tab)
    finally:
        _shot_waiting -= 1


async def _capture(target_id: str, dest: Path, full: bool, quality: int, tab: dict) -> tuple[Path, dict]:
    code = _ATTACH + f"""
  const dir = pwd + '/artifacts';
  await fs.mkdir(dir, {{ recursive: true }});
  const pg = await __attach({_jsq(target_id)});
  let title = ''; let heading = '';
  try {{ ({{ title, heading }} = await pg.evaluate(() => ({{ title: document.title.trim(), heading: document.querySelector('h1')?.innerText.trim() || '' }}))); }} catch (e) {{}}
  const buf = await pg.screenshot({{ type: 'jpeg', quality: {int(quality)}, fullPage: {str(bool(full)).lower()} }});
  const fp = dir + '/shot-' + Date.now() + '.jpg';
  await fs.writeFile(fp, buf);
  console.log(JSON.stringify({{ path: fp, bytes: buf.length, url: pg.url(), title, heading }}));
"""
    info = await mcp.repl_json(code, title="Capturing tab", timeout=40)
    src = Path(info["path"])
    try:
        if not info["title"] or _title_key(info["title"]) == _title_key(info["url"]):
            info["title"] = info["heading"]
        _page_titles[target_id] = (info["url"], info["title"])
        data = src.read_bytes()
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=dest.parent,
                prefix=f".{dest.name}.",
                suffix=".tmp",
                delete=False,
            ) as output:
                temporary = Path(output.name)
                output.write(data)
            temporary.replace(dest)
            temporary = None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    pass
    finally:
        try:
            src.unlink()
        except OSError:
            pass
    return dest, {
        "cached": False,
        "bytes": info.get("bytes"),
        "url": info.get("url"),
        "title": info["title"] or tab.get("title"),
    }


# --------------------------------------------------------------------- 읽기
async def tab_text(target_id: str, *, interactive: bool = False, session_id: str | None = None, show_all: bool = False) -> dict:
    """snapshot(a11y tree) 우선, 비면 innerText 폴백.

    Angular 계열 SPA 는 a11y 트리가 비어서 나오는 경우가 실제로 있다 → 폴백 필수.
    """
    await _require_awake(target_id, session_id, show_all=show_all)
    code = _ATTACH + f"""
  const pg = await __attach({_jsq(target_id)});
  let tree = '';
  try {{
    const s = await snapshot(pg, {{ interactive: {str(bool(interactive)).lower()} }});
    tree = s.tree || '';
  }} catch (e) {{ tree = ''; }}
  let text = '';
  if (tree.trim().length < 80) {{
    try {{ text = await pg.evaluate(() => document.body ? document.body.innerText : ''); }} catch (e) {{}}
  }}
  const useTree = tree.trim().length >= 80;
  const result = {{
    url: pg.url(), title: await pg.title(),
    mode: useTree ? 'snapshot' : 'innerText',
    content: (useTree ? tree : text).slice(0, 200000),
  }};
"""
    return await _browser_json(code, title="Reading page", timeout=90)


# --------------------------------------------------------------------- 수명주기
async def open_tab(url: str, session_id: str | None = None) -> dict:
    """잠든 탭을 되살리는 유일한 경로이기도 하다 (chrome.tabs.update 가 막혀 있어서)."""
    binding_session = session_id or (await mcp.repl_json(CURRENT_SESSION_CODE))["id"]
    await repair_browser_binding(binding_session)
    session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": binding_session})
    binding = session["browserBinding"]
    out = await daemon.extension("Aside.createAgentTab", {"url": url}, binding)
    if session_id:
        await daemon.call("sessions.update", {"accountId": ACCOUNT_ID, "sessionId": session_id,
                                              "activeTabTargetId": out["targetId"]}, mutation=True)
    await list_tabs(force=True, session_id=session_id)
    return {**out, "url": url}


async def close_tab(target_id: str, session_id: str | None = None, *, show_all: bool = False) -> dict:
    binding_session = session_id or (await mcp.repl_json(CURRENT_SESSION_CODE))["id"]
    lock = _close_locks.setdefault(binding_session, asyncio.Lock())
    async with lock:
        tab = await find_tab(target_id, session_id=session_id, show_all=show_all)
        session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": binding_session})
        binding = {**session["browserBinding"], "windowId": tab["windowId"]}
        await daemon.extension("Aside.controlTab", {"action": "close", "targetId": target_id, "url": tab["url"]}, binding)
        tabs = await list_tabs(force=True, session_id=session_id, show_all=show_all)
        if any(tab["targetId"] == target_id for tab in tabs):
            raise TabNotClosable(target_id)
        if session_id:
            _targets, active_target = await asyncio.to_thread(daemondb.browser_targets, session_id)
            if active_target == target_id:
                session_tabs = tabs if not show_all else await list_tabs(force=True, session_id=session_id)
                latest = max(session_tabs, key=lambda tab: tab.get("lastAccessed") or 0, default={})
                await daemon.call("sessions.update", {"accountId": ACCOUNT_ID, "sessionId": session_id,
                                                      "activeTabTargetId": latest.get("targetId")}, mutation=True)
        return {"ok": True}


async def focus_tab(target_id: str, session_id: str | None = None, *, show_all: bool = False) -> dict:
    """포커스. bringToFront 가 막히면 attach 만 하고 솔직하게 focused:false 로 알린다."""
    await _require_awake(target_id, session_id, show_all=show_all)
    code = _ATTACH + f"""
  const pg = await __attach({_jsq(target_id)});
  let focused = false;
  try {{ await pg.bringToFront(); focused = true; }} catch (e) {{}}
  console.log(JSON.stringify({{ ok: true, focused, url: pg.url() }}));
"""
    out = await mcp.repl_json(code, title="Focusing tab", timeout=60)
    await list_tabs(force=True, session_id=session_id, show_all=show_all)
    return out


async def control_tab(target_id: str, action: str, *, session_id: str | None = None,
                      show_all: bool = False, x: float | None = None,
                      y: float | None = None, delta_x: int = 0, delta_y: int = 0,
                      text: str = "", key: str = "", url: str = "") -> dict:
    """Control an awake tab through the already attached Playwright page.

    Pointer coordinates are normalized to the page viewport so the phone preview
    remains accurate when its rendered size differs from the desktop tab.
    """
    await _require_awake(target_id, session_id, show_all=show_all)
    if action == "click":
        action_code = f"""
          const viewport = await pg.evaluate(() => ({{ width: innerWidth, height: innerHeight }}));
          await pg.mouse.click(viewport.width * {json.dumps(x)}, viewport.height * {json.dumps(y)});
        """
    elif action == "scroll":
        action_code = f"""
          const viewport = await pg.evaluate(() => ({{ width: innerWidth, height: innerHeight }}));
          await pg.mouse.move(viewport.width * {json.dumps(x)}, viewport.height * {json.dumps(y)});
          await pg.mouse.wheel({int(delta_x)}, {int(delta_y)});
        """
    elif action == "type":
        action_code = f"await pg.keyboard.insertText({_jsq(text)});"
    elif action == "key":
        action_code = f"await pg.keyboard.press({_jsq(key)});"
    elif action == "back":
        action_code = "await pg.goBack({ waitUntil: 'domcontentloaded', timeout: 15000 });"
    elif action == "forward":
        action_code = "await pg.goForward({ waitUntil: 'domcontentloaded', timeout: 15000 });"
    elif action == "reload":
        action_code = "await pg.reload({ waitUntil: 'domcontentloaded', timeout: 15000 });"
    elif action == "navigate":
        action_code = f"await pg.goto({_jsq(url)}, {{ waitUntil: 'domcontentloaded', timeout: 20000 }});"
    else:
        raise ValueError("Unsupported browser action.")
    code = _ATTACH + f"""
  const pg = await __attach({_jsq(target_id)});
  {action_code}
  const state = await pg.evaluate(() => ({{
    title: document.title.trim(),
    viewport: {{ width: innerWidth, height: innerHeight }},
  }}));
  console.log(JSON.stringify({{ ok: true, url: pg.url(), ...state }}));
"""
    out = await mcp.repl_json(code, title="Controlling browser tab", timeout=45)
    if action in {"back", "forward", "reload", "navigate"}:
        await list_tabs(force=True, session_id=session_id, show_all=show_all)
    return out


async def browser_library(kind: str, *, session_id: str | None = None,
                          query: str = "", max_results: int = 100) -> dict:
    binding_session = session_id or (await mcp.repl_json(CURRENT_SESSION_CODE))["id"]
    await repair_browser_binding(binding_session)
    session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": binding_session})
    binding = session["browserBinding"]
    if kind == "history":
        return await daemon.extension("Aside.searchHistory", {
            "query": query,
            "maxResults": max_results,
        }, binding)
    method, args = {
        "bookmarks": ("chrome.bookmarks.search", [query] if query else [{}]),
        "groups": ("chrome.tabGroups.query", [{"windowId": binding["windowId"]}]),
    }[kind]
    items = await daemon.extension("Aside.callExtensionMV3Api", {"method": method, "args": args}, binding)
    return {"items": items}


async def clear_agent_tabs(*, session_id: str | None = None,
                           keep_target_ids: list[str] | None = None) -> dict:
    binding_session = session_id or (await mcp.repl_json(CURRENT_SESSION_CODE))["id"]
    await repair_browser_binding(binding_session)
    session = await daemon.call("sessions.get", {"accountId": ACCOUNT_ID, "sessionId": binding_session})
    return await daemon.extension("Aside.clearAiTabsGroup", {
        "keepTargetIds": keep_target_ids or [],
    }, session["browserBinding"])
