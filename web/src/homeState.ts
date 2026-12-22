import type { ChatSession } from './types';
import { parseCompass, type HomeCompass } from './compass.ts';
import { sessionMatchesScope } from './sessionScope.ts';
import { clientProfile, profileVersion } from './profile.ts';
import { isWorkAwayToday, parseWorkAway, parseWorkAwayWindow, type WorkAway, type WorkAwayWindow } from './workAway.ts';

export type PlaybookSet = 'Work' | 'Personal';
export type HomeScope = 'work' | 'personal';
export type HomeTodoKind =
  | 'reply'
  | 'due'
  | 'action'
  | 'decision'
  | 'delivery'
  | 'event'
  | 'project'
  | 'routine'
  | 'mail';
export type HomeTimelineKind = 'overdue' | 'today' | 'soon' | 'transcript' | 'timeline';

export type HomeTodoItem = {
  id: string;
  source: string;
  title: string;
  displayTitle?: string;
  displayMeta?: string;
  age: string;
  kind: HomeTodoKind;
  overdue?: boolean;
  allDay?: boolean;
  agentReady?: boolean;
  actionLabel?: string;
  vettedOpen?: boolean;
  promoted?: boolean;
  account?: string | null;
  prefill: string;
  url?: string | null;
  sessionId?: string | null;
  sourceKey?: string;
  ts?: number;
};

export type HomeActiveProject = {
  title: string;
  badge: string;
  openCount: number;
  path?: string | null;
};

export type HomeFollowupItem = {
  id: string;
  person: string;
  summary: string;
  displayTitle?: string;
  displayMeta?: string;
  source: string;
  timing: string;
  nudged?: boolean;
  nudgedLabel?: string | null;
  away?: string | null;
  urgency: 'high' | 'normal';
  prefill: string;
  sourceKey?: string;
  ts?: number;
};

export type HomeCommitmentItem = {
  id: string;
  title: string;
  displayTitle?: string;
  displayMeta?: string;
  source: string;
  timeline: string;
  timelineKind: HomeTimelineKind;
  quote?: string | null;
  prefill: string;
  sessionId?: string | null;
  sourceKey?: string;
  ts?: number;
};

export type HomeSlackActionItem = {
  id: string;
  source: string;
  title: string;
  displayTitle?: string;
  displayMeta?: string;
  age: string;
  kind: 'reply' | 'action';
  prefill: string;
  url?: string | null;
  sourceKey?: string;
  ts?: number;
};

export type HomeLaterItem = {
  id: string;
  kind: 'followup' | 'commitment' | HomeTodoKind;
  title: string;
  displayTitle: string;
  displayMeta: string;
  source: string;
  person?: string;
  prefill: string;
  sessionId?: string | null;
  sourceKey?: string;
  ts?: number;
};

export type WorkNeedsYouItem = {
  id: string;
  kind: 'slack' | 'followup' | 'commitment';
  title: string;
  displayTitle: string;
  displayMeta: string;
  source: string;
  overdue: boolean;
  dot: boolean;
  canDismiss: boolean;
  prefill: string;
  sessionId?: string | null;
  sourceKey?: string;
  ts?: number;
};

export type HomeDismissedSession = {
  sessionId: string;
  ts: number;
  scope?: HomeScope;
};

export type HomeSlackMeta = {
  lastSweep: string;
  openTodos: number;
  cached: boolean;
};

export type HomeOneOnOneItem = {
  id: string;
  person: string;
  role: 'Direct' | 'Manager';
  openItems: number;
  lastDate: string;
  nextTopic?: string | null;
  away?: string | null;
  prefill: string;
};

export type HomeScopeCounts = {
  followups: number;
  commitments: number;
  slack: number;
  oneOnOnes: number;
  overdue: number;
  needsMe: number;
  comingUp?: number;
  routines?: number;
  mailWatch?: number;
  later?: number;
  due: number;
  aside: number;
  open: number;
};

export type HomeScopeData = {
  followups: HomeFollowupItem[];
  commitments: HomeCommitmentItem[];
  slackActions: HomeSlackActionItem[];
  slackMeta?: HomeSlackMeta;
  oneOnOnes: HomeOneOnOneItem[];
  oneOnOneLastRun?: string | null;
  overdue: HomeTodoItem[];
  needsMe: HomeTodoItem[];
  comingUp?: HomeTodoItem[];
  routines?: HomeTodoItem[];
  mailWatch?: HomeTodoItem[];
  later?: HomeLaterItem[];
  briefingLine?: string;
  activeProject?: HomeActiveProject | null;
  compass?: HomeCompass | null;
  inspiration?: HomeInspiration | null;
  /** Titles of every card already started, on any device. Absent when the server could not read them. */
  usedInspirations?: string[];
  todayLine?: HomeTodayLine | null;
  todo: HomeTodoItem[];
  counts: HomeScopeCounts;
  oneOnOne?: string;
};

export type HomeInspirationModality = 'read' | 'watch' | 'do';

export type HomeInspiration = {
  id?: string;
  title: string;
  detail: string;
  modality: HomeInspirationModality;
  domain: string;
  duration?: string;
  fit: number;
  fitLabel: string;
  reason: string;
  prompt: string;
  generatedAt: string;
  nextModality?: HomeInspirationModality;
  nextDomain?: string;
};

export type HomeTodayLine = {
  text: string;
  author: string;
  source?: string;
  bridge: string;
  prompt: string;
};

export type HomeSnapshot = {
  version: number;
  generatedAt: string | null;
  generatedAtEpoch: number;
  date: string;
  dateLabel: string;
  stale: boolean;
  refreshing: boolean;
  dismissRevision?: number;
  dismissedIds?: string[];
  dismissedSessions?: HomeDismissedSession[];
  clearedLegIds?: string[];
  scope?: HomeScope;
  scopes: Partial<Record<HomeScope, HomeScopeData>>;
  /** Work away screen or welcome-back banner; null when Work is as usual. */
  workAway: WorkAway | null;
  /** Current or next away window (Berlin dates); lets the app choose Personal before first paint. */
  workAwayWindow: WorkAwayWindow | null;
};

export type V5WorkflowIcon =
  | 'inbox'
  | 'clock'
  | 'flag'
  | 'users'
  | 'notebook'
  | 'calendar'
  | 'list'
  | 'message';

export type V5WorkflowTile = {
  id: string;
  icon: V5WorkflowIcon;
  title: string;
  detail: string;
  text: string;
  skill?: string;
  wide?: boolean;
};

const SET_KEY = 'asideRelayPlaybookSet';

const PR_NOISE_GENERIC = String.raw`\b(?:REVIEW_REQUIRED|PR\s+open|PR\s+review|pr-review-sweep|re-?review)\b|\breview\s+of\s+\S+#\d+\b|\breview\s+(?:this|my|our)\s+pr\b|\bcode\s+owners?\s+review\b`;
let prNoise: { version: number; re: RegExp } | undefined;

function regexEscape(term: string) {
  return term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** Generic PR-review phrases plus "<repo> #123" for the profile's repositories and its PR-review channels. */
function prNoiseRe(): RegExp {
  const version = profileVersion();
  if (prNoise?.version === version) return prNoise.re;
  const profile = clientProfile();
  const parts: string[] = [];
  const repos = (profile.prNoiseRepos ?? []).map(regexEscape);
  if (repos.length) parts.push(String.raw`\b(?:${repos.join('|')})\s*#\d+\b`);
  parts.push(PR_NOISE_GENERIC);
  const channels = (profile.prReviewChannels ?? []).map(regexEscape);
  if (channels.length) parts.push(String.raw`#?(?:${channels.join('|')})\b`);
  prNoise = { version, re: new RegExp(parts.join('|'), 'i') };
  return prNoise.re;
}

const SLACK_SHORTCODE_RE = /(^|[^A-Za-z0-9]):(?:\+1|-1|[a-z][a-z0-9_+-]{1,31}):?(?![A-Za-z0-9])/gi;

export function cleanDisplayText(text: string, activeProjectTitle?: string | null): string {
  let out = (text || '').trim();
  if (!out) return '';
  if (/deine bestellung ist abholbereit/i.test(out)) return 'dm order ready for pickup';
  out = out.replace(/\[([^\[\]]{1,24})\]\s*/g, '$1 ');
  out = out.replace(/\s*\((?:see|in)\s+[\w.-]+\.md\)/gi, '');
  out = out.replace(/\b[\w.-]+\.md\b/gi, '');
  out = out.replace(SLACK_SHORTCODE_RE, '$1');
  if (activeProjectTitle) {
    const escaped = activeProjectTitle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    out = out.replace(new RegExp(`^${escaped}\\s*[:\\-]\\s*`, 'i'), '');
  }
  out = out.replace(/\s*[—–]\s*/g, ', ');
  out = out.replace(/\s*,\s*\d{1,2}:\d{2}\s*$/, '');
  out = out.replace(/\s+/g, ' ').replace(/^[,\s·-]+|[,\s·-]+$/g, '').trim();
  return out;
}

export function isPrReviewText(text: string): boolean {
  return prNoiseRe().test(text);
}

export function playbookSetToScope(set: PlaybookSet): HomeScope {
  return set === 'Work' ? 'work' : 'personal';
}

export function scopeToPlaybookSet(scope: HomeScope): PlaybookSet {
  return scope === 'work' ? 'Work' : 'Personal';
}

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
  // While Work is away, Home opens on Personal; Work stays one tap away.
  if (isWorkAwayToday(now)) return 'Personal';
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

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined;
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback;
}

function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback;
}

const VALID_TODO_KINDS = new Set<HomeTodoKind>([
  'reply',
  'due',
  'action',
  'decision',
  'delivery',
  'event',
  'project',
  'routine',
  'mail',
]);

/** Read the explicit backend promotion flags. */
export function isPromoted(item: object): boolean {
  return ('vettedOpen' in item && item.vettedOpen === true) || ('promoted' in item && item.promoted === true);
}

function parseTodoItem(raw: unknown, index: number): HomeTodoItem | undefined {
  const row = asRecord(raw);
  if (!row) return;
  const title = asString(row.title).trim();
  const source = asString(row.source) || 'Item';
  if (!title || source === 'PR' || isPrReviewText(title)) return;
  const rawKind = asString(row.kind) as HomeTodoKind;
  const kind: HomeTodoKind = VALID_TODO_KINDS.has(rawKind) ? rawKind : 'action';
  const displayTitle = asString(row.displayTitle).trim() || undefined;
  const displayMeta = asString(row.displayMeta).trim() || undefined;
  const sourceKey = asString(row.sourceKey).trim() || undefined;
  const actionLabel = asString(row.actionLabel).trim();
  const promoted = typeof row.promoted === 'boolean' ? row.promoted : row.needsAttention;
  return {
    id: asString(row.id) || `todo-${index}`,
    source,
    title,
    ...(displayTitle ? { displayTitle } : {}),
    ...(displayMeta ? { displayMeta } : {}),
    ...(sourceKey ? { sourceKey } : {}),
    age: asString(row.age) || 'now',
    kind,
    overdue: Boolean(row.overdue),
    allDay: Boolean(row.allDay),
    ...(row.agentReady !== undefined ? { agentReady: Boolean(row.agentReady) } : {}),
    ...(actionLabel && Array.from(actionLabel).length <= 12 ? { actionLabel } : {}),
    ...(typeof row.vettedOpen === 'boolean' ? { vettedOpen: row.vettedOpen } : {}),
    ...(typeof promoted === 'boolean' ? { promoted } : {}),
    ...(typeof row.account === 'string' && row.account.trim() ? { account: row.account.trim() } : {}),
    prefill: asString(row.prefill) || `Handle: ${title}`,
    url: typeof row.url === 'string' ? row.url : null,
    sessionId: typeof row.sessionId === 'string' && row.sessionId ? row.sessionId : null,
    ts: typeof row.ts === 'number' && Number.isFinite(row.ts) ? row.ts : undefined,
  };
}

function parseModality(raw: unknown): HomeInspirationModality | undefined {
  if (raw === 'read' || raw === 'watch' || raw === 'do') return raw;
}

export function parseInspiration(raw: unknown): HomeInspiration | null {
  const row = asRecord(raw);
  if (!row) return null;
  const title = asString(row.title).trim();
  const detail = asString(row.detail).trim();
  const modality = parseModality(row.modality);
  const domain = asString(row.domain).trim();
  const duration = asString(row.duration).trim();
  const { fit } = row;
  const fitLabel = asString(row.fitLabel).trim();
  const reason = asString(row.reason).trim();
  const prompt = asString(row.prompt).trim();
  const generatedAt = asString(row.generatedAt).trim();
  if (!title || !detail || !modality || !domain || !fitLabel || !reason || !prompt
    || typeof fit !== 'number' || !Number.isInteger(fit) || fit < 1 || fit > 4
    || !/^\d{4}-\d{2}-\d{2}T/.test(generatedAt) || !Number.isFinite(Date.parse(generatedAt))) return null;
  const nextModality = parseModality(row.nextModality);
  const nextDomain = asString(row.nextDomain).trim();
  return {
    ...(typeof row.id === 'string' && row.id.trim() ? { id: row.id.trim() } : {}),
    title, detail, modality, domain, fit, fitLabel, reason, prompt, generatedAt,
    ...(duration ? { duration } : {}),
    ...(nextModality ? { nextModality } : {}),
    ...(nextDomain ? { nextDomain } : {}),
  };
}

function parseTodayLine(raw: unknown): HomeTodayLine | null {
  const row = asRecord(raw);
  if (!row) return null;
  const text = asString(row.text).trim();
  const author = asString(row.author).trim();
  const source = asString(row.source).trim();
  const bridge = asString(row.bridge).trim();
  const prompt = asString(row.prompt).trim();
  if (!text || !author || !prompt) return null;
  return { text, author, bridge, prompt, ...(source ? { source } : {}) };
}

function parseFollowupItem(raw: unknown, index: number): HomeFollowupItem | undefined {
  const row = asRecord(raw);
  if (!row) return;
  const summary = asString(row.summary).trim();
  if (!summary || isPrReviewText(summary)) return;
  const person = asString(row.person).trim() || 'Team';
  const displayTitle = asString(row.displayTitle).trim() || undefined;
  const displayMeta = asString(row.displayMeta).trim() || undefined;
  const sourceKey = asString(row.sourceKey).trim() || undefined;
  return {
    id: asString(row.id) || `fu-${index}`,
    person,
    summary,
    ...(displayTitle ? { displayTitle } : {}),
    ...(displayMeta ? { displayMeta } : {}),
    ...(sourceKey ? { sourceKey } : {}),
    source: asString(row.source).trim() || 'Slack',
    timing: asString(row.timing).trim() || 'Waiting',
    nudged: Boolean(row.nudged),
    nudgedLabel: typeof row.nudgedLabel === 'string' && row.nudgedLabel.trim() ? row.nudgedLabel.trim() : null,
    away: typeof row.away === 'string' && row.away.trim() ? row.away.trim() : null,
    urgency: asString(row.urgency) === 'high' ? 'high' : 'normal',
    prefill: asString(row.prefill).trim() || `Check live status for ${person}: ${summary}`,
    ts: typeof row.ts === 'number' && Number.isFinite(row.ts) ? row.ts : undefined,
  };
}

function parseCommitmentItem(raw: unknown, index: number): HomeCommitmentItem | undefined {
  const row = asRecord(raw);
  if (!row) return;
  const title = asString(row.title).trim();
  if (!title || isPrReviewText(title)) return;
  const rawKind = asString(row.timelineKind);
  const timelineKind: HomeTimelineKind =
    rawKind === 'overdue' || rawKind === 'today' || rawKind === 'soon' || rawKind === 'transcript' || rawKind === 'timeline'
      ? rawKind
      : 'timeline';
  const displayTitle = asString(row.displayTitle).trim() || undefined;
  const displayMeta = asString(row.displayMeta).trim() || undefined;
  const sourceKey = asString(row.sourceKey).trim() || undefined;
  return {
    id: asString(row.id) || `com-${index}`,
    title,
    ...(displayTitle ? { displayTitle } : {}),
    ...(displayMeta ? { displayMeta } : {}),
    ...(sourceKey ? { sourceKey } : {}),
    source: asString(row.source).trim() || 'Meeting',
    timeline: asString(row.timeline).trim() || 'Timeline',
    timelineKind,
    quote: typeof row.quote === 'string' && row.quote.trim() ? row.quote.trim() : null,
    prefill: asString(row.prefill).trim() || `Check my commitment: ${title}`,
    sessionId: typeof row.sessionId === 'string' && row.sessionId ? row.sessionId : null,
    ts: typeof row.ts === 'number' && Number.isFinite(row.ts) ? row.ts : undefined,
  };
}

function parseSlackActionItem(raw: unknown, index: number): HomeSlackActionItem | undefined {
  const row = asRecord(raw);
  if (!row) return;
  const title = asString(row.title).trim();
  const channel = asString(row.channel).trim();
  if (!title || isPrReviewText(`${channel} ${title}`)) return;
  const rawKind = asString(row.kind);
  const displayTitle = asString(row.displayTitle).trim() || undefined;
  const displayMeta = asString(row.displayMeta).trim() || undefined;
  const sourceKey = asString(row.sourceKey).trim() || undefined;
  return {
    id: asString(row.id) || `slack-${index}`,
    source: 'Slack',
    title,
    ...(displayTitle ? { displayTitle } : {}),
    ...(displayMeta ? { displayMeta } : {}),
    ...(sourceKey ? { sourceKey } : {}),
    age: asString(row.age).trim() || 'now',
    kind: rawKind === 'reply' ? 'reply' : 'action',
    prefill: asString(row.prefill).trim() || `Handle Slack message: ${title}`,
    url: typeof row.url === 'string' ? row.url : null,
    ts: typeof row.ts === 'number' && Number.isFinite(row.ts) ? row.ts : undefined,
  };
}

function parseLaterItem(raw: unknown, index: number): HomeLaterItem | undefined {
  const row = asRecord(raw);
  if (!row) return;
  const summary = asString(row.summary).trim();
  const rawTitle = asString(row.title).trim() || summary;
  if (!rawTitle || isPrReviewText(rawTitle)) return;
  const person = asString(row.person).trim() || undefined;
  const fallbackTitle = person && summary ? `${person}: ${cleanDisplayText(summary)}` : cleanDisplayText(rawTitle);
  const displayTitle = cleanDisplayText(asString(row.displayTitle).trim() || fallbackTitle);
  const fallbackMeta = asString(row.displayMeta).trim()
    || asString(row.timeline).trim()
    || asString(row.timing).trim()
    || asString(row.age).trim();
  const displayMeta = fallbackMeta.replace(/\s*[—–]\s*/g, ', ');
  const sourceKey = asString(row.sourceKey).trim() || undefined;
  const rawKind = asString(row.kind);
  const kind: HomeLaterItem['kind'] = rawKind === 'followup' || rawKind === 'commitment'
    ? rawKind
    : VALID_TODO_KINDS.has(rawKind as HomeTodoKind)
      ? rawKind as HomeTodoKind
      : person && summary
        ? 'followup'
        : 'mail';
  return {
    id: asString(row.id) || `later-${index}`,
    kind,
    title: rawTitle,
    displayTitle,
    displayMeta,
    source: asString(row.source).trim() || 'Later',
    ...(person ? { person } : {}),
    ...(sourceKey ? { sourceKey } : {}),
    prefill: asString(row.prefill).trim() || `Handle: ${rawTitle}`,
    sessionId: typeof row.sessionId === 'string' && row.sessionId ? row.sessionId : null,
    ts: typeof row.ts === 'number' && Number.isFinite(row.ts) ? row.ts : undefined,
  };
}

function parseOneOnOneItem(raw: unknown, index: number): HomeOneOnOneItem | undefined {
  const row = asRecord(raw);
  if (!row) return;
  const person = asString(row.person).trim();
  if (!person) return;
  return {
    id: asString(row.id) || `1on1-${index}`,
    person,
    role: asString(row.role) === 'Manager' ? 'Manager' : 'Direct',
    openItems: Math.max(0, Math.floor(asNumber(row.openItems, 0))),
    lastDate: asString(row.lastDate).trim(),
    nextTopic: typeof row.nextTopic === 'string' && row.nextTopic.trim() ? row.nextTopic.trim() : null,
    away: typeof row.away === 'string' && row.away.trim() ? row.away.trim() : null,
    prefill: asString(row.prefill).trim() || `/one-on-one-prep ${person}`,
  };
}

function parseScopeData(raw: unknown): HomeScopeData | undefined {
  const data = asRecord(raw);
  if (!data) return;
  const followups = Array.isArray(data.followups)
    ? data.followups.flatMap((item, index) => { const parsed = parseFollowupItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const commitments = Array.isArray(data.commitments)
    ? data.commitments.flatMap((item, index) => { const parsed = parseCommitmentItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const slackActions = Array.isArray(data.slackActions)
    ? data.slackActions.flatMap((item, index) => { const parsed = parseSlackActionItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const rawSlackMeta = asRecord(data.slackMeta);
  const slackMeta: HomeSlackMeta | undefined = rawSlackMeta ? {
    lastSweep: asString(rawSlackMeta.lastSweep).trim(),
    openTodos: Math.max(0, Math.floor(asNumber(rawSlackMeta.openTodos, slackActions.length))),
    cached: Boolean(rawSlackMeta.cached),
  } : undefined;
  const oneOnOnes = Array.isArray(data.oneOnOnes)
    ? data.oneOnOnes.flatMap((item, index) => { const parsed = parseOneOnOneItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const overdue = Array.isArray(data.overdue)
    ? data.overdue.flatMap((item, index) => {
      const parsed = parseTodoItem(item, index);
      return parsed ? [{ ...parsed, overdue: true }] : [];
    })
    : [];
  const needsMe = Array.isArray(data.needsMe)
    ? data.needsMe.flatMap((item, index) => { const parsed = parseTodoItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const comingUp = Array.isArray(data.comingUp)
    ? data.comingUp.flatMap((item, index) => { const parsed = parseTodoItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const routines = Array.isArray(data.routines)
    ? data.routines.flatMap((item, index) => { const parsed = parseTodoItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const mailWatch = Array.isArray(data.mailWatch)
    ? data.mailWatch.flatMap((item, index) => { const parsed = parseTodoItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const later = Array.isArray(data.later)
    ? data.later.flatMap((item, index) => { const parsed = parseLaterItem(item, index); return parsed ? [parsed] : []; })
    : mailWatch.map((item, index) => ({
      id: item.id || `later-${index}`,
      kind: item.kind,
      title: item.title,
      displayTitle: cleanDisplayText(item.displayTitle || item.title),
      displayMeta: (item.displayMeta || item.age || '').replace(/\s*[—–]\s*/g, ', '),
      source: item.source,
      prefill: item.prefill,
      sessionId: item.sessionId ?? null,
      ts: item.ts,
    }));
  const briefingLine = asString(data.briefingLine).trim().replace(/\s*[—–]\s*/g, ', ') || undefined;
  const rawActiveProject = asRecord(data.activeProject);
  const activeProject: HomeActiveProject | null = rawActiveProject && asString(rawActiveProject.title).trim()
    ? {
      title: asString(rawActiveProject.title).trim(),
      badge: asString(rawActiveProject.badge).trim() || asString(rawActiveProject.title).trim(),
      openCount: Math.max(0, Math.floor(asNumber(rawActiveProject.openCount, 0))),
      path: typeof rawActiveProject.path === 'string' && rawActiveProject.path.trim() ? rawActiveProject.path.trim() : null,
    }
    : null;
  const todo = Array.isArray(data.todo)
    ? data.todo.flatMap((item, index) => { const parsed = parseTodoItem(item, index); return parsed ? [parsed] : []; })
    : [];
  const compass = parseCompass(data.compass);
  const usedInspirations = parseStringList(data.usedInspirations);

  const activeFollowups = followups.filter(item => !item.away).length;
  const activeOneOnOnes = oneOnOnes.filter(item => !item.away && (item.openItems > 0 || item.lastDate)).length;
  const derivedOverdue = overdue.length > 0 ? overdue : todo.filter(item => item.overdue);
  const derivedNeedsMe = needsMe.length > 0 ? needsMe : todo.filter(item => !item.overdue);
  const rawCounts = asRecord(data.counts);
  const counts: HomeScopeCounts = {
    followups: asNumber(rawCounts?.followups, activeFollowups),
    commitments: asNumber(rawCounts?.commitments, commitments.length),
    slack: asNumber(rawCounts?.slack, slackActions.length),
    oneOnOnes: asNumber(rawCounts?.oneOnOnes, activeOneOnOnes),
    overdue: asNumber(rawCounts?.overdue, derivedOverdue.length),
    needsMe: asNumber(rawCounts?.needsMe, derivedNeedsMe.length),
    comingUp: asNumber(rawCounts?.comingUp, comingUp.length),
    routines: asNumber(rawCounts?.routines, routines.length),
    mailWatch: asNumber(rawCounts?.mailWatch, mailWatch.length),
    later: asNumber(rawCounts?.later, later.length),
    due: asNumber(rawCounts?.due, todo.filter(item => item.source === 'Due').length),
    aside: asNumber(rawCounts?.aside, todo.filter(item => item.source === 'Aside' || item.source === 'Decision').length),
    open: asNumber(rawCounts?.open, activeFollowups + commitments.length + slackActions.length || todo.length),
  };
  const oneOnOne = asString(data.oneOnOne).trim() || undefined;
  const oneOnOneLastRun = typeof data.oneOnOneLastRun === 'string' ? data.oneOnOneLastRun : null;
  return {
    followups,
    commitments,
    slackActions,
    ...(slackMeta ? { slackMeta } : {}),
    oneOnOnes,
    oneOnOneLastRun,
    overdue,
    needsMe,
    comingUp,
    routines,
    mailWatch,
    later,
    ...(briefingLine ? { briefingLine } : {}),
    activeProject,
    ...(compass ? { compass } : {}),
    inspiration: parseInspiration(data.inspiration),
    ...(usedInspirations ? { usedInspirations } : {}),
    todayLine: parseTodayLine(data.todayLine),
    todo,
    counts,
    ...(oneOnOne ? { oneOnOne } : {}),
  };
}

function parseStringList(raw: unknown): string[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const out: string[] = [];
  for (const entry of raw) {
    if (typeof entry === 'string' && entry.trim()) out.push(entry.trim());
  }
  return out;
}

function parseDismissedSessions(raw: unknown): HomeDismissedSession[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const out: HomeDismissedSession[] = [];
  for (const entry of raw) {
    const rec = asRecord(entry);
    if (!rec) continue;
    const sessionId = asString(rec.sessionId).trim();
    if (!sessionId) continue;
    const ts = asNumber(rec.ts, 0);
    const rawScope = asString(rec.scope);
    const scope: HomeScope | undefined = rawScope === 'work' || rawScope === 'personal' ? rawScope : undefined;
    out.push({ sessionId, ts, ...(scope ? { scope } : {}) });
  }
  return out;
}

export function parseHomeSnapshot(raw: unknown): HomeSnapshot | undefined {
  const data = asRecord(raw);
  if (!data) return;
  const rawScopes = asRecord(data.scopes);
  const scopes: Partial<Record<HomeScope, HomeScopeData>> = {};
  if (rawScopes) {
    const work = parseScopeData(rawScopes.work);
    const personal = parseScopeData(rawScopes.personal);
    if (work) scopes.work = work;
    if (personal) scopes.personal = personal;
  }
  const rawScope = asString(data.scope);
  const scope: HomeScope | undefined = rawScope === 'work' || rawScope === 'personal' ? rawScope : undefined;
  if (scope && !scopes[scope]) {
    const direct = parseScopeData(data);
    if (direct) scopes[scope] = direct;
  }
  const dismissRevision = typeof data.dismissRevision === 'number' && Number.isFinite(data.dismissRevision)
    ? Math.max(0, Math.floor(data.dismissRevision))
    : undefined;
  const dismissedIds = parseStringList(data.dismissedIds);
  const dismissedSessions = parseDismissedSessions(data.dismissedSessions);
  const clearedLegIds = parseStringList(data.clearedLegIds);
  return {
    version: asNumber(data.version, 2),
    generatedAt: typeof data.generatedAt === 'string' ? data.generatedAt : null,
    generatedAtEpoch: asNumber(data.generatedAtEpoch, 0),
    date: asString(data.date),
    dateLabel: asString(data.dateLabel),
    stale: Boolean(data.stale),
    refreshing: Boolean(data.refreshing),
    ...(dismissRevision !== undefined ? { dismissRevision } : {}),
    ...(dismissedIds !== undefined ? { dismissedIds } : {}),
    ...(dismissedSessions !== undefined ? { dismissedSessions } : {}),
    ...(clearedLegIds !== undefined ? { clearedLegIds } : {}),
    ...(scope ? { scope } : {}),
    scopes,
    workAway: parseWorkAway(data.workAway),
    workAwayWindow: parseWorkAwayWindow(data.workAwayWindow),
  };
}

export function formatSweepAge(generatedAtEpoch: number | null | undefined, nowMs = Date.now()): string {
  if (!generatedAtEpoch || !Number.isFinite(generatedAtEpoch) || generatedAtEpoch <= 0) return '—';
  const deltaSec = Math.max(0, Math.floor(nowMs / 1000 - generatedAtEpoch));
  if (deltaSec < 60) return 'just now';
  if (deltaSec < 3600) return `${Math.floor(deltaSec / 60)}m ago`;
  if (deltaSec < 86400) return `${Math.floor(deltaSec / 3600)}h ago`;
  return `${Math.floor(deltaSec / 86400)}d ago`;
}

export function formatCompactSweepAge(generatedAtEpoch: number | null | undefined, nowMs = Date.now()): string {
  if (!generatedAtEpoch || !Number.isFinite(generatedAtEpoch) || generatedAtEpoch <= 0) return '';
  const deltaSec = Math.max(0, Math.floor(nowMs / 1000 - generatedAtEpoch));
  if (deltaSec < 60) return 'now';
  if (deltaSec < 3600) return `${Math.floor(deltaSec / 60)}m`;
  if (deltaSec < 86400) return `${Math.floor(deltaSec / 3600)}h`;
  return `${Math.floor(deltaSec / 86400)}d`;
}

export function formatTodayLabel(dateLabel?: string | null, now = new Date()): string {
  if (dateLabel && dateLabel.trim()) return dateLabel.trim();
  const weekday = now.toLocaleDateString('en-US', { weekday: 'long' });
  const month = now.toLocaleDateString('en-US', { month: 'short' });
  return `${weekday}, ${month} ${now.getDate()}`;
}

export function formatIsoDate(date?: string | null, now = new Date()): string {
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date)) return date;
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function compactAge(mtimeSeconds: number, nowMs: number): string {
  if (!Number.isFinite(mtimeSeconds) || mtimeSeconds <= 0) return 'now';
  const deltaSec = Math.max(0, Math.floor(nowMs / 1000 - mtimeSeconds));
  if (deltaSec < 60) return 'now';
  if (deltaSec < 3600) return `${Math.floor(deltaSec / 60)}m`;
  if (deltaSec < 86400) return `${Math.floor(deltaSec / 3600)}h`;
  return `${Math.floor(deltaSec / 86400)}d`;
}

function commitmentRank(item: HomeCommitmentItem, nowMs: number): [number, number] {
  const now = new Date(nowMs);
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;
  const recentOverdueFloor = todayStart - 3 * 86400;
  const soon48hCeil = todayStart + 3 * 86400 - 1;
  const ts = item.ts ?? 0;
  switch (item.timelineKind) {
    case 'today':
      return [0, ts];
    case 'overdue':
      return ts >= recentOverdueFloor ? [1, ts] : [4, -ts];
    case 'soon':
      return ts <= soon48hCeil ? [2, ts] : [3, ts];
    case 'transcript':
      return [5, -ts];
    default:
      return [6, -ts];
  }
}

function normalizeDedupTitle(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, '');
}

export function isSessionSuppressedByDismissed(
  session: ChatSession,
  scope: HomeScope,
  dismissedIds?: ReadonlySet<string>,
  dismissedSessions?: readonly HomeDismissedSession[],
): boolean {
  if (dismissedIds && (dismissedIds.has(`aside:${session.id}`) || dismissedIds.has(`followup:${session.id}`))) {
    return true;
  }
  if (!dismissedSessions || dismissedSessions.length === 0) return false;
  const sessionTs = Number.isFinite(session.mtime) ? session.mtime : 0;
  for (const entry of dismissedSessions) {
    if (entry.sessionId !== session.id) continue;
    if (entry.scope && entry.scope !== scope) continue;
    if (sessionTs <= 0 || entry.ts <= 0 || sessionTs <= entry.ts + 5) {
      return true;
    }
  }
  return false;
}

/** Merges backend Work commitments with live client non-coding Aside sessions (deduped by sessionId & normalized title). */
export function mergeWorkCommitments(
  snapshotCommitments: HomeCommitmentItem[],
  sessions: ChatSession[],
  nowMs = Date.now(),
  dismissedIds?: ReadonlySet<string>,
  dismissedSessions?: readonly HomeDismissedSession[],
): HomeCommitmentItem[] {
  const seenIds = new Set<string>();
  const seenSessions = new Set<string>();
  const seenTitles = new Set<string>();
  const dedupedSnapshot: HomeCommitmentItem[] = [];
  const liveById = new Map(sessions.map(session => [session.id, session]));
  for (const item of snapshotCommitments) {
    if (isPrReviewText(item.title)) continue;
    // A snapshot chat row is only as fresh as the snapshot: drop it once the live chat stopped waiting.
    const live = item.id.startsWith('aside:') && item.sessionId ? liveById.get(item.sessionId) : undefined;
    if (live && attentionBadge(live) !== 'ACT') continue;
    const normTitle = normalizeDedupTitle(item.title);
    if (seenIds.has(item.id) || (item.sessionId && seenSessions.has(item.sessionId)) || (normTitle && seenTitles.has(normTitle))) {
      continue;
    }
    seenIds.add(item.id);
    if (item.sessionId) seenSessions.add(item.sessionId);
    if (normTitle) seenTitles.add(normTitle);
    dedupedSnapshot.push(item);
  }
  const liveAdditions: HomeCommitmentItem[] = [];
  for (const { session, badge } of liveAndReady(sessions)) {
    // Work "Needs you" lists only chats waiting on the user's input or approval. A running chat or an
    // unread chat whose last turn finished needs nothing from him; the drawer still shows both.
    if (badge !== 'ACT') continue;
    if (seenSessions.has(session.id)) continue;
    if (isSessionSuppressedByDismissed(session, 'work', dismissedIds, dismissedSessions)) continue;
    if (!sessionMatchesScope(session, 'work')) continue;
    const title = session.title || session.lastPrompt || 'Untitled chat';
    if (isPrReviewText(title)) continue;
    const normTitle = normalizeDedupTitle(title);
    if (normTitle && seenTitles.has(normTitle)) continue;
    seenSessions.add(session.id);
    if (normTitle) seenTitles.add(normTitle);
    liveAdditions.push({
      id: `aside:${session.id}`,
      title,
      source: 'Chat',
      timeline: badge === 'ACT' ? 'Needs reply' : badge === 'LIVE' ? 'Live' : 'Open chat',
      timelineKind: badge === 'ACT' ? 'today' : 'timeline',
      prefill: '',
      sessionId: session.id,
      ts: session.mtime,
    });
  }
  return [...dedupedSnapshot, ...liveAdditions].sort((a, b) => {
    const [aTier, aVal] = commitmentRank(a, nowMs);
    const [bTier, bVal] = commitmentRank(b, nowMs);
    return aTier - bTier || aVal - bVal;
  });
}

function formatOverdueTiming(tsSeconds: number | undefined, nowMs: number, fallback: string): string {
  if (/^overdue\s*·/i.test(fallback)) return fallback;
  if (typeof tsSeconds !== 'number' || !Number.isFinite(tsSeconds) || tsSeconds <= 0) {
    return fallback && !/^overdue$/i.test(fallback) ? `Overdue · ${fallback}` : 'Overdue';
  }
  const due = new Date(tsSeconds * 1000);
  const now = new Date(nowMs);
  const sameDay = due.getFullYear() === now.getFullYear()
    && due.getMonth() === now.getMonth()
    && due.getDate() === now.getDate();
  if (sameDay) {
    const hh = String(due.getHours()).padStart(2, '0');
    const mm = String(due.getMinutes()).padStart(2, '0');
    return `Overdue · ${hh}:${mm}`;
  }
  const month = due.toLocaleDateString('en-US', { month: 'short' });
  return `Overdue · ${due.getDate()} ${month}`;
}

/** Splits Personal items into Overdue (past days + earlier today) and Needs me (upcoming today + undated + live chats). */
export function splitPersonalItems(
  scopeData: HomeScopeData | undefined,
  sessions: ChatSession[],
  nowMs = Date.now(),
  dismissedIds?: ReadonlySet<string>,
  dismissedSessions?: readonly HomeDismissedSession[],
): { overdue: HomeTodoItem[]; needsMe: HomeTodoItem[] } {
  const combined: HomeTodoItem[] = [];
  const seenIds = new Set<string>();
  const seenTitles = new Set<string>();
  const promotedMail = new Map((scopeData?.mailWatch ?? []).filter(isPromoted).map(item => [item.id, item]));
  const add = (item: HomeTodoItem) => {
    if (item.source === 'PR' || isPrReviewText(item.title)) return;
    const normTitle = normalizeDedupTitle(item.title);
    if (seenIds.has(item.id) || (normTitle && seenTitles.has(normTitle))) return;
    seenIds.add(item.id);
    if (normTitle) seenTitles.add(normTitle);
    const promotion = promotedMail.get(item.id);
    combined.push(promotion ? {
      ...item,
      ...(promotion.vettedOpen !== undefined ? { vettedOpen: promotion.vettedOpen } : {}),
      ...(promotion.promoted !== undefined ? { promoted: promotion.promoted } : {}),
      ...(promotion.actionLabel ? { actionLabel: promotion.actionLabel } : {}),
    } : item);
  };
  for (const item of scopeData?.overdue ?? []) add({ ...item, overdue: true });
  for (const item of scopeData?.needsMe ?? []) add(item);
  for (const item of scopeData?.todo ?? []) add(item);
  for (const item of promotedMail.values()) add(item);

  const merged = mergeNeedsYou(combined, sessions, 'personal', nowMs, dismissedIds, dismissedSessions);
  const overdue: HomeTodoItem[] = [];
  const needsMe: HomeTodoItem[] = [];

  for (const item of merged) {
    const timedPast = item.kind === 'due'
      && !item.allDay
      && typeof item.ts === 'number'
      && Number.isFinite(item.ts)
      && item.ts * 1000 < nowMs;
    const isOverdue = Boolean(item.overdue) || timedPast || /^overdue\b/i.test(item.age);
    if (isOverdue) {
      overdue.push({
        ...item,
        overdue: true,
        age: formatOverdueTiming(item.ts, nowMs, item.age),
      });
    } else {
      needsMe.push({ ...item, overdue: false });
    }
  }

  overdue.sort((a, b) => (a.ts ?? 0) - (b.ts ?? 0));
  return { overdue, needsMe };
}

/** Merges backend snapshot Needs-you items with live client Aside sessions (Personal scope, PR-free). */
export function mergeNeedsYou(
  snapshotTodo: HomeTodoItem[],
  sessions: ChatSession[],
  scope: HomeScope,
  nowMs = Date.now(),
  dismissedIds?: ReadonlySet<string>,
  dismissedSessions?: readonly HomeDismissedSession[],
): HomeTodoItem[] {
  const cleanSnapshot = snapshotTodo.filter(item => item.source !== 'PR' && !isPrReviewText(item.title));
  const seenSessions = new Set(cleanSnapshot.map(item => item.sessionId).filter((id): id is string => !!id));
  const liveAdditions: HomeTodoItem[] = [];
  for (const { session, badge } of liveAndReady(sessions)) {
    if (seenSessions.has(session.id)) continue;
    if (isSessionSuppressedByDismissed(session, scope, dismissedIds, dismissedSessions)) continue;
    if (!sessionMatchesScope(session, scope)) continue;
    const title = session.title || session.lastPrompt || 'Untitled chat';
    if (scope === 'work' && isPrReviewText(title)) continue;
    seenSessions.add(session.id);
    liveAdditions.push({
      id: `aside:${session.id}`,
      source: badge === 'LIVE' ? 'Live' : 'Aside',
      title,
      age: badge === 'LIVE' ? 'now' : compactAge(session.mtime, nowMs),
      kind: badge === 'ACT' ? 'reply' : 'action',
      prefill: '',
      sessionId: session.id,
      ts: session.mtime,
    });
  }
  const combined = [...cleanSnapshot, ...liveAdditions];
  const order: Record<HomeTodoKind, number> = {
    decision: 0,
    delivery: 1,
    reply: 2,
    due: 3,
    event: 4,
    project: 5,
    action: 6,
    mail: 7,
    routine: 8,
  };
  return combined.sort((a, b) => {
    const kindDiff = (order[a.kind] ?? 9) - (order[b.kind] ?? 9);
    if (kindDiff !== 0) return kindDiff;
    const ats = a.ts ?? 0;
    const bts = b.ts ?? 0;
    return a.kind === 'due' || a.kind === 'event' || a.kind === 'project' ? ats - bts : bts - ats;
  });
}

function formatSlackSkillDetail(slackCount: number, cached?: boolean, lastSweep?: string): string {
  if (slackCount > 0) {
    return `${slackCount} ${slackCount === 1 ? 'open' : 'open'}`;
  }
  if (cached) {
    return 'All clear';
  }
  const trimmed = (lastSweep ?? '').trim();
  if (trimmed) {
    const shortDate = trimmed.match(/^(\d{1,2}\s+[A-Za-z]{3})/)?.[1] || trimmed;
    return `Last ${shortDate}`;
  }
  return 'All clear';
}

export function personalTiming(text: string): string {
  // Date spans are a single occurrence, not two unrelated labels.
  if (/^\d{1,2}(?: [A-Za-z]{3})?–\d{1,2} [A-Za-z]{3}$/.test(text)) return text;
  return text.replace(/\s*·\s*/g, ' ').replace(/\s*[—–]\s*/g, ', ');
}

function personalRowMeta(item: HomeTodoItem): string {
  if (item.overdue) {
    return (item.displayMeta && /^overdue\b/i.test(item.displayMeta) ? item.displayMeta : item.age)
      .replace(/\s*[—–]\s*/g, ', ');
  }
  if (item.displayMeta) return personalTiming(item.displayMeta);
  if (item.kind === 'decision' || item.sessionId) return 'Open chat';
  if (item.kind === 'delivery') {
    if (/abholbereit|pickup|ready/i.test(item.title)) return 'Ready';
    if (/amazon/i.test(item.title)) return 'Amazon';
    if (/dhl/i.test(item.title)) return 'DHL';
    return 'Today';
  }
  const age = (item.age || '').trim();
  if (!age || /^today$/i.test(age) || /^now$/i.test(age)) return '';
  return personalTiming(age);
}

/** Unified Work "Needs you" list combining Slack actions, open chats, waiting team follow-ups, and commitments within 7 days. */
export function buildWorkNeedsYou(
  scopeData: HomeScopeData | undefined,
  sessions: ChatSession[],
  dismissedIds: ReadonlySet<string>,
  nowMs = Date.now(),
  dismissedSessions?: readonly HomeDismissedSession[],
): WorkNeedsYouItem[] {
  const result: WorkNeedsYouItem[] = [];
  const seenIds = new Set<string>();

  // 1. Actionable Slack mentions / DMs
  for (const item of scopeData?.slackActions ?? []) {
    if (dismissedIds.has(item.id) || seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    const displayTitle = cleanDisplayText(item.displayTitle || item.title);
    const displayMeta = (item.displayMeta || item.age || 'Slack').replace(/\s*[—–]\s*/g, ', ');
    result.push({
      id: item.id,
      kind: 'slack',
      title: item.title,
      displayTitle,
      displayMeta,
      source: item.source,
      overdue: false,
      dot: true,
      canDismiss: true,
      prefill: item.prefill,
      sessionId: null,
      sourceKey: item.sourceKey,
      ts: item.ts,
    });
  }

  // Merge commitments with live non-coding Aside sessions
  const commitments = mergeWorkCommitments(
    scopeData?.commitments ?? [],
    sessions,
    nowMs,
    dismissedIds,
    dismissedSessions,
  ).filter(item => !dismissedIds.has(item.id));

  // 2. Open/waiting live Aside chats first so they're immediately reachable
  for (const item of commitments) {
    if (!item.sessionId || seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    result.push({
      id: item.id,
      kind: 'commitment',
      title: item.title,
      displayTitle: cleanDisplayText(item.displayTitle || item.title),
      displayMeta: (item.displayMeta || item.timeline || 'Open chat').replace(/\s*[—–]\s*/g, ', '),
      source: item.source,
      overdue: item.timelineKind === 'overdue',
      dot: true,
      canDismiss: false,
      prefill: item.prefill,
      sessionId: item.sessionId,
      sourceKey: item.sourceKey,
      ts: item.ts,
    });
  }

  // 3. Waiting team follow-ups within 7 days
  for (const item of scopeData?.followups ?? []) {
    if (dismissedIds.has(item.id) || seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    const fallbackTitle = cleanDisplayText(`${item.person}: ${item.summary}`);
    const displayTitle = cleanDisplayText(item.displayTitle || fallbackTitle);
    const rawMeta = item.displayMeta
      || [item.person, item.timing].filter(Boolean).join(' · ')
      || item.source;
    const isOverdue = /^overdue\b/i.test(item.timing);
    result.push({
      id: item.id,
      kind: 'followup',
      title: `${item.person} · ${item.summary}`,
      displayTitle,
      displayMeta: rawMeta.replace(/\s*[—–]\s*/g, ', '),
      source: item.source,
      overdue: isOverdue,
      dot: isOverdue || item.urgency === 'high',
      canDismiss: true,
      prefill: item.prefill,
      sessionId: null,
      sourceKey: item.sourceKey,
      ts: item.ts,
    });
  }

  // 4. Upcoming work commitments within 7 days
  for (const item of commitments) {
    if (item.sessionId || seenIds.has(item.id)) continue;
    seenIds.add(item.id);
    const isOverdue = item.timelineKind === 'overdue';
    result.push({
      id: item.id,
      kind: 'commitment',
      title: item.title,
      displayTitle: cleanDisplayText(item.displayTitle || item.title),
      displayMeta: (item.displayMeta || item.timeline || item.source).replace(/\s*[—–]\s*/g, ', '),
      source: item.source,
      overdue: isOverdue,
      dot: isOverdue || item.timelineKind === 'today',
      canDismiss: true,
      prefill: item.prefill,
      sessionId: null,
      sourceKey: item.sourceKey,
      ts: item.ts,
    });
  }

  return result;
}

/** Unified Personal "Today" list combining overdue, needsMe, deliveries, and open decisions. */
export function buildPersonalToday(
  scopeData: HomeScopeData | undefined,
  sessions: ChatSession[],
  dismissedIds: ReadonlySet<string>,
  nowMs = Date.now(),
  dismissedSessions?: readonly HomeDismissedSession[],
): Array<HomeTodoItem & { displayTitle: string; displayMeta: string }> {
  const split = splitPersonalItems(scopeData, sessions, nowMs, dismissedIds, dismissedSessions);
  const projectTitle = scopeData?.activeProject?.title ?? null;
  const combined = [
    ...split.overdue.filter(item => !dismissedIds.has(item.id)),
    ...split.needsMe.filter(item => !dismissedIds.has(item.id)),
  ];
  return combined.map(item => ({
    ...item,
    displayTitle: cleanDisplayText(item.displayTitle || item.title, projectTitle),
    displayMeta: personalRowMeta(item),
  }));
}

export function fallbackBriefingLine(
  scope: HomeScope,
  options: {
    openCount: number;
    comingUpCount?: number;
    activeProjectBadge?: string | null;
  },
): string {
  if (scope === 'work') {
    if (options.openCount <= 0) return 'Your work queue is clear for today.';
    return options.openCount === 1
      ? 'One work item needs your attention today.'
      : `${options.openCount} work items need your attention today.`;
  }
  const parts: string[] = [];
  const badge = (options.activeProjectBadge || '').trim();
  const daysMatch = badge.match(/(.+?)\s*·\s*(\d+)d$/i);
  if (daysMatch) {
    const days = Number(daysMatch[2]);
    const label = daysMatch[1].replace(/\s+trip$/i, '').trim();
    parts.push(`${days} ${days === 1 ? 'day' : 'days'} to ${label}.`);
  }
  if (options.openCount <= 0 && (options.comingUpCount ?? 0) <= 0) {
    parts.push('Everything is clear for today.');
  } else if (options.openCount <= 0) {
    parts.push('Today is clear, with prep coming up over the next 48 hours.');
  } else if (options.openCount === 1) {
    parts.push('One thing to handle today.');
  } else {
    parts.push(`${options.openCount} things to handle today.`);
  }
  return parts.join(' ');
}

const SCHOOL_WORDS = String.raw`\bdeutsch\b|\bmathematik\b|\benglisch\b|\bethik\b|\belternabend\b|\bklassenarbeit\b|\bklassenfahrt\b|\bmedienprävention\b`;
const DEFAULT_CHILD_DETAIL = 'School';

/** The child's school tile detail when nothing on the rail is about school. */
export function childWeekDefaultDetail(): string {
  return clientProfile().prompts?.childWeek?.detail || DEFAULT_CHILD_DETAIL;
}

/** The next school item for the child named in the profile (tag "[Name]", the name, or a school word). */
export function nextChildDetail(items: HomeTodoItem[]): string {
  const name = clientProfile().childName;
  const escaped = name ? regexEscape(name.toLowerCase()) : '';
  const itemRe = new RegExp(escaped ? String.raw`\[${escaped}\]|\b${escaped}\b|${SCHOOL_WORDS}` : SCHOOL_WORDS, 'i');
  const tagRe = escaped ? new RegExp(String.raw`^\[?${escaped}\]?\s*[:·-]?\s*`, 'i') : /^$/;
  for (const item of items) {
    const raw = item.displayTitle || item.title;
    if (!itemRe.test(item.title) && !itemRe.test(raw)) continue;
    const clean = raw
      .replace(tagRe, '')
      .replace(/\s*\([^)]*\)/g, '')
      .replace(/,\s*\d{1,2}[.:]\d{2}(?:\.\d{2,4})?\s*$/, '')
      .split(/[:—–-]/)[0]
      .trim();
    if (clean) {
      return clean.length > 20 ? `${clean.slice(0, 19).trimEnd()}…` : clean;
    }
  }
  return childWeekDefaultDetail();
}

export function v5Workflows(
  scope: HomeScope,
  options: {
    followupsCount?: number;
    commitmentsCount?: number;
    slackCount?: number;
    slackCached?: boolean;
    slackLastSweep?: string;
    oneOnOnesCount?: number;
    overdueCount?: number;
    dueCount?: number;
    todayCount?: number;
    mailActiveCount?: number;
    childDetail?: string;
    looseEndsCount?: number;
  },
): V5WorkflowTile[] {
  if (scope === 'work') {
    const followupsCount = options.followupsCount ?? 0;
    const slackCount = options.slackCount ?? 0;
    return [
      {
        id: 'slack-sweep',
        icon: 'inbox',
        title: 'Check Slack',
        detail: formatSlackSkillDetail(slackCount, options.slackCached, options.slackLastSweep),
        text: '/slack-sweep',
      },
      {
        id: 'follow-ups',
        icon: 'clock',
        title: 'Team follow-ups',
        detail: `${followupsCount} waiting`,
        text: clientProfile().prompts?.teamFollowups || 'Check direct report follow-ups and unanswered asks in the team channel',
      },
      {
        id: 'one-on-one-prep',
        icon: 'users',
        title: '1:1 prep',
        detail: 'Directs & Mgr',
        text: '/one-on-one-prep',
      },
      {
        id: 'daily-brief-work',
        icon: 'notebook',
        title: 'Daily brief',
        detail: 'Summarize day',
        text: 'brief me',
      },
    ];
  }
  const overdueCount = options.overdueCount ?? 0;
  const todayCount = options.todayCount ?? options.dueCount ?? 0;
  const mailActiveCount = options.mailActiveCount ?? 0;
  const profile = clientProfile();
  const childDetail = (options.childDetail ?? '').trim() || childWeekDefaultDetail();
  const childWeek = profile.prompts?.childWeek;
  const childName = profile.childName;
  const tiles: V5WorkflowTile[] = [
    {
      id: 'due-handoff',
      icon: 'calendar',
      title: 'Run due items',
      detail: overdueCount > 0 ? `${overdueCount} overdue` : `${todayCount} today`,
      text: 'Run due-handoff',
    },
    {
      id: 'mail-orders',
      icon: 'inbox',
      title: 'Check mail',
      detail: `${mailActiveCount} active`,
      text: profile.prompts?.checkMail || 'Check my personal email for deliveries, returns, refunds, and urgent personal admin',
    },
    {
      id: 'discord-sweep',
      icon: 'message',
      title: 'Discord news',
      detail: 'Catch up',
      text: 'Discord sweep',
    },
  ];
  if (childName || childWeek?.text) {
    tiles.splice(2, 0, {
      id: 'child-prep',
      icon: 'notebook',
      title: childWeek?.title || (childName ? `${childName}'s week` : 'School week'),
      detail: childDetail,
      text: childWeek?.text || `Check ${childName}'s school updates and upcoming tests`,
    });
  }
  return tiles;
}
