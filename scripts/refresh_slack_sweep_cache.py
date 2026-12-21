#!/usr/bin/env python3
"""Zero-LLM-token Slack sweep cache feeder for Aside Relay's homepage snapshot.

Runs a strictly read-only Node.js probe via Ego Lite (`ego-browser nodejs`)
using `~/.claude/skills/slack-todos/scripts/slack-todos.js`,
extracts non-coding leadership Slack signals (open Slack To-dos, unanswered
DMs, and unanswered mentions), filters out PR review noise and trivial closing
acks, writes `~/.local/state/aside-relay/slack-sweep-cache.json` atomically
with `0o600` permissions, and immediately refreshes `home-snapshot.json`.

Safety invariants:
  - Zero LLM tokens; strictly read-only Slack APIs (never mutates Slack).
  - Honors `~/.config/orca-precheck-guard/OFF` (`ASIDE_RELAY_SLACK_OFF_FILE`),
    macOS dark wake (`pmset -g systemstate`), and shares `ego-slack.lock` with
    `orca-precheck-slack` to avoid browser TaskSpace collisions.
  - Never prints, logs, or writes tokens, cookies, or secrets.
  - On Ego Lite error, leaves any existing cache file intact and exits non-zero.
  - Workspace, user, subteam and channel IDs come from the personal profile
    (``user_profile``: ``slack.*`` and ``jira.*``). Without them the Slack scan is
    skipped with a message and Slack is never called.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import datetime as dt
import fcntl
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from home_time import local_now as _local_now
import home_freshness
import home_proactive
import home_snapshot
import home_vetting
import user_profile

_HOME = Path.home()
EGO_BIN = os.environ.get("ASIDE_RELAY_EGO_BIN") or str(_HOME / ".local/bin/ego-browser")
EGO_CLOSE_BIN = os.environ.get("ASIDE_RELAY_EGO_CLOSE_BIN") or str(_HOME / ".local/bin/ego-close-idle")
SLACK_TODOS_LIB = os.environ.get("ASIDE_RELAY_SLACK_TODOS_LIB") or str(
    _HOME / ".claude/skills/slack-todos/scripts/slack-todos.js"
)
ASIDE_BIN = str(_HOME / ".local/bin/aside")
ASIDE_ACCOUNT = "u0"

# Slack workspace and identity (profile "slack" section). Empty = Slack scan off.
TEAM_ID = user_profile.text("slack", "teamId")
SLACK_HOST = user_profile.text("slack", "host")
SELF_USER_ID = user_profile.text("slack", "selfUserId")
SUBTEAM_ID = user_profile.text("slack", "subteamId")
SUBTEAM_HANDLE = user_profile.text("slack", "subteamHandle", default="@team")

SLACK_SPACE = "Aside Relay: Slack cache"
MARKER = "ASIDE_RELAY_SLACK_JSON "
JIRA_MARKER = "ASIDE_RELAY_JIRA_JSON "
JIRA_BASE_URL = user_profile.text("jira", "baseUrl").rstrip("/")
CACHE_VERSION = 1
CACHE_SOURCE = "bb-slack-sweep-feeder"

DM_WINDOW_DAYS = 7
MENTION_WINDOW_DAYS = 3
SENT_WINDOW_DAYS = 14
CHANNEL_ACTIVITY_WINDOW_DAYS = 7
# Team channels whose recent messages count as activity (profile slack.activityChannels).
QE_ACTIVITY_CHANNELS: tuple[str, ...] = tuple(
    ch for ch in user_profile.strings("slack", "activityChannels") if re.fullmatch(r"[CG][A-Z0-9]{8,}", ch)
)
MAX_ACTION_ITEMS = 25
MAX_SLACK_TEXT_CHARS = 400
MAX_THREAD_CONTEXT_CHARS = 260
MAX_JIRA_KEYS = 30
MAX_LEDGER_REFS = 8
INBOUND_WINDOW_DAYS = 14
MAX_INBOUND_MESSAGES = 80
JIRA_FETCH_TIMEOUT_SEC = 30
DEFAULT_SOFT_TIMEOUT_SEC = 120
HARD_TIMEOUT_PAD_SEC = 30

# Jira project keys worth a live status lookup (profile jira.ticketPrefixes, e.g. ["ABC", "XYZ"]).
_JIRA_PREFIXES = user_profile.term_alternation(
    p.upper() for p in user_profile.strings("jira", "ticketPrefixes") if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", p)
)
JIRA_KEY_RE = re.compile(rf"\b(?:{_JIRA_PREFIXES})-\d+\b")
_STRICT_JIRA_KEY_RE = re.compile(rf"^(?:{_JIRA_PREFIXES})-\d+$")


def slack_configured() -> bool:
    """True when the profile names the Slack workspace, host and the user's own Slack ID."""
    return bool(TEAM_ID and SLACK_HOST and SELF_USER_ID)
_REPORT_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[^0-9]|$)")

_EGO_LOGIN_ERR_RE = re.compile(r"needs-login|not signed in", re.IGNORECASE)
_EGO_API_ERR_RE = re.compile(
    r"Slack [\w.]+ failed:|\[ego-browser:error\]",
    re.IGNORECASE,
)

# Extra PR URL/announcement detector on top of home_snapshot.is_pr_review_item
_PR_URL_IN_TEXT_RE = re.compile(
    r"(?:github\.com/[^/\s<>|]+/[^/\s<>|]+/pull/\d+|/pull/\d+\b)",
    re.IGNORECASE,
)

# Slack markup patterns
_SLACK_USER_MENTION_RE = re.compile(r"<@([UW][A-Z0-9]+)(?:\|([^>]+))?>")
_SLACK_SUBTEAM_RE = re.compile(r"<!subteam\^([A-Z0-9]+)(?:\|([^>]+))?>")
_SLACK_SPECIAL_RE = re.compile(r"<!(here|channel|everyone)(?:\|[^>]+)?>", re.IGNORECASE)
_SLACK_CHANNEL_RE = re.compile(r"<#([CG][A-Z0-9]+)(?:\|([^>]+))?>")
_SLACK_LINK_RE = re.compile(r"<((?:https?|mailto):[^|>]+)\|([^>]+)>", re.IGNORECASE)
_SLACK_BARE_LINK_RE = re.compile(r"<((?:https?|mailto):[^>]+)>", re.IGNORECASE)

# Emoji / trivial closing ack detection
_SLACK_EMOJI_SHORTCODE_RE = re.compile(r":[a-z0-9_+\-]+:", re.IGNORECASE)
_TRIVIAL_ACK_RE = re.compile(
    r"^(?:"
    r"(?:"
    r"thank\s+you(?:\s+(?:very\s+much|so\s+much))?"
    r"|thanks(?:\s+a\s+lot|\s+so\s+much|\s+very\s+much)?"
    r"|thx|ty|tysm"
    r"|ok|okay|k|kk"
    r"|got\s+it|gotcha"
    r"|sounds\s+good|sounds\s+great"
    r"|perfect|cool|nice|great|awesome|super"
    r"|done|sure|yes|yep|yeah|yup"
    r"|np|no\s+problem|no\s+worries"
    r"|all\s+good|will\s+do|noted|understood|acknowledged|makes\s+sense"
    r"|cheers|appreciate\s+it|appreciated|you'?re\s+welcome|welcome"
    r"|bye|see\s+you|see\s+ya"
    r")(?:\s+|$)"
    r")+$",
    re.IGNORECASE,
)

EGO_NODE_SCRIPT = r"""
const fs = await import('node:fs/promises')
const lib = new Function(await fs.readFile(__SLACK_TODOS_LIB__, 'utf8'))()

const TEAM_ID = __TEAM_ID__
const SLACK_HOST = __SLACK_HOST__
const SELF_USER_ID = __SELF_USER_ID__
const SUBTEAM_ID = __SUBTEAM_ID__
const DM_WINDOW_SEC = __DM_WINDOW_SEC__
const MENTION_WINDOW_SEC = __MENTION_WINDOW_SEC__
const SENT_WINDOW_SEC = __SENT_WINDOW_SEC__
const CHANNEL_ACTIVITY_WINDOW_SEC = __CHANNEL_ACTIVITY_WINDOW_SEC__
const QE_CHANNELS = __QE_CHANNELS__
const LEDGER_REFS = __LEDGER_REFS__

const READ_ONLY_METHODS = /^(auth\.test|conversations\.(history|replies|members|info|list)|users\.(info|list|profile\.get)|usergroups\.(list|users\.list)|search\.(messages|all)|team\.info|bots\.info|reactions\.get|saved\.list)$/

const controller = new AbortController()
const { signal } = controller
let task
let timer
const deadline = new Promise((_, reject) => {
  timer = setTimeout(() => {
    controller.abort()
    reject(new Error('Slack cache refresh exceeded its soft deadline'))
  }, __SOFT_TIMEOUT_MS__)
})

async function scan() {
  const space = await taskSpace(__SLACK_SPACE__)
  if (signal.aborted) {
    await space.finish({ keep: [] })
    return null
  }
  task = space
  const page = task.page('p1')
  const guardedPage = new Proxy(page, {
    get(target, property) {
      const member = Reflect.get(target, property)
      if (typeof member !== 'function') return member
      return (...args) => {
        signal.throwIfAborted()
        return member.apply(target, args)
      }
    },
  })

  const rawClient = await lib.makeSlackTodoClient(guardedPage, TEAM_ID)
  const client = {
    async apiCall(method, args = {}) {
      signal.throwIfAborted()
      if (!READ_ONLY_METHODS.test(method)) {
        throw new Error('Aside Relay Slack cache refused non-read-only method: ' + method)
      }
      return await rawClient.apiCall(method, args)
    },
  }

  const userCache = new Map()
  const channelCache = new Map()

  async function resolveUser(userId) {
    if (!userId) return { id: '', name: '', is_bot: false }
    if (userCache.has(userId)) return userCache.get(userId)
    try {
      const res = await client.apiCall('users.info', { user: userId })
      const u = res.user || {}
      const name =
        (u.profile && (u.profile.display_name || u.profile.real_name)) ||
        u.real_name ||
        u.name ||
        userId
      const info = {
        id: u.id || userId,
        name,
        is_bot: Boolean(u.is_bot || u.id === 'USLACKBOT' || userId === 'USLACKBOT'),
      }
      userCache.set(userId, info)
      return info
    } catch {
      signal.throwIfAborted()
      const fallback = { id: userId, name: userId, is_bot: userId === 'USLACKBOT' }
      userCache.set(userId, fallback)
      return fallback
    }
  }

  async function resolveMentions(text) {
    if (!text) return ''
    const ids = [...new Set([...text.matchAll(/<@([UW][A-Z0-9]+)(?:\|[^>]+)?>/g)].map(m => m[1]))]
    await Promise.all(ids.map(id => resolveUser(id)))
    return text.replace(/<@([UW][A-Z0-9]+)(?:\|([^>]+))?>/g, (_, id, label) => {
      const cached = userCache.get(id)
      return '@' + (label || (cached && cached.name) || id)
    })
  }

  async function resolveChannel(channelId, hint) {
    if (channelCache.has(channelId)) return channelCache.get(channelId)
    try {
      const res = await client.apiCall('conversations.info', { channel: channelId })
      const ch = res.channel || {}
      const info = {
        id: channelId,
        name: ch.name || (hint && hint.name) || '',
        is_im: Boolean(ch.is_im),
        is_mpim: Boolean(ch.is_mpim),
        is_private: Boolean(ch.is_private),
      }
      channelCache.set(channelId, info)
      return info
    } catch {
      signal.throwIfAborted()
      const fallback = {
        id: channelId,
        name: (hint && hint.name) || '',
        is_im: Boolean((hint && hint.is_im) || String(channelId).startsWith('D')),
        is_mpim: Boolean(hint && hint.is_mpim),
        is_private: Boolean(hint && hint.is_private),
      }
      channelCache.set(channelId, fallback)
      return fallback
    }
  }

  async function slimMsg(m) {
    const authorInfo = m.user ? await resolveUser(m.user) : null
    const rawText = m.text || ''
    const text = await resolveMentions(rawText)
    return {
      ts: m.ts || '',
      thread_ts: m.thread_ts || null,
      user: m.user || null,
      bot_id: m.bot_id || null,
      subtype: m.subtype || null,
      is_bot: Boolean(m.bot_id || (authorInfo && authorInfo.is_bot) || m.user === 'USLACKBOT'),
      authorName: (authorInfo && authorInfo.name) || m.username || m.bot_id || '',
      text,
      rawText,
      reply_count: Number(m.reply_count || 0),
      latest_reply: m.latest_reply || null,
      reactions: Array.isArray(m.reactions)
        ? m.reactions.map(r => ({
            name: r.name || '',
            users: Array.isArray(r.users) ? r.users : [],
          }))
        : [],
      attachments: Array.isArray(m.attachments)
        ? m.attachments.map(a => ({
            title: a.title || a.author_name || '',
            text: (a.text || a.fallback || '').slice(0, 300),
            link: a.title_link || a.from_url || '',
          }))
        : [],
      files: Array.isArray(m.files)
        ? m.files.map(f => ({
            name: f.name || f.title || '',
            permalink: f.permalink || '',
          }))
        : [],
    }
  }

  const nowSec = Date.now() / 1000

  // A. Open Slack To-dos
  const todoRun = await lib.listTodos(client, {
    team: TEAM_ID,
    userId: SELF_USER_ID,
    host: SLACK_HOST,
  })
  const todos = (Array.isArray(todoRun.items) ? todoRun.items : []).map(item => ({
    item_type: item.item_type || null,
    item_id: item.item_id || null,
    ts: item.ts || null,
    state: item.state || null,
    todo_state: item.todo_state || null,
    date_created: item.date_created || 0,
    date_due: item.date_due || 0,
    is_archived: Boolean(item.is_archived),
    channel: item.channel || null,
    isThreadReply: Boolean(item.isThreadReply),
    thread_ts: item.thread_ts || null,
    permalink: item.permalink || null,
    error: item.error || null,
    target: item.target
      ? {
          ts: item.target.ts || null,
          thread_ts: item.target.thread_ts || null,
          user: item.target.user || null,
          authorName: item.target.authorName || '',
          rawText: item.target.rawText || '',
          resolvedText: item.target.resolvedText || '',
          attachments: Array.isArray(item.target.attachments) ? item.target.attachments : [],
          files: Array.isArray(item.target.files) ? item.target.files : [],
        }
      : null,
  }))

  // B. Unanswered Direct Messages (bounded to last 7 days)
  const dmCutoff = nowSec - DM_WINDOW_SEC
  const inbox = await client.apiCall('search.messages', {
    query: 'to:me',
    sort: 'timestamp',
    sort_dir: 'desc',
    count: 40,
  })
  const dmMatches = (inbox && inbox.messages && Array.isArray(inbox.messages.matches))
    ? inbox.messages.matches
    : []
  const dmChannelIds = new Set()
  for (const m of dmMatches) {
    const ch = m.channel && m.channel.id
    if (!ch) continue
    if (Number(m.ts || 0) < dmCutoff) continue
    if (m.bot_id || m.subtype || !m.user || m.user === SELF_USER_ID) continue
    const author = await resolveUser(m.user)
    if (author.is_bot) continue
    dmChannelIds.add(ch)
  }

  const dms = []
  for (const ch of dmChannelIds) {
    // Strictly omit `oldest` per workspace gotcha
    const hist = await client.apiCall('conversations.history', { channel: ch, limit: 20 })
    const rawMsgs = Array.isArray(hist.messages) ? hist.messages : []
    const messages = await Promise.all(rawMsgs.map(slimMsg))
    const latestTop = rawMsgs.find(m => !m.subtype)
    let replies = []
    if (latestTop && Number(latestTop.reply_count || 0) > 0) {
      const rep = await client.apiCall('conversations.replies', {
        channel: ch,
        ts: latestTop.ts,
        limit: 20,
      }).catch(() => null)
      if (rep && Array.isArray(rep.messages)) {
        replies = await Promise.all(rep.messages.map(slimMsg))
      }
    }
    // Newest replies in other recent DM threads, so a counterparty's later answer is seen
    // even when it was written inside an older thread (freshness rule a).
    const threads = []
    const threadParents = rawMsgs.filter(m =>
      m !== latestTop && Number(m.reply_count || 0) > 0 && Number(m.latest_reply || 0) >= dmCutoff,
    ).slice(0, 4)
    for (const parent of threadParents) {
      const rep = await client.apiCall('conversations.replies', {
        channel: ch,
        ts: parent.ts,
        limit: 50,
      }).catch(() => null)
      if (rep && Array.isArray(rep.messages)) {
        threads.push(await Promise.all(rep.messages.map(slimMsg)))
      }
    }
    dms.push({ channel_id: ch, messages, replies, threads })
  }

  // B2. Threads and DMs the Slack sweep ledger points at: read their newest messages so a
  // reply posted after the ledger entry retires the lead (read-only, bounded).
  const ledgerRefs = []
  for (const ref of LEDGER_REFS) {
    if (!ref || !ref.channel) continue
    if (ref.thread_ts) {
      const rep = await client.apiCall('conversations.replies', {
        channel: ref.channel,
        ts: ref.thread_ts,
        limit: 100,
      }).catch(() => null)
      const rawRep = (rep && Array.isArray(rep.messages)) ? rep.messages : []
      ledgerRefs.push({
        channel_id: ref.channel,
        thread_ts: ref.thread_ts,
        messages: await Promise.all(rawRep.slice(-30).map(slimMsg)),
      })
    } else if (String(ref.channel).startsWith('D') && !dmChannelIds.has(ref.channel)) {
      const hist = await client.apiCall('conversations.history', { channel: ref.channel, limit: 20 }).catch(() => null)
      const rawHist = (hist && Array.isArray(hist.messages)) ? hist.messages : []
      ledgerRefs.push({
        channel_id: ref.channel,
        thread_ts: null,
        messages: await Promise.all(rawHist.map(slimMsg)),
      })
    }
  }

  // C. Unanswered Mentions (bounded to last 3 days)
  const mentionCutoff = nowSec - MENTION_WINDOW_SEC
  const seenMentionKeys = new Set()
  const mentions = []
  for (const query of [`<@${SELF_USER_ID}>`, ...(SUBTEAM_ID ? [`<!subteam^${SUBTEAM_ID}>`] : [])]) {
    const res = await client.apiCall('search.messages', {
      query,
      sort: 'timestamp',
      sort_dir: 'desc',
      count: 20,
    })
    const matches = (res && res.messages && Array.isArray(res.messages.matches))
      ? res.messages.matches
      : []
    for (const m of matches) {
      const ch = m.channel && m.channel.id
      const ts = m.ts || ''
      if (!ch || !ts) continue
      const key = `${ch}:${ts}`
      if (seenMentionKeys.has(key)) continue
      if (Number(ts) < mentionCutoff) continue
      if (m.user === SELF_USER_ID || m.bot_id || m.subtype || !m.user) continue
      const author = await resolveUser(m.user)
      if (author.is_bot) continue
      seenMentionKeys.add(key)

      let threadTs = m.thread_ts || null
      if (!threadTs && typeof m.permalink === 'string') {
        const tm = m.permalink.match(/[?&]thread_ts=([0-9]+\.[0-9]+)/)
        if (tm) threadTs = tm[1]
      }

      const repRes = await client.apiCall('conversations.replies', {
        channel: ch,
        ts: threadTs || ts,
        limit: 50,
      }).catch(() => null)
      const rawReplies = (repRes && Array.isArray(repRes.messages)) ? repRes.messages : []
      let exactMsg = rawReplies.find(r => r.ts === ts) || null
      const effectiveThreadTs =
        (exactMsg && exactMsg.thread_ts) ||
        threadTs ||
        (exactMsg && Number(exactMsg.reply_count || 0) > 0 ? ts : null)

      let recentMessages = []
      if (!effectiveThreadTs) {
        const histRes = await client.apiCall('conversations.history', {
          channel: ch,
          limit: 10,
        }).catch(() => null)
        const rawHist = (histRes && Array.isArray(histRes.messages)) ? histRes.messages : []
        if (!exactMsg) exactMsg = rawHist.find(r => r.ts === ts) || null
        recentMessages = await Promise.all(rawHist.map(slimMsg))
      }

      const replies = await Promise.all(rawReplies.map(slimMsg))
      const message = exactMsg ? await slimMsg(exactMsg) : await slimMsg(m)
      const chInfo = await resolveChannel(ch, m.channel)
      mentions.push({
        channel_id: ch,
        channel_name: chInfo.name || (m.channel && m.channel.name) || ch,
        is_im: Boolean(chInfo.is_im),
        ts,
        thread_ts: effectiveThreadTs,
        permalink: m.permalink || lib.buildPermalink(SLACK_HOST, ch, ts, effectiveThreadTs),
        message,
        replies,
        recentMessages,
      })
    }
  }

  // D. Recent Activity for grounded vetting (read-only)
  const sentCutoff = nowSec - SENT_WINDOW_SEC
  const sentRes = await client.apiCall('search.messages', {
    query: 'from:me',
    sort: 'timestamp',
    sort_dir: 'desc',
    count: 40,
  }).catch(() => null)
  const sentMatches = (sentRes && sentRes.messages && Array.isArray(sentRes.messages.matches))
    ? sentRes.messages.matches
    : []
  const sentMessages = []
  for (const m of sentMatches) {
    const ch = m.channel && m.channel.id
    const ts = m.ts || ''
    if (!ch || !ts) continue
    if (Number(ts) < sentCutoff) continue
    if (m.subtype) continue
    const chInfo = await resolveChannel(ch, m.channel)
    const chLabel = chInfo.is_im
      ? 'DM'
      : (chInfo.name ? '#' + chInfo.name : ((m.channel && m.channel.name) ? '#' + m.channel.name : ch))
    const resolved = await resolveMentions(m.text || '')
    sentMessages.push({
      channel: chLabel,
      channel_id: ch,
      ts,
      text: resolved,
      rawText: m.text || '',
      permalink: m.permalink || lib.buildPermalink(SLACK_HOST, ch, ts, m.thread_ts || null),
    })
  }

  const chanCutoff = nowSec - CHANNEL_ACTIVITY_WINDOW_SEC
  const recentChannelMessages = []
  for (const ch of QE_CHANNELS) {
    const chInfo = await resolveChannel(ch, null)
    const chLabel = chInfo.name ? '#' + chInfo.name : ch
    const histRes = await client.apiCall('conversations.history', {
      channel: ch,
      limit: 5,
    }).catch(() => null)
    const rawHist = (histRes && Array.isArray(histRes.messages)) ? histRes.messages : []
    for (const m of rawHist) {
      const ts = m.ts || ''
      if (!ts || Number(ts) < chanCutoff) continue
      if (m.subtype) continue
      const slim = await slimMsg(m)
      if (!slim.text) continue
      recentChannelMessages.push({
        channel: chLabel,
        channel_id: ch,
        author: slim.authorName || slim.user || '',
        ts,
        text: slim.text,
        rawText: slim.rawText,
      })
    }
  }

  signal.throwIfAborted()
  const userNames = {}
  for (const [uid, info] of userCache.entries()) {
    if (info && info.name) userNames[uid] = info.name
  }
  return {
    workspace: TEAM_ID,
    host: SLACK_HOST,
    selfUserId: SELF_USER_ID,
    fetchedAt: new Date().toISOString(),
    userNames,
    todos,
    dms,
    mentions,
    ledgerRefs,
    recentActivity: {
      sentMessages,
      recentChannelMessages,
    },
  }
}

let payload
try {
  payload = await Promise.race([scan(), deadline])
} finally {
  clearTimeout(timer)
  if (task) await task.finish({ keep: [] })
}
console.log(__MARKER__ + JSON.stringify(payload))
"""


class SlackFetchError(RuntimeError):
    """Safe-to-display failure while collecting live Slack state via Ego Lite."""


class SlackLockContentionError(RuntimeError):
    """Raised when `ego-slack.lock` is already held by another Slack scan."""


def _off_switch_path() -> Path:
    override = os.environ.get("ASIDE_RELAY_SLACK_OFF_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config/orca-precheck-guard/OFF"


def _lock_file_path() -> Path:
    state_dir = Path(
        os.environ.get(
            "ORCA_PRECHECK_STATE_DIR",
            str(Path.home() / ".local/state/orca-precheck-guard"),
        )
    ).expanduser()
    return state_dir / "ego-slack.lock"


def is_mac_awake(*, force: bool = False) -> bool:
    """Return True when macOS is in full wake (or wake check is overridden)."""
    if force:
        return True
    if (
        os.environ.get("ASIDE_RELAY_ASSUME_AWAKE") == "1"
        or os.environ.get("ORCA_PRECHECK_ASSUME_AWAKE") == "1"
    ):
        return True
    try:
        result = subprocess.run(
            ["/usr/bin/pmset", "-g", "systemstate"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise SlackFetchError("pmset systemstate unavailable") from None
    return "Graphics" in result.stdout


@contextmanager
def slack_mutex(lock_path: Path | None = None) -> Iterator[None]:
    """Acquire non-blocking exclusive flock shared with `orca-precheck-slack`."""
    path = lock_path or _lock_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SlackLockContentionError("ego-slack.lock already held") from None
        try:
            yield
        finally:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_UN)
            except OSError:
                pass


def ledger_slack_refs(ledger_path: Path | None = None, *, limit: int = MAX_LEDGER_REFS) -> list[dict[str, Any]]:
    """Slack threads and DM channels named in the open sections of the sweep ledger."""
    path = ledger_path or config.SLACK_SWEEP_LEDGER_FILE
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    refs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip().lower()
            continue
        if not ("waiting on" in section or "unverified" in section) or not line.strip().startswith("- "):
            continue
        thread_hits = list(home_freshness.LEDGER_THREAD_REF_RE.finditer(line))
        for m in thread_hits:
            key = (m.group(1), m.group(2))
            if key not in seen:
                seen.add(key)
                refs.append({"channel": m.group(1), "thread_ts": m.group(2)})
        threaded = {m.group(1) for m in thread_hits}
        for m in home_freshness.LEDGER_CHANNEL_REF_RE.finditer(line):
            ch = m.group(1)
            if ch.startswith("D") and ch not in threaded and (ch, "") not in seen:
                seen.add((ch, ""))
                refs.append({"channel": ch, "thread_ts": None})
        if len(refs) >= limit:
            break
    return refs[:limit]


def render_ego_script(
    soft_timeout_sec: int = DEFAULT_SOFT_TIMEOUT_SEC,
    ledger_refs: list[dict[str, Any]] | None = None,
) -> str:
    """Populate constants into the read-only Ego Lite Node.js collector."""
    soft_ms = max(10, int(soft_timeout_sec)) * 1000
    replacements = {
        "__SLACK_TODOS_LIB__": json.dumps(SLACK_TODOS_LIB),
        "__TEAM_ID__": json.dumps(TEAM_ID),
        "__SLACK_HOST__": json.dumps(SLACK_HOST),
        "__SELF_USER_ID__": json.dumps(SELF_USER_ID),
        "__SUBTEAM_ID__": json.dumps(SUBTEAM_ID),
        "__DM_WINDOW_SEC__": str(DM_WINDOW_DAYS * 86400),
        "__MENTION_WINDOW_SEC__": str(MENTION_WINDOW_DAYS * 86400),
        "__SENT_WINDOW_SEC__": str(SENT_WINDOW_DAYS * 86400),
        "__CHANNEL_ACTIVITY_WINDOW_SEC__": str(CHANNEL_ACTIVITY_WINDOW_DAYS * 86400),
        "__QE_CHANNELS__": json.dumps(list(QE_ACTIVITY_CHANNELS)),
        "__LEDGER_REFS__": json.dumps([
            {"channel": str(r.get("channel") or ""), "thread_ts": r.get("thread_ts") or None}
            for r in (ledger_refs or [])[:MAX_LEDGER_REFS]
            if re.fullmatch(r"[CDG][A-Z0-9]{8,}", str(r.get("channel") or ""))
            and (r.get("thread_ts") is None or re.fullmatch(r"\d{10}\.\d{6}", str(r.get("thread_ts"))))
        ]),
        "__SOFT_TIMEOUT_MS__": str(soft_ms),
        "__SLACK_SPACE__": json.dumps(SLACK_SPACE),
        "__MARKER__": json.dumps(MARKER),
    }
    script = EGO_NODE_SCRIPT
    for placeholder, value in replacements.items():
        script = script.replace(placeholder, value)
    return script


def fetch_raw_slack_state(
    *,
    soft_timeout: int = DEFAULT_SOFT_TIMEOUT_SEC,
    hard_timeout: int | None = None,
    ego_bin: str = EGO_BIN,
    close_bin: str = EGO_CLOSE_BIN,
    lock_path: Path | None = None,
) -> dict[str, Any]:
    """Run the read-only Ego Lite Slack scan under the shared Slack mutex."""
    soft = max(10, int(soft_timeout))
    hard = max(soft + 5, int(hard_timeout)) if hard_timeout is not None else soft + HARD_TIMEOUT_PAD_SEC
    script = render_ego_script(soft, ledger_slack_refs())

    with slack_mutex(lock_path):
        try:
            result = subprocess.run(
                [ego_bin, "nodejs"],
                input=script,
                text=True,
                capture_output=True,
                timeout=hard,
            )
        except subprocess.TimeoutExpired:
            raise SlackFetchError("Ego Lite timed out") from None
        except (OSError, UnicodeError):
            raise SlackFetchError("Ego Lite could not run") from None
        finally:
            try:
                subprocess.run(
                    [close_bin, "--close-space", SLACK_SPACE],
                    capture_output=True,
                    timeout=20,
                )
            except Exception as exc:
                print(
                    f"Slack TaskSpace cleanup failed: {type(exc).__name__}",
                    file=sys.stderr,
                )

    stdout_lines = result.stdout.splitlines()
    stderr_lines = result.stderr.splitlines()
    combined_lines = stdout_lines + stderr_lines

    marker_idx: int | None = None
    payload_str = ""
    for idx in range(len(combined_lines) - 1, -1, -1):
        if combined_lines[idx].startswith(MARKER):
            marker_idx = idx
            payload_str = combined_lines[idx][len(MARKER):]
            break

    if marker_idx is not None:
        diag_lines = combined_lines[:marker_idx] + combined_lines[marker_idx + 1 :]
    else:
        diag_lines = combined_lines
    diagnostics = "\n".join(diag_lines)

    if _EGO_LOGIN_ERR_RE.search(diagnostics):
        raise SlackFetchError("Ego Lite Slack session needs login")
    if _EGO_API_ERR_RE.search(diagnostics):
        raise SlackFetchError("Ego Lite reported a Slack API or browser error")
    if result.returncode != 0:
        raise SlackFetchError(f"Ego Lite exited {result.returncode}")
    if marker_idx is None:
        raise SlackFetchError("Ego Lite returned no payload marker")

    try:
        parsed = json.loads(payload_str)
    except (ValueError, TypeError):
        raise SlackFetchError("Ego Lite returned invalid JSON payload") from None

    if not isinstance(parsed, dict):
        raise SlackFetchError("Ego Lite returned invalid payload schema")
    return parsed


# ---------------------------------------------------------------------------
# Pure deterministic post-processing (100% unit-testable)
# ---------------------------------------------------------------------------
def _truncate(text: str, limit: int) -> str:
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def clean_slack_text(text: str, user_names: dict[str, str] | None = None) -> str:
    """Strip Slack mrkdwn links/mentions/entities into compact human-readable text."""
    if not text:
        return ""
    names = user_names or {}
    out = str(text)

    def _replace_user(match: re.Match[str]) -> str:
        uid, label = match.group(1), match.group(2)
        resolved = label or names.get(uid) or uid
        return f"@{resolved.lstrip('@')}"

    def _replace_subteam(match: re.Match[str]) -> str:
        sid, label = match.group(1), match.group(2)
        if label:
            return label if label.startswith("@") else f"@{label}"
        if SUBTEAM_ID and sid == SUBTEAM_ID:
            return SUBTEAM_HANDLE
        return "@team"

    def _replace_channel(match: re.Match[str]) -> str:
        cid, label = match.group(1), match.group(2)
        return f"#{(label or cid).lstrip('#')}"

    out = _SLACK_USER_MENTION_RE.sub(_replace_user, out)
    out = _SLACK_SUBTEAM_RE.sub(_replace_subteam, out)
    out = _SLACK_SPECIAL_RE.sub(lambda m: f"@{m.group(1).lower()}", out)
    out = _SLACK_CHANNEL_RE.sub(_replace_channel, out)
    out = _SLACK_LINK_RE.sub(lambda m: m.group(2), out)
    out = _SLACK_BARE_LINK_RE.sub(lambda m: m.group(1), out)
    out = html.unescape(out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def build_permalink(
    host: str,
    channel_id: str,
    ts: str,
    thread_ts: str | None = None,
) -> str:
    """Build a canonical Slack archive permalink (including thread params when needed)."""
    p = "p" + str(ts).replace(".", "")
    base = f"https://{host}/archives/{channel_id}/{p}"
    if thread_ts and str(thread_ts) != str(ts):
        return f"{base}?thread_ts={thread_ts}&cid={channel_id}"
    return base


def _parse_slack_ts(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def slack_ts_to_iso(ts: Any, tz: dt.tzinfo) -> str:
    """Convert a Slack epoch timestamp string to an ISO-8601 timestamp."""
    epoch = _parse_slack_ts(ts)
    if epoch is None:
        return dt.datetime.now(tz).isoformat(timespec="seconds")
    return dt.datetime.fromtimestamp(epoch, tz=tz).isoformat(timespec="seconds")


def is_trivial_ack(text: str) -> bool:
    """Return True for emoji-only messages or trivial <= 4 word closing acks (no `?`)."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    if "?" in stripped:
        return False
    without_shortcodes = _SLACK_EMOJI_SHORTCODE_RE.sub(" ", stripped)
    # Remove Unicode emojis, symbols, and punctuation; keep word letters/digits/apostrophes
    alnum_only = re.sub(r"[^\w']+", " ", without_shortcodes, flags=re.UNICODE)
    alnum_only = re.sub(r"_+", " ", alnum_only).strip()
    if not alnum_only:
        return True
    words = alnum_only.split()
    if len(words) > 4:
        return False
    norm = " ".join(words).lower()
    return bool(_TRIVIAL_ACK_RE.match(norm))


def _is_pr_noise(
    cleaned_text: str,
    raw_text: str = "",
    url: str = "",
    attachments: list[dict[str, Any]] | None = None,
) -> bool:
    """Return True when a Slack message is PR review noise or a GitHub PR link/announcement."""
    if home_snapshot.is_pr_review_item(cleaned_text, url):
        return True
    if raw_text and (
        home_snapshot.is_pr_review_item(raw_text, url)
        or _PR_URL_IN_TEXT_RE.search(raw_text)
    ):
        return True
    if cleaned_text and _PR_URL_IN_TEXT_RE.search(cleaned_text):
        return True
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        att_link = str(att.get("link") or "")
        att_text = f"{att.get('title') or ''} {att.get('text') or ''}".strip()
        if (
            (att_link and (_PR_URL_IN_TEXT_RE.search(att_link) or home_snapshot.is_pr_review_item("", att_link)))
            or (att_text and (home_snapshot.is_pr_review_item(att_text, att_link) or _PR_URL_IN_TEXT_RE.search(att_text)))
        ):
            return True
    return False


def _user_reacted(reactions: Any, user_id: str) -> bool:
    if not isinstance(reactions, list):
        return False
    for reaction in reactions:
        if not isinstance(reaction, dict):
            continue
        users = reaction.get("users")
        if isinstance(users, list) and user_id in users:
            return True
    return False


def _is_bot_message(msg: dict[str, Any]) -> bool:
    if msg.get("bot_id") or msg.get("is_bot"):
        return True
    user = str(msg.get("user") or "")
    if not user or user == "USLACKBOT":
        return True
    return False


def _extract_snippet(
    msg: dict[str, Any] | None,
    user_names: dict[str, str],
    *,
    fallback: str = "",
) -> tuple[str, str]:
    """Return (cleaned_snippet, raw_text) for a message dict."""
    if not isinstance(msg, dict):
        return clean_slack_text(fallback, user_names), fallback
    raw_text = str(msg.get("rawText") or msg.get("text") or msg.get("resolvedText") or "")
    preferred = str(msg.get("resolvedText") or msg.get("text") or msg.get("rawText") or "")
    cleaned = clean_slack_text(preferred, user_names)
    if cleaned:
        return cleaned, raw_text
    for att in msg.get("attachments") or []:
        if isinstance(att, dict):
            cand = str(att.get("title") or att.get("text") or "")
            cleaned_att = clean_slack_text(cand, user_names)
            if cleaned_att:
                return cleaned_att, raw_text or cand
    for f in msg.get("files") or []:
        if isinstance(f, dict):
            fname = clean_slack_text(str(f.get("name") or ""), user_names)
            if fname:
                return fname, raw_text or fname
    return clean_slack_text(fallback, user_names), raw_text


def _channel_display(channel: Any, fallback_id: str) -> tuple[str, bool]:
    """Return (channel_label, is_dm) for a To-do channel metadata block."""
    if isinstance(channel, dict):
        kind = str(channel.get("kind") or "")
        if kind == "dm":
            return str(channel.get("label") or "DM"), True
        name = str(channel.get("name") or "").strip().lstrip("#")
        if name:
            return f"#{name}", False
        label = str(channel.get("label") or "").strip()
        if label:
            return label, False
    return fallback_id, fallback_id.startswith("D")


def _format_todo_item(
    row: dict[str, Any],
    *,
    host: str,
    tz: dt.tzinfo,
    user_names: dict[str, str],
) -> tuple[tuple[str, str], float, dict[str, Any]] | None:
    if row.get("error"):
        return None
    item_id = str(row.get("item_id") or "").strip()
    ts = str(row.get("ts") or "").strip()
    if not item_id or not ts:
        return None

    target = row.get("target") if isinstance(row.get("target"), dict) else None
    attachments = (target.get("attachments") if target else None) or []
    snippet, raw_text = _extract_snippet(target, user_names, fallback="Open Slack To-do")
    thread_ts = str(row.get("thread_ts") or (target.get("thread_ts") if target else "") or "").strip() or None
    permalink = str(row.get("permalink") or "").strip() or build_permalink(host, item_id, ts, thread_ts)

    if _is_pr_noise(snippet, raw_text, permalink, attachments):
        return None

    author = clean_slack_text(str((target.get("authorName") if target else "") or ""), user_names)
    if not author:
        author = clean_slack_text(str((target.get("user") if target else "") or "Slack"), user_names) or "Slack"

    channel_label, is_dm = _channel_display(row.get("channel"), item_id)
    if is_dm:
        title = _truncate(f"{author} DM: {snippet}", 110)
    else:
        title = _truncate(f"{author} in {channel_label}: {snippet}", 110)

    date_due = row.get("date_due")
    has_due = isinstance(date_due, (int, float)) and not isinstance(date_due, bool) and date_due > 0
    kind = "due" if has_due else "action"
    epoch = _parse_slack_ts(ts) or 0.0

    prefill = _truncate(f"Handle Slack To-do from {author} ({permalink}): {snippet}", 240)
    full_text = home_vetting.sanitize_text(snippet, limit=MAX_SLACK_TEXT_CHARS)
    item: dict[str, Any] = {
        "id": f"slack-todo:{item_id}:{ts}",
        "kind": kind,
        "title": title,
        "text": full_text,
        "url": permalink,
        "ts": slack_ts_to_iso(ts, tz),
        "scope": "work",
        "prefill": prefill,
    }
    return ((item_id, ts), epoch, item)


def _format_dm_item(
    row: dict[str, Any],
    *,
    host: str,
    self_user_id: str,
    now_epoch: float,
    tz: dt.tzinfo,
    user_names: dict[str, str],
) -> tuple[tuple[str, str], float, dict[str, Any]] | None:
    ch = str(row.get("channel_id") or "").strip()
    if not ch:
        return None
    messages = row.get("messages")
    if not isinstance(messages, list) or not messages:
        return None

    # Find latest top-level message (skipping subtypes like channel_join)
    top_candidates = [
        m for m in messages
        if isinstance(m, dict) and not m.get("subtype") and _parse_slack_ts(m.get("ts")) is not None
    ]
    if not top_candidates:
        return None
    latest_top = max(top_candidates, key=lambda m: _parse_slack_ts(m.get("ts")) or 0.0)

    effective = latest_top
    reply_count = int(latest_top.get("reply_count") or 0)
    replies = row.get("replies")
    if reply_count > 0 and isinstance(replies, list) and replies:
        reply_candidates = [
            r for r in replies
            if isinstance(r, dict) and not r.get("subtype") and _parse_slack_ts(r.get("ts")) is not None
        ]
        if reply_candidates:
            effective = max(reply_candidates, key=lambda r: _parse_slack_ts(r.get("ts")) or 0.0)

    effective_ts = str(effective.get("ts") or "").strip()
    epoch = _parse_slack_ts(effective_ts)
    if epoch is None or epoch < (now_epoch - DM_WINDOW_DAYS * 86400):
        return None

    if str(effective.get("user") or "") == self_user_id:
        return None
    if _is_bot_message(effective):
        return None
    if _user_reacted(effective.get("reactions"), self_user_id):
        return None

    snippet, raw_text = _extract_snippet(effective, user_names)
    if not snippet or is_trivial_ack(snippet):
        return None

    thread_ts = str(effective.get("thread_ts") or "").strip() or None
    if effective is not latest_top and not thread_ts:
        thread_ts = str(latest_top.get("ts") or "").strip() or None
    permalink = build_permalink(host, ch, effective_ts, thread_ts)

    if _is_pr_noise(snippet, raw_text, permalink, effective.get("attachments")):
        return None

    author = clean_slack_text(str(effective.get("authorName") or ""), user_names)
    if not author:
        uid = str(effective.get("user") or "")
        author = user_names.get(uid) or uid or "Someone"

    title = _truncate(f"{author}: {snippet}", 110)
    prefill = _truncate(f"Draft a Slack reply to {author} ({permalink}): {snippet}", 240)
    full_text = home_vetting.sanitize_text(snippet, limit=MAX_SLACK_TEXT_CHARS)
    item: dict[str, Any] = {
        "id": f"slack-dm:{ch}:{effective_ts}",
        "kind": "reply",
        "title": title,
        "text": full_text,
        "url": permalink,
        "ts": slack_ts_to_iso(effective_ts, tz),
        "scope": "work",
        "prefill": prefill,
    }
    if effective is not latest_top:
        parent_snippet, _ = _extract_snippet(latest_top, user_names)
        if parent_snippet:
            parent_author = clean_slack_text(str(latest_top.get("authorName") or ""), user_names)
            if not parent_author:
                puid = str(latest_top.get("user") or "")
                parent_author = user_names.get(puid) or ""
            ctx_raw = f"{parent_author}: {parent_snippet}" if parent_author else parent_snippet
            item["threadContext"] = home_vetting.sanitize_text(ctx_raw, limit=MAX_THREAD_CONTEXT_CHARS)
    return ((ch, effective_ts), epoch, item)


def _format_mention_item(
    row: dict[str, Any],
    *,
    host: str,
    self_user_id: str,
    now_epoch: float,
    tz: dt.tzinfo,
    user_names: dict[str, str],
) -> tuple[tuple[str, str], float, dict[str, Any]] | None:
    ch = str(row.get("channel_id") or "").strip()
    msg = row.get("message") if isinstance(row.get("message"), dict) else row
    ts = str(row.get("ts") or msg.get("ts") or "").strip()
    if not ch or not ts:
        return None

    epoch = _parse_slack_ts(ts)
    if epoch is None or epoch < (now_epoch - MENTION_WINDOW_DAYS * 86400):
        return None

    if msg.get("subtype"):
        return None
    if str(msg.get("user") or "") == self_user_id:
        return None
    if _is_bot_message(msg):
        return None

    # Check reactions on target message (and on matching reply entry if present)
    if _user_reacted(msg.get("reactions"), self_user_id) or _user_reacted(row.get("reactions"), self_user_id):
        return None

    replies = row.get("replies") if isinstance(row.get("replies"), list) else []
    for rep in replies:
        if not isinstance(rep, dict):
            continue
        rep_ts = str(rep.get("ts") or "").strip()
        if rep_ts == ts and _user_reacted(rep.get("reactions"), self_user_id):
            return None
        rep_epoch = _parse_slack_ts(rep_ts)
        if rep_epoch is not None and rep_epoch > epoch and str(rep.get("user") or "") == self_user_id:
            return None

    thread_ts = str(row.get("thread_ts") or msg.get("thread_ts") or "").strip() or None
    is_thread_reply = bool(thread_ts and thread_ts != ts)
    if not is_thread_reply:
        recent = row.get("recentMessages") if isinstance(row.get("recentMessages"), list) else []
        for rec in recent:
            if not isinstance(rec, dict) or rec.get("subtype"):
                continue
            rec_epoch = _parse_slack_ts(rec.get("ts"))
            if rec_epoch is not None and rec_epoch > epoch and str(rec.get("user") or "") == self_user_id:
                return None

    snippet, raw_text = _extract_snippet(msg, user_names)
    if not snippet:
        return None

    permalink = str(row.get("permalink") or "").strip() or build_permalink(host, ch, ts, thread_ts)
    if _is_pr_noise(snippet, raw_text, permalink, msg.get("attachments")):
        return None

    author = clean_slack_text(str(msg.get("authorName") or ""), user_names)
    if not author:
        uid = str(msg.get("user") or "")
        author = user_names.get(uid) or uid or "Someone"

    channel_name = str(row.get("channel_name") or "").strip().lstrip("#") or ch
    title = _truncate(f"{author} in #{channel_name}: {snippet}", 110)
    prefill = _truncate(
        f"Review Slack mention from {author} in #{channel_name} ({permalink}) and draft a reply if needed.",
        240,
    )
    full_text = home_vetting.sanitize_text(snippet, limit=MAX_SLACK_TEXT_CHARS)
    item: dict[str, Any] = {
        "id": f"slack-mention:{ch}:{ts}",
        "kind": "reply",
        "title": title,
        "text": full_text,
        "url": permalink,
        "ts": slack_ts_to_iso(ts, tz),
        "scope": "work",
        "prefill": prefill,
    }
    if is_thread_reply and replies:
        parent_msg = next(
            (r for r in replies if isinstance(r, dict) and str(r.get("ts") or "").strip() == thread_ts),
            None,
        )
        if parent_msg is None and isinstance(replies[0], dict) and str(replies[0].get("ts") or "").strip() != ts:
            parent_msg = replies[0]
        if parent_msg is not None:
            parent_snippet, _ = _extract_snippet(parent_msg, user_names)
            if parent_snippet:
                parent_author = clean_slack_text(str(parent_msg.get("authorName") or ""), user_names)
                if not parent_author:
                    puid = str(parent_msg.get("user") or "")
                    parent_author = user_names.get(puid) or ""
                ctx_raw = f"{parent_author}: {parent_snippet}" if parent_author else parent_snippet
                item["threadContext"] = home_vetting.sanitize_text(ctx_raw, limit=MAX_THREAD_CONTEXT_CHARS)
    return ((ch, ts), epoch, item)


def _build_recent_activity(
    raw_activity: Any,
    *,
    host: str,
    now_epoch: float,
    tz: dt.tzinfo,
    user_names: dict[str, str],
) -> dict[str, list[dict[str, Any]]]:
    """Normalize read-only sentMessages (14d) and recentChannelMessages (7d) for vetting."""
    if not isinstance(raw_activity, dict):
        return {"sentMessages": [], "recentChannelMessages": []}

    sent_cutoff = now_epoch - SENT_WINDOW_DAYS * 86400
    chan_cutoff = now_epoch - CHANNEL_ACTIVITY_WINDOW_DAYS * 86400

    sent_rows: list[tuple[float, dict[str, Any]]] = []
    for row in raw_activity.get("sentMessages") or []:
        if not isinstance(row, dict):
            continue
        ts = str(row.get("ts") or "").strip()
        epoch = _parse_slack_ts(ts)
        if epoch is None or epoch < sent_cutoff:
            continue
        cleaned = clean_slack_text(str(row.get("text") or row.get("rawText") or ""), user_names)
        text = home_vetting.sanitize_text(cleaned, limit=220)
        if not text:
            continue
        ch_id = str(row.get("channel_id") or "").strip()
        channel = str(row.get("channel") or ch_id or "").strip()
        permalink = str(row.get("permalink") or "").strip() or (
            build_permalink(host, ch_id, ts) if ch_id else ""
        )
        date_str = dt.datetime.fromtimestamp(epoch, tz=tz).date().isoformat()
        sent_rows.append((
            epoch,
            {
                "channel": channel,
                "ts": ts,
                "date": date_str,
                "text": text,
                "permalink": permalink,
            },
        ))
    sent_rows.sort(key=lambda r: -r[0])

    chan_rows: list[tuple[float, dict[str, Any]]] = []
    for row in raw_activity.get("recentChannelMessages") or []:
        if not isinstance(row, dict):
            continue
        ts = str(row.get("ts") or "").strip()
        epoch = _parse_slack_ts(ts)
        if epoch is None or epoch < chan_cutoff:
            continue
        cleaned = clean_slack_text(str(row.get("text") or row.get("rawText") or ""), user_names)
        text = home_vetting.sanitize_text(cleaned, limit=200)
        if not text:
            continue
        channel = str(row.get("channel") or row.get("channel_id") or "").strip()
        author = clean_slack_text(str(row.get("author") or row.get("authorName") or ""), user_names)
        date_str = dt.datetime.fromtimestamp(epoch, tz=tz).date().isoformat()
        chan_rows.append((
            epoch,
            {
                "channel": channel,
                "author": author,
                "date": date_str,
                "text": text,
            },
        ))
    chan_rows.sort(key=lambda r: -r[0])

    return {
        "sentMessages": [r[1] for r in sent_rows[:40]],
        "recentChannelMessages": [r[1] for r in chan_rows[:25]],
    }


def _build_inbound_messages(
    raw: dict[str, Any],
    *,
    self_user_id: str,
    now_epoch: float,
    tz: dt.tzinfo,
    user_names: dict[str, str],
) -> list[dict[str, Any]]:
    """Newest messages other people sent the user (DMs, DM threads, mention threads, ledger threads).

    Read-only context for freshness rule a: a counterparty's reply after a ledger entry retires it.
    """
    cutoff = now_epoch - INBOUND_WINDOW_DAYS * 86400
    rows: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

    def _add(msg: Any, channel_id: str, channel_label: str) -> None:
        if not isinstance(msg, dict) or msg.get("subtype"):
            return
        ts = str(msg.get("ts") or "").strip()
        epoch = _parse_slack_ts(ts)
        if epoch is None or epoch < cutoff or not channel_id:
            return
        if str(msg.get("user") or "") == self_user_id or _is_bot_message(msg):
            return
        text = home_vetting.sanitize_text(
            clean_slack_text(str(msg.get("text") or msg.get("rawText") or ""), user_names),
            limit=240,
        )
        if not text:
            return
        author = clean_slack_text(str(msg.get("authorName") or ""), user_names)
        if not author:
            uid = str(msg.get("user") or "")
            author = user_names.get(uid) or uid
        if not author:
            return
        key = (channel_id, ts)
        if key in rows:
            return
        rows[key] = (epoch, {
            "author": home_vetting.sanitize_text(author, limit=60),
            "channel_id": channel_id,
            "channel": channel_label,
            "ts": ts,
            "date": dt.datetime.fromtimestamp(epoch, tz=tz).date().isoformat(),
            "threadTs": str(msg.get("thread_ts") or "").strip() or None,
            "text": text,
        })

    for row in raw.get("dms") or []:
        if not isinstance(row, dict):
            continue
        ch = str(row.get("channel_id") or "")
        for msg in [*(row.get("messages") or []), *(row.get("replies") or [])]:
            _add(msg, ch, "DM")
        for thread in row.get("threads") or []:
            for msg in thread if isinstance(thread, list) else []:
                _add(msg, ch, "DM")
    for row in raw.get("mentions") or []:
        if not isinstance(row, dict):
            continue
        ch = str(row.get("channel_id") or "")
        label = "DM" if row.get("is_im") else f"#{row.get('channel_name') or ch}"
        for msg in [row.get("message"), *(row.get("replies") or []), *(row.get("recentMessages") or [])]:
            _add(msg, ch, label)
    for row in raw.get("ledgerRefs") or []:
        if not isinstance(row, dict):
            continue
        ch = str(row.get("channel_id") or "")
        for msg in row.get("messages") or []:
            _add(msg, ch, "DM" if ch.startswith("D") else ch)

    ordered = sorted(rows.values(), key=lambda r: -r[0])
    return [r[1] for r in ordered[:MAX_INBOUND_MESSAGES]]


def collect_jira_keys(
    slack_payload: dict[str, Any] | None = None,
    *,
    ledger_path: Path | None = None,
    hex_reports_dir: Path | None = None,
    now_dt: dt.datetime | None = None,
    max_keys: int = MAX_JIRA_KEYS,
) -> list[str]:
    """Collect unique Jira keys across Slack cache items, ledger.md, and recent Hex action reports."""
    if max_keys <= 0:
        return []
    keys: list[str] = []
    seen: set[str] = set()

    def _scan_text(text: Any) -> None:
        if not text or len(keys) >= max_keys:
            return
        for match in JIRA_KEY_RE.findall(str(text)):
            if match not in seen:
                seen.add(match)
                keys.append(match)
                if len(keys) >= max_keys:
                    return

    # 1. Slack cache items & recent activity
    if isinstance(slack_payload, dict):
        for item in slack_payload.get("actionItems") or []:
            if isinstance(item, dict):
                for field in ("title", "text", "threadContext", "prefill", "url"):
                    _scan_text(item.get(field))
        recent = slack_payload.get("recentActivity")
        if isinstance(recent, dict):
            for bucket in ("sentMessages", "recentChannelMessages"):
                for row in recent.get(bucket) or []:
                    if isinstance(row, dict):
                        _scan_text(row.get("text"))

    # 2. Slack sweep ledger
    resolved_ledger = ledger_path or config.SLACK_SWEEP_LEDGER_FILE
    if len(keys) < max_keys and resolved_ledger.is_file():
        try:
            _scan_text(resolved_ledger.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass

    # 3. Recent Hex action reports (last 14 days, newest first)
    resolved_reports = hex_reports_dir or config.HEX_ACTION_REPORTS_DIR
    if len(keys) < max_keys and resolved_reports.is_dir():
        current = now_dt or _local_now()
        cutoff_date = (current - dt.timedelta(days=14)).date()
        report_files: list[tuple[dt.date, str, Path]] = []
        try:
            for path in resolved_reports.glob("*.md"):
                m = _REPORT_DATE_RE.match(path.name)
                if not m:
                    continue
                try:
                    file_date = dt.date.fromisoformat(m.group(1))
                except ValueError:
                    continue
                if file_date >= cutoff_date:
                    report_files.append((file_date, path.name, path))
        except OSError:
            report_files = []
        report_files.sort(key=lambda r: (r[0], r[1]), reverse=True)
        for _, _, path in report_files[:20]:
            if len(keys) >= max_keys:
                break
            try:
                _scan_text(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue

    return keys


def render_jira_repl_script(keys: list[str]) -> str:
    """Render a strictly read-only batched Jira status lookup script for `aside repl`."""
    valid_keys = [k for k in keys if isinstance(k, str) and _STRICT_JIRA_KEY_RE.match(k)][:MAX_JIRA_KEYS]
    keys_json = json.dumps(valid_keys)
    base_url_json = json.dumps(f"{JIRA_BASE_URL}/rest/api/3/search/jql")
    marker_json = json.dumps(JIRA_MARKER)
    return (
        f"const keys = {keys_json};\n"
        f"const jql = 'key in (' + keys.join(',') + ')';\n"
        f"const url = {base_url_json}\n"
        f"  + '?jql=' + encodeURIComponent(jql)\n"
        f"  + '&fields=' + encodeURIComponent('status,resolution,updated,summary,parent,comment')\n"
        f"  + '&maxResults=' + keys.length;\n"
        f"const res = await fetch(url, {{\n"
        f"  method: 'GET',\n"
        f"  headers: {{ 'Accept': 'application/json' }}\n"
        f"}});\n"
        f"if (!res.ok) {{\n"
        f"  console.log({marker_json} + JSON.stringify({{ ok: false, status: res.status, issues: {{}} }}));\n"
        f"}} else {{\n"
        f"  const data = await res.json();\n"
        f"  const issues = {{}};\n"
        f"  for (const issue of (Array.isArray(data.issues) ? data.issues : [])) {{\n"
        f"    const key = issue && issue.key;\n"
        f"    if (!key) continue;\n"
        f"    const f = issue.fields || {{}};\n"
        f"    const entry = {{\n"
        f"      status: (f.status && f.status.name) || '',\n"
        f"      resolution: (f.resolution && f.resolution.name) || '',\n"
        f"      updated: typeof f.updated === 'string' ? f.updated.slice(0, 10) : '',\n"
        f"      summary: typeof f.summary === 'string' ? f.summary.slice(0, 140) : ''\n"
        f"    }};\n"
        f"    const parentStatus = f.parent && f.parent.fields && f.parent.fields.status && f.parent.fields.status.name;\n"
        f"    if (parentStatus) entry.parentStatus = parentStatus;\n"
        f"    const comments = (f.comment && Array.isArray(f.comment.comments)) ? f.comment.comments : [];\n"
        f"    const last = comments.length ? comments[comments.length - 1] : null;\n"
        f"    if (last) {{\n"
        f"      const flat = (node) => !node ? '' : (typeof node.text === 'string' ? node.text : '')\n"
        f"        + (Array.isArray(node.content) ? node.content.map(flat).join(' ') : '');\n"
        f"      entry.lastComment = {{\n"
        f"        author: (last.author && last.author.displayName) || '',\n"
        f"        created: typeof last.created === 'string' ? last.created.slice(0, 16) : '',\n"
        f"        text: flat(last.body).replace(/\\s+/g, ' ').trim().slice(0, 200)\n"
        f"      }};\n"
        f"    }}\n"
        f"    issues[key] = entry;\n"
        f"  }}\n"
        f"  console.log({marker_json} + JSON.stringify({{ ok: true, issues }}));\n"
        f"}}\n"
    )


def fetch_jira_statuses(
    keys: list[str],
    *,
    aside_bin: str | None = None,
    account: str | None = None,
    timeout: int = JIRA_FETCH_TIMEOUT_SEC,
) -> dict[str, dict[str, Any]]:
    """Fetch live Jira ticket statuses in one batched read-only `aside repl` call (fail-safe)."""
    valid_keys: list[str] = []
    seen: set[str] = set()
    for raw_key in keys:
        if not isinstance(raw_key, str):
            continue
        norm = raw_key.strip().upper()
        if _STRICT_JIRA_KEY_RE.match(norm) and norm not in seen:
            seen.add(norm)
            valid_keys.append(norm)
            if len(valid_keys) >= MAX_JIRA_KEYS:
                break
    if not valid_keys or not JIRA_BASE_URL:
        return {}

    binary = aside_bin or config.ASIDE_BIN or ASIDE_BIN
    acct = account if account is not None else (config.ASIDE_ACCOUNT or ASIDE_ACCOUNT)
    cmd = [binary, "repl"]
    if acct:
        cmd.extend(["--account", acct])
    cmd.extend(["--file", "-"])

    script = render_jira_repl_script(valid_keys)
    try:
        proc = subprocess.run(
            cmd,
            input=script,
            text=True,
            capture_output=True,
            timeout=max(5, int(timeout)),
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}

    payload_str = ""
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(JIRA_MARKER):
            payload_str = line[len(JIRA_MARKER):]
            break
    if not payload_str:
        return {}

    try:
        parsed = json.loads(payload_str)
    except (ValueError, TypeError):
        return {}
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        return {}

    raw_issues = parsed.get("issues")
    if not isinstance(raw_issues, dict):
        return {}

    sanitized: dict[str, dict[str, Any]] = {}
    for key, info in raw_issues.items():
        if not isinstance(key, str) or not isinstance(info, dict):
            continue
        norm_key = key.strip().upper()
        if not _STRICT_JIRA_KEY_RE.match(norm_key):
            continue
        status = home_vetting.sanitize_text(info.get("status") or "", limit=40)
        if not status:
            continue
        entry: dict[str, Any] = {
            "status": status,
            "resolution": home_vetting.sanitize_text(info.get("resolution") or "", limit=40),
            "updated": home_vetting.sanitize_text(str(info.get("updated") or "")[:10], limit=16),
            "summary": home_vetting.sanitize_text(info.get("summary") or "", limit=140),
        }
        parent_status = home_vetting.sanitize_text(info.get("parentStatus") or "", limit=40)
        if parent_status:
            entry["parentStatus"] = parent_status
        last_comment = info.get("lastComment")
        if isinstance(last_comment, dict):
            author = home_vetting.sanitize_text(last_comment.get("author") or "", limit=60)
            created = home_vetting.sanitize_text(str(last_comment.get("created") or "")[:16], limit=20)
            if author and re.match(r"^\d{4}-\d{2}-\d{2}", created):
                entry["lastComment"] = {
                    "author": author,
                    "created": created,
                    "text": home_vetting.sanitize_text(last_comment.get("text") or "", limit=200),
                }
        sanitized[norm_key] = entry
        if len(sanitized) >= MAX_JIRA_KEYS:
            break
    return sanitized


def build_slack_cache_payload(
    raw: dict[str, Any],
    *,
    now_dt: dt.datetime | None = None,
    max_items: int = MAX_ACTION_ITEMS,
    jira_statuses: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Transform raw Ego Lite Slack data into the deterministic slack-sweep-cache schema."""
    current = now_dt or _local_now()
    if current.tzinfo is None:
        current = current.astimezone()
    tz = current.tzinfo
    now_epoch = current.timestamp()

    host = str(raw.get("host") or SLACK_HOST)
    self_user_id = str(raw.get("selfUserId") or SELF_USER_ID)
    raw_names = raw.get("userNames")
    user_names = (
        {str(k): str(v) for k, v in raw_names.items() if k and v}
        if isinstance(raw_names, dict)
        else {}
    )

    seen_keys: set[tuple[str, str]] = set()
    collected: list[tuple[str, float, dict[str, Any]]] = []

    # Priority 1: Open Slack To-dos
    for row in raw.get("todos") or []:
        if not isinstance(row, dict):
            continue
        parsed = _format_todo_item(row, host=host, tz=tz, user_names=user_names)
        if parsed is None:
            continue
        key, epoch, item = parsed
        if key in seen_keys:
            continue
        seen_keys.add(key)
        collected.append(("todos", epoch, item))

    # Priority 2: Unanswered Direct Messages
    for row in raw.get("dms") or []:
        if not isinstance(row, dict):
            continue
        parsed = _format_dm_item(
            row,
            host=host,
            self_user_id=self_user_id,
            now_epoch=now_epoch,
            tz=tz,
            user_names=user_names,
        )
        if parsed is None:
            continue
        key, epoch, item = parsed
        if key in seen_keys:
            continue
        seen_keys.add(key)
        collected.append(("dms", epoch, item))

    # Priority 3: Unanswered Mentions
    for row in raw.get("mentions") or []:
        if not isinstance(row, dict):
            continue
        parsed = _format_mention_item(
            row,
            host=host,
            self_user_id=self_user_id,
            now_epoch=now_epoch,
            tz=tz,
            user_names=user_names,
        )
        if parsed is None:
            continue
        key, epoch, item = parsed
        if key in seen_keys:
            continue
        seen_keys.add(key)
        collected.append(("mentions", epoch, item))

    # Sort newest-first within each kind (`reply` -> `due` -> `action`)
    collected.sort(
        key=lambda entry: (
            home_snapshot._TODO_KIND_PRIORITY.get(entry[2]["kind"], 9),
            -entry[1],
            entry[2]["id"],
        )
    )
    capped = collected[: max(1, int(max_items))] if max_items > 0 else []

    counts = {"todos": 0, "dms": 0, "mentions": 0, "actionItems": len(capped)}
    for category, _, _ in capped:
        counts[category] += 1

    recent_activity = _build_recent_activity(
        raw.get("recentActivity"),
        host=host,
        now_epoch=now_epoch,
        tz=tz,
        user_names=user_names,
    )
    recent_activity["inboundMessages"] = _build_inbound_messages(
        raw,
        self_user_id=self_user_id,
        now_epoch=now_epoch,
        tz=tz,
        user_names=user_names,
    )

    return {
        "version": CACHE_VERSION,
        "updatedAt": current.isoformat(timespec="seconds"),
        "source": CACHE_SOURCE,
        "counts": counts,
        "actionItems": [entry[2] for entry in capped],
        "recentActivity": recent_activity,
        "jiraStatuses": jira_statuses if isinstance(jira_statuses, dict) else {},
    }


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Atomically write JSON with `0o600` permissions in the target directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            mode="w",
            encoding="utf-8",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _refresh_home_snapshot(
    cache_output: Path,
    snapshot_output: Path,
    *,
    vetting_output: Path | None = None,
) -> None:
    """Immediately refresh home-snapshot.json using the newly written Slack cache & vetting."""
    prev_cache_path = config.SLACK_SWEEP_CACHE_FILE
    prev_vetting_path = config.HOME_VETTING_FILE
    try:
        if cache_output != prev_cache_path:
            config.SLACK_SWEEP_CACHE_FILE = cache_output
        if vetting_output is not None and vetting_output != prev_vetting_path:
            config.HOME_VETTING_FILE = vetting_output
        asyncio.run(home_snapshot.collect_and_save(snapshot_output))
    finally:
        config.SLACK_SWEEP_CACHE_FILE = prev_cache_path
        config.HOME_VETTING_FILE = prev_vetting_path


def _run_vetting_pass(
    *,
    cache_output: Path,
    vetting_output: Path,
    force_vet: bool = False,
) -> dict[str, Any]:
    """Run hash-gated Vertex AI vetting using the latest Slack sweep cache."""
    return asyncio.run(
        home_vetting.vet_home_snapshot(
            now_dt=_local_now(),
            vetting_path=vetting_output,
            slack_cache_path=cache_output,
            force=force_vet,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Zero-token Slack sweep cache feeder for Aside Relay homepage.",
    )
    parser.add_argument(
        "--output",
        type=lambda value: Path(value).expanduser(),
        default=config.SLACK_SWEEP_CACHE_FILE,
        help="Destination Slack sweep cache JSON path.",
    )
    parser.add_argument(
        "--snapshot-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_SNAPSHOT_FILE,
        help="Destination home snapshot JSON path to refresh immediately.",
    )
    parser.add_argument(
        "--vetting-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_VETTING_FILE,
        help="Destination home-vetting.json path for Vertex AI vetting.",
    )
    parser.add_argument(
        "--proactive-output",
        type=lambda value: Path(value).expanduser(),
        default=config.HOME_PROACTIVE_FILE,
        help="Destination home-proactive.json path.",
    )
    parser.add_argument(
        "--no-snapshot",
        action="store_true",
        help="Skip refreshing home-snapshot.json after writing the Slack cache.",
    )
    parser.add_argument(
        "--no-vet",
        action="store_true",
        help="Skip Vertex AI vetting and proactive generation.",
    )
    parser.add_argument(
        "--force-vet",
        action="store_true",
        help="Force fresh Vertex AI vetting and proactive generation.",
    )
    parser.add_argument(
        "--skip-slack",
        action="store_true",
        help="Skip the Ego Lite Slack scan and run vetting, snapshot refresh, and proactive generation.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass OFF-switch and dark-wake guards.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Collect and build the Slack cache payload without writing files.",
    )
    parser.add_argument(
        "--stdout",
        action="store_true",
        help="Print the built Slack sweep cache JSON to stdout.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_SOFT_TIMEOUT_SEC,
        help="Soft Ego Lite timeout in seconds (default: 120; hard timeout is +30s).",
    )
    args = parser.parse_args(argv)

    payload: dict[str, Any] | None = None

    if not args.skip_slack and not slack_configured():
        print(
            "SKIP: Slack is not configured (profile slack.teamId, slack.host, slack.selfUserId)",
            file=sys.stderr,
        )
        if args.dry_run:
            return 0
        args.skip_slack = True

    if not args.skip_slack:
        # 1. OFF-switch guard
        off_path = _off_switch_path()
        if not args.force and off_path.exists():
            print(f"SKIP: OFF switch active ({off_path})")
            return 0

        # 2. Mac wake guard
        try:
            if not is_mac_awake(force=args.force):
                print("SKIP: Mac is in dark wake")
                return 0
        except SlackFetchError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

        # 3. Fetch raw Slack state under shared ego-slack.lock
        try:
            raw = fetch_raw_slack_state(soft_timeout=args.timeout)
        except SlackLockContentionError:
            print("SKIP: ego-slack.lock held by another scan")
            return 0
        except SlackFetchError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1

        # 4. Pure deterministic transformation + optional batched live Jira status lookup
        now_dt = _local_now()
        payload = build_slack_cache_payload(raw, now_dt=now_dt)
        try:
            jira_keys = collect_jira_keys(payload, now_dt=now_dt)
            if jira_keys:
                payload["jiraStatuses"] = fetch_jira_statuses(jira_keys)
        except Exception:
            payload["jiraStatuses"] = {}

        if args.stdout:
            print(json.dumps(payload, ensure_ascii=False, indent=2))

        if args.dry_run:
            if not args.stdout:
                c = payload["counts"]
                print(
                    f"DRY-RUN: actionItems={c['actionItems']} "
                    f"(todos={c['todos']}, dms={c['dms']}, mentions={c['mentions']})"
                )
            return 0

        # 5. Atomic write with 0o600 permissions
        try:
            write_json_atomic(args.output, payload)
        except OSError as exc:
            print(f"ERROR: could not write cache file: {type(exc).__name__}", file=sys.stderr)
            return 1
    elif args.dry_run:
        print("DRY-RUN: --skip-slack set; no files written")
        return 0

    # 6. Hash-gated Vertex AI vetting pass (Work + Personal) BEFORE snapshot refresh
    vet_result: dict[str, Any] | None = None
    if args.no_vet:
        print("SKIP: home vetting and proactive generation (--no-vet)", file=sys.stderr)
    else:
        try:
            vet_result = _run_vetting_pass(
                cache_output=args.output,
                vetting_output=args.vetting_output,
                force_vet=args.force_vet,
            )
            if not vet_result.get("ok"):
                print(
                    f"WARN: home vetting failed: {vet_result.get('error') or 'unknown error'}",
                    file=sys.stderr,
                )
                if args.skip_slack:
                    return 1
        except Exception as exc:
            print(f"WARN: home vetting failed: {type(exc).__name__}", file=sys.stderr)
            if args.skip_slack:
                return 1

    # 7. Immediate home-snapshot refresh
    if not args.no_snapshot and not args.dry_run:
        try:
            _refresh_home_snapshot(
                args.output,
                args.snapshot_output,
                vetting_output=args.vetting_output,
            )
        except Exception as exc:
            print(f"ERROR: home snapshot refresh failed: {type(exc).__name__}", file=sys.stderr)
            return 1

    if not args.no_vet:
        proactive_ok = home_proactive.run_offline_pass(
            output=args.proactive_output, snapshot_path=args.snapshot_output, force=args.force_vet,
        )
        if not proactive_ok and args.skip_slack:
            return 1

    if not args.stdout:
        if payload is not None:
            c = payload["counts"]
            print(
                f"OK: updated Slack sweep cache actionItems={c['actionItems']} "
                f"(todos={c['todos']}, dms={c['dms']}, mentions={c['mentions']})"
            )
        else:
            vet_status = (
                f"vetting={vet_result.get('reason') or ('ok' if vet_result.get('ok') else 'error')}"
                if isinstance(vet_result, dict)
                else "vetting=skipped"
            )
            print(f"OK: skipped Slack scan ({vet_status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
