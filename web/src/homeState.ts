import type { ChatSession } from './types';

export type PlaybookSet = 'Work' | 'Personal';
const SET_KEY = 'asideRelayPlaybookSet';

/** Omits leading composer references before shortening the user's first prompt. */
export function promptTitle(prompt = '') {
  let text = prompt.trim();
  const reference = /^\[@(?:file|folder|(?:tab|skill) "(?:\\.|[^"\\\n])*")\]\(/;
  for (let match = reference.exec(text); match; match = reference.exec(text)) {
    let depth = 1;
    let end = match[0].length;
    while (depth && end < text.length && text[end] !== '\n') {
      const character = text[end++];
      if (character === '\\') end++;
      else if (character === '(') depth++;
      else if (character === ')') depth--;
    }
    if (depth) return '';
    text = text.slice(end).trimStart();
  }
  return /^\[@(?:file|folder|tab|skill)\b/.test(text) ? '' : text.slice(0, 72);
}

/** Local weekday office hours supply the default until the user chooses a set. */
export function scheduledSet(now = new Date()): PlaybookSet {
  return now.getDay() >= 1 && now.getDay() <= 5 && now.getHours() >= 8 && now.getHours() < 17 ? 'Work' : 'Personal';
}

export function readPlaybookSet(now = new Date()): PlaybookSet {
  try {
    const saved = localStorage.getItem(SET_KEY);
    if (saved === 'Work' || saved === 'Personal') return saved;
  } catch {}
  return scheduledSet(now);
}

export function savePlaybookSet(set: PlaybookSet) {
  try { localStorage.setItem(SET_KEY, set); } catch {}
}

export function attentionBadge(session: ChatSession) {
  if (session.archived) return;
  if (session.suspensionKind || session.status === 'waiting' || session.status === 'suspended') return 'ACT';
  if (session.status === 'running') return 'LIVE';
  if (session.unread) return 'READY';
}

const priority = { ACT: 0, LIVE: 1, READY: 2 };

/** Orders actionable sessions first, newest within each status. The view caps the result. */
export function liveAndReady(sessions: ChatSession[]) {
  return sessions.flatMap(session => {
    const badge = attentionBadge(session);
    return badge ? [{ session, badge } as const] : [];
  }).sort((a, b) => priority[a.badge] - priority[b.badge] || b.session.mtime - a.session.mtime);
}
