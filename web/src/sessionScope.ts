/** One classifier for chats: Home Today lists and the Chats drawer both use it. */
import type { ChatSession } from './types';
import { clientProfile, profileVersion, type ScopeTermKey } from './profile.ts';

export type SessionKind = 'work' | 'personal' | 'neutral';
export type ScopeName = 'work' | 'personal';

/**
 * Generic name and keyword lists, matched as whole words, case-insensitive. Personal names
 * (family, colleagues), company words and ticket prefixes come from the user's profile
 * ("web.scopeTerms", see profile.ts) and are merged in at runtime.
 */
export const SESSION_SCOPE_TERMS: Record<ScopeTermKey, readonly string[]> = {
  /** Family and private life: a chat naming them is never work. */
  personalPeople: ['parents', 'my parents', 'mum', 'mom', 'dad'],
  /** Team, manager and close colleagues: a chat naming them is work (unless family is named too). */
  workPeople: [],
  /** Work tools, rituals and codes. */
  workTerms: [
    'jira', 'slack', 'notion', 'pr', 'prs', 'pull request', '1:1', '1on1', 'one-on-one', 'handover', 'ooo',
    'out-of-office', 'standup', 'weekly sync', 'retro', 'backlog', 'sprint', 'direct report', 'direct reports',
    'work hours', 'work inbox', 'year-end review',
  ],
  /** Ticket prefixes such as ABC-123 (lower case, without the dash). */
  workTicketPrefixes: [],
  /** Private life, trips, shopping and the user's own projects. */
  personalTerms: [
    'trakt', 'jellyfin', 'discord', 'grocery', 'family', 'pill', 'warranty', 'amazon', 'taxi', 'flight', 'flights',
    'hotel', 'hotels', 'airbnb', 'aside-relay', 'relay homepage', 'movie', 'movies', 'recipe', 'recipes', 'relay',
  ],
  /** Chats about the relay itself: personal, but kept off the Personal Today list. */
  metaTerms: ['aside-relay', 'relay homepage'],
};

/** Generic lists plus the profile's extra terms. */
export function sessionScopeTerms(): Record<ScopeTermKey, readonly string[]> {
  const extra = clientProfile().scopeTerms ?? {};
  const merged = {} as Record<ScopeTermKey, readonly string[]>;
  for (const key of Object.keys(SESSION_SCOPE_TERMS) as ScopeTermKey[]) {
    merged[key] = [...new Set([...SESSION_SCOPE_TERMS[key], ...(extra[key] ?? []).map(term => term.toLowerCase())])];
  }
  return merged;
}

function escape(term: string) {
  return term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/ /g, '\\s+');
}
const NEVER = /(?!)/u;
function wordList(terms: readonly string[]) {
  if (!terms.length) return NEVER;
  // Word edges that also work around "1:1", "h&m" and hyphenated names.
  return new RegExp(`(?<![\\p{L}\\p{N}])(?:${terms.map(escape).join('|')})(?![\\p{L}\\p{N}])`, 'iu');
}

type ScopeRegexes = {
  personalPeople: RegExp; workPeople: RegExp; workTerms: RegExp; workTicket: RegExp; personalTerms: RegExp; meta: RegExp;
};
let built: { version: number; res: ScopeRegexes } | undefined;

function regexes(): ScopeRegexes {
  const version = profileVersion();
  if (built?.version === version) return built.res;
  const terms = sessionScopeTerms();
  const prefixes = terms.workTicketPrefixes.map(prefix => prefix.replace(/[^\p{L}\p{N}]/gu, '')).filter(Boolean);
  const res: ScopeRegexes = {
    personalPeople: wordList(terms.personalPeople),
    workPeople: wordList(terms.workPeople),
    workTerms: wordList(terms.workTerms),
    workTicket: prefixes.length ? new RegExp(`(?<![\\p{L}\\p{N}])(?:${prefixes.join('|')})-\\d+`, 'iu') : NEVER,
    personalTerms: wordList(terms.personalTerms),
    meta: wordList(terms.metaTerms),
  };
  built = { version, res };
  return res;
}

type Classifiable = Pick<ChatSession, 'title'> & Partial<Pick<ChatSession, 'lastPrompt' | 'isPinned'>>;

/**
 * Text Aside or another agent injects around the user's words. The bridge already drops it from
 * lastPrompt (sessions.strip_injected); this guards against older bridges and cached lists, because
 * another chat's title inside an agent-peers notice must never decide this chat's scope.
 */
const INJECTED_BLOCKS = [
  /\[\/?PROMPT_INJECTION_DETECTED\]/g,
  /<aside_agent_message\b[^>]*>[\s\S]*?(?:<\/aside_agent_message>|$)/g,
  /<(system[_-]message|system-reminder)\b[^>]*>[\s\S]*?(?:<\/\1>|$)/g,
  /^[ \t]*Other agents working in this Project now\b[^\n]*\n?(?:- [^\n]*(?:\n|$))*/gm,
  /^[ \t]*No other Aside agents are working in this Project now\.?[^\n]*\n?/gm,
  /^[ \t]*Relevant skill docs are available\b[^\n]*\n?(?:- [^\n]*(?:\n|$))*/gm,
  /^\s*\[첨부 (?:이미지|파일)\]\n(?:- [^\n]*\n)+위 (?:이미지|파일)[^\n]*\n?/g,
];

/** The user's own words in a prompt: injected notices, agent reports and the attachment preamble removed. */
export function userWords(text: string | undefined): string {
  let out = text ?? '';
  for (const pattern of INJECTED_BLOCKS) out = out.replace(pattern, '');
  return out.replace(/\s+/g, ' ').trim();
}

function sessionText(session: Classifiable) {
  return `${session.title ?? ''} ${userWords(session.lastPrompt)}`;
}

/**
 * Family names always mean personal. Then colleagues' names, then work words, mean work,
 * unless private words are there too (a mixed chat stays personal). Nothing matched: neutral.
 */
export function classifySession(session: Classifiable): SessionKind {
  const text = sessionText(session);
  const re = regexes();
  if (re.personalPeople.test(text)) return 'personal';
  if (re.workPeople.test(text)) return 'work';
  const personal = re.personalTerms.test(text);
  if ((re.workTerms.test(text) || re.workTicket.test(text)) && !personal) return 'work';
  return personal ? 'personal' : 'neutral';
}

/** Home Today lists: strict allowlist (neutral chats and relay meta chats stay off both lists). */
export function sessionMatchesScope(session: Classifiable, scope: ScopeName): boolean {
  const kind = classifySession(session);
  if (scope === 'work') return kind === 'work';
  return kind === 'personal' && !regexes().meta.test(sessionText(session));
}

export type DrawerFilter = { scope?: ScopeName; workAway?: boolean };

/**
 * Chats drawer and its unread badge: hide the other scope's chats; neutral chats always stay.
 * Pinned chats ignore the scope. While Work is away, work chats are hidden everywhere (pinned too).
 * Search bypasses this filter, so every chat stays reachable.
 */
export function isVisibleInDrawer(session: Classifiable, { scope, workAway }: DrawerFilter): boolean {
  const kind = classifySession(session);
  if (workAway && kind === 'work') return false;
  if (session.isPinned) return true;
  if (scope === 'personal') return kind !== 'work';
  if (scope === 'work') return kind !== 'personal';
  return true;
}

/** Why the drawer hides a chat: the other scope's kind, or undefined when it shows. */
export function drawerHiddenKind(session: Classifiable, filter: DrawerFilter): SessionKind | undefined {
  return isVisibleInDrawer(session, filter) ? undefined : classifySession(session);
}

/** The drawer's notice for chats its scope filter hides, so a missing chat is never silent. */
export function hiddenChatsLabel(sessions: Classifiable[], filter: DrawerFilter): string | undefined {
  const kinds = sessions.flatMap(session => drawerHiddenKind(session, filter) ?? []);
  if (!kinds.length) return undefined;
  const kind = kinds.every(value => value === kinds[0]) ? `${kinds[0]} ` : '';
  return `${kinds.length} ${kind}${kinds.length === 1 ? 'chat' : 'chats'} hidden`;
}

/** The Chats tab badge: unread chats the drawer would show. */
export function drawerUnreadCount(sessions: (Classifiable & { unread?: boolean; archived?: boolean })[], filter: DrawerFilter): number {
  return sessions.filter(session => !session.archived && session.unread && isVisibleInDrawer(session, filter)).length;
}
