import type { PresentQuote } from './dailyQuotes.ts';
import type {
  HomeActiveProject,
  HomeLaterItem,
  HomeScopeData,
  HomeTodoItem,
  WorkNeedsYouItem,
} from './homeState.ts';
import { cleanDisplayText, isPromoted } from './homeState.ts';
import { clientProfile } from './profile.ts';

export type TravelLeg = {
  id: string;
  time: string;
  label: string;
  title: string;
  sourceKey?: string;
  ts?: number;
  item: HomeTodoItem;
};

export type PersonalHeroModel =
  | {
      mode: 'travel';
      dayPrefix: string;
      tripTitle: string;
      countdown: string;
      legs: TravelLeg[];
      actions: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
      nonTripComingUp: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
      later: HomeLaterItem[];
    }
  | {
      mode: 'ordinary';
      todayItems: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
      comingUp: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
      later: HomeLaterItem[];
    }
  | {
      mode: 'quiet';
      quote: PresentQuote;
      comingUp: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
      later: HomeLaterItem[];
    };

export type WorkMeetingSpotlight = {
  id: string;
  title: string;
  timeLabel: string;
  countdown: string;
  prefill: string;
  sessionId?: string | null;
  source: string;
  ts?: number;
};

export type WorkHeroModel = {
  nextMeeting: WorkMeetingSpotlight | null;
  meetingCount: number;
  heroActions: WorkNeedsYouItem[];
  waitingOnTeam: WorkNeedsYouItem[];
  later: HomeLaterItem[];
  slackTodoCount: number;
};

export type HeroActionRow = {
  id: string;
  title: string;
  meta: string;
  text: string;
  skill?: string;
};

const WEEKDAY_ABBREV: Record<string, string> = {
  monday: 'Mon',
  tuesday: 'Tue',
  wednesday: 'Wed',
  thursday: 'Thu',
  friday: 'Fri',
  saturday: 'Sat',
  sunday: 'Sun',
};

const AIRPORT_CODES: ReadonlyArray<readonly [RegExp, string]> = [
  [/\bfrankfurt\b|\bflughafen\s+fernbf\b|\bfra\b/i, 'FRA'],
  [/\bbahrain\b|\bbah\b/i, 'BAH'],
  [/\bkochi\b|\bcochin\b|\bcok\b/i, 'COK'],
  [/\bmumbai\b|\bbombay\b|\bbom\b/i, 'BOM'],
  [/\bdelhi\b|\bnew\s+delhi\b|\bdel\b/i, 'DEL'],
  [/\bbengaluru\b|\bbangalore\b|\bblr\b/i, 'BLR'],
  [/\bchennai\b|\bmadras\b|\bmaa\b/i, 'MAA'],
  [/\bhyderabad\b|\bhyd\b/i, 'HYD'],
  [/\bthiruvananthapuram\b|\btrivandrum\b|\btrv\b/i, 'TRV'],
  [/\bkozhikode\b|\bcalicut\b|\bccj\b/i, 'CCJ'],
  [/\bdubai\b|\bdxb\b/i, 'DXB'],
  [/\bdoha\b|\bdoh\b/i, 'DOH'],
  [/\babu\s+dhabi\b|\bauh\b/i, 'AUH'],
  [/\bmunich\b|\bmünchen\b|\bmuc\b/i, 'MUC'],
  [/\bzurich\b|\bzürich\b|\bzrh\b/i, 'ZRH'],
  [/\blondon\b|\bheathrow\b|\blhr\b/i, 'LHR'],
  [/\bparis\b|\bcdg\b/i, 'CDG'],
  [/\bamsterdam\b|\bschiph?ol\b|\bams\b/i, 'AMS'],
  [/\bstuttgart\b|\bstr\b/i, 'STR'],
  [/\bberlin\b|\bber\b/i, 'BER'],
  [/\bsingapore\b|\bsin\b/i, 'SIN'],
  [/\bistanbul\b|\bist\b/i, 'IST'],
  [/\bvienna\b|\bwien\b|\bvie\b/i, 'VIE'],
];

const GENERIC_TRAVEL_PREP_TERMS = ['sim', 'portal', 'shutdown', 'pack', 'weigh', 'boarding', 'passport', 'visa', 'taxi', 'bahnhof', 'check-?in'];

function escapeTerm(term: string): string {
  return term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+');
}

/** Whole-word, case-insensitive regex for literal profile terms, or null when there are none. */
function termRegex(terms: readonly string[] | undefined): RegExp | null {
  const parts = (terms ?? []).map(term => term.trim()).filter(Boolean).map(escapeTerm);
  return parts.length ? new RegExp(`\\b(?:${parts.join('|')})\\b`, 'i') : null;
}

/** Profile place codes (`travel.placeCodes`) as matchers, checked after the built-in airports. */
function profilePlaceCodes(): Array<readonly [RegExp, string]> {
  const codes = clientProfile().travel?.placeCodes ?? {};
  return Object.entries(codes).flatMap(([place, code]) => {
    const pattern = termRegex([place]);
    return pattern ? [[pattern, code] as const] : [];
  });
}

const PREP_EXCLUDE_RE = /\b(?:shutdown|pack|check-?in|confirm|book(?:ing)?|buy|remind|prepare|weigh|cancel|refund|boarding\s+pass|taxi|recharge|sim\b|bills?|tan\/2fa|teacher|homework|hofdienst|elternabend)\b/i;
const FLIGHT_LEG_RE = /\b(?:flight|flug)\b|\b(?:GF|LH|EK|QR|BA|KL|AF|LX|OS|TK|SQ|AI|EY|WY)\s*\d{1,4}\b/i;
const TRAIN_LEG_RE = /\b(?:train|ice(?:\s*\d+)?|ic\s*\d+|ec\s*\d+|s-bahn|rail|eurostar|tgv|shuttle|ferry)\b.*\b(?:to|airport|flughafen|bahnhof|fernbf|hbf)\b|^(?:take\s+)?train\s+to\b/i;
const FLIGHT_CODE_RE = /\b([A-Z]{2})\s*(\d{1,4})\b/;
const PAREN_IATA_RE = /\(([A-Z]{3})\)/;
const TIME_HM_RE = /\b([01]?\d|2[0-3]):([0-5]\d)\b/;

const WORK_ACTION_VERB_RE = /^(?:review|message|dm|send|check|follow\s+up|present|set|draft|plan|extract|reply|ask|update|fix|prepare|write|share|confirm|ping|nudge)\b/i;
const WORK_MEETING_HINT_RE = /\b(?:1:1|1on1|one-on-one|meeting|huddle|daily|standup|sync|sprint\s+(?:planning|review|retro)|all-?hands|town\s+hall|coffee\s+call|weekly|interview|demo|3\s+amigos)\b/i;

const CLEARED_LEGS_KEY = 'asideRelayClearedTravelLegs';

/** Formats "Thursday, Dec 17" -> "Thu, Dec 17" for compact Hero Rail header. */
export function formatCompactDateLabel(
  dateLabel?: string | null,
  isoDate?: string | null,
  now = new Date(),
): string {
  const raw = (dateLabel ?? '').trim();
  if (raw) {
    const match = raw.match(/^([A-Za-z]+),\s*(.+)$/);
    if (match) {
      const shortDay = WEEKDAY_ABBREV[match[1].toLowerCase()] ?? match[1].slice(0, 3);
      return `${shortDay}, ${match[2].trim()}`;
    }
    return raw;
  }
  const iso = (isoDate ?? '').trim();
  const isoMatch = iso.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  const date = isoMatch
    ? new Date(Number(isoMatch[1]), Number(isoMatch[2]) - 1, Number(isoMatch[3]))
    : now;
  const weekday = date.toLocaleDateString('en-US', { weekday: 'short' });
  const month = date.toLocaleDateString('en-US', { month: 'short' });
  return `${weekday}, ${month} ${date.getDate()}`;
}

/** Local calendar day difference (targetDate - nowDate) in days, DST-safe. */
export function localDayDiff(targetTsSec: number, nowMs: number): number {
  const target = new Date(targetTsSec * 1000);
  const now = new Date(nowMs);
  const targetUtc = Date.UTC(target.getFullYear(), target.getMonth(), target.getDate());
  const nowUtc = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((targetUtc - nowUtc) / 86_400_000);
}

/** Tabular countdown for Hero Rail accents (#38bdf8): "In 40m", "In 19h", "Now". */
export function formatCountdown(targetTsSec: number | undefined, nowMs: number): string {
  if (typeof targetTsSec !== 'number' || !Number.isFinite(targetTsSec) || targetTsSec <= 0) return '';
  const diffMin = Math.round((targetTsSec * 1000 - nowMs) / 60_000);
  if (diffMin <= 1 && diffMin >= -30) return 'Now';
  if (diffMin < -30) return '';
  if (diffMin < 60) return `In ${diffMin}m`;
  if (diffMin < 120) {
    const rem = diffMin % 60;
    return rem >= 5 ? `In 1h ${rem}m` : 'In 1h';
  }
  const hours = Math.round(diffMin / 60);
  if (hours < 48) return `In ${hours}h`;
  return `In ${Math.round(hours / 24)}d`;
}

function formatLocalHM(tsSec: number): string {
  const date = new Date(tsSec * 1000);
  return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`;
}

function extractTimeHM(item: HomeTodoItem): string {
  for (const field of [item.displayMeta, item.age, item.title, item.displayTitle]) {
    if (!field) continue;
    const match = TIME_HM_RE.exec(field);
    if (match) return `${match[1].padStart(2, '0')}:${match[2]}`;
  }
  if (typeof item.ts === 'number' && Number.isFinite(item.ts) && item.ts > 0 && !item.allDay) {
    return formatLocalHM(item.ts);
  }
  return '';
}

function extractDestinationCode(text: string): string {
  const paren = PAREN_IATA_RE.exec(text);
  if (paren) return paren[1];
  for (const [pattern, code] of [...AIRPORT_CODES, ...profilePlaceCodes()]) {
    if (pattern.test(text)) return code;
  }
  const toMatch = text.match(/\bto\s+([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+)?)/);
  if (toMatch) {
    const dest = toMatch[1].replace(/\s+(?:Airport|Flughafen|Fernbf|Hbf|Station|on|via)\b.*$/i, '').trim();
    if (dest) return dest.length > 10 ? dest.slice(0, 10).trimEnd() : dest;
  }
  return '';
}

export function isTravelLegItem(item: HomeTodoItem, nowMs: number): boolean {
  const combined = `${item.title || ''} ${item.displayTitle || ''}`.trim();
  if (!combined) return false;
  if (PREP_EXCLUDE_RE.test(combined)) return false;
  const isFlight = FLIGHT_LEG_RE.test(combined);
  const isTrain = TRAIN_LEG_RE.test(combined);
  if (!isFlight && !isTrain) return false;

  if (typeof item.ts === 'number' && Number.isFinite(item.ts) && item.ts > 0) {
    const nowSec = nowMs / 1000;
    // Within the last 3h (currently in transit) through next 48h (slight buffer for late evening arrivals).
    if (item.ts < nowSec - 3 * 3600 || item.ts > nowSec + 52 * 3600) return false;
    return true;
  }
  const meta = `${item.displayMeta || ''} ${item.age || ''}`;
  return /\b(?:today|tomorrow)\b/i.test(meta) || TIME_HM_RE.test(meta);
}

export function formatTravelLeg(item: HomeTodoItem): TravelLeg {
  const raw = `${item.title || ''} ${item.displayTitle || ''}`.trim();
  const time = extractTimeHM(item) || '—';
  const code = extractDestinationCode(raw);
  const isTrain = TRAIN_LEG_RE.test(raw) && !FLIGHT_LEG_RE.test(raw);
  const flightMatch = FLIGHT_CODE_RE.exec(item.title || '') || FLIGHT_CODE_RE.exec(item.displayTitle || '');
  const flightCode = flightMatch ? `${flightMatch[1]} ${flightMatch[2]}` : '';

  let label: string;
  if (isTrain) {
    label = code ? `${code} Train` : 'Train';
  } else if (flightCode) {
    label = code ? `${code} · ${flightCode}` : flightCode;
  } else {
    label = code ? `${code} Flight` : 'Flight';
  }

  return {
    id: item.id,
    time,
    label,
    title: item.displayTitle || item.title,
    ...(item.sourceKey ? { sourceKey: item.sourceKey } : {}),
    ts: item.ts,
    item,
  };
}

function compactUpcomingMeta(meta: string): string {
  // "Sun 20 Dec" -> "Sun 20" when clearly a day+date label, keep times intact.
  const cleaned = (meta || '').trim();
  const dayDate = cleaned.match(/^((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+\d{1,2})\s+[A-Z][a-z]{2}$/);
  if (dayDate) return dayDate[1];
  return cleaned;
}

function extractBriefingKeywords(briefingLine: string): string[] {
  const text = (briefingLine || '').toLowerCase();
  if (!text) return [];
  const stop = new Set([
    'today', 'tomorrow', 'starts', 'with', 'before', 'leaving', 'check', 'your',
    'and', 'the', 'for', 'from', 'into', 'this', 'that', 'have', 'clear', 'trip',
    'train', 'flights', 'flight', 'days', 'day', 'messages', 'message',
    'things', 'handle', 'everything', 'coming', 'over', 'next', 'hours',
    ...(clientProfile().travel?.briefingStopwords ?? []).map(word => word.toLowerCase()),
  ]);
  const words = text.match(/[a-z0-9]{3,}/g) ?? [];
  return [...new Set(words.filter(w => !stop.has(w)))];
}

function travelActionScore(
  item: HomeTodoItem & { displayTitle: string; displayMeta: string },
  briefingKeywords: string[],
): number {
  const hay = `${item.displayTitle} ${item.title} ${item.displayMeta}`.toLowerCase();
  let score = 0;
  for (const kw of briefingKeywords) {
    if (hay.includes(kw)) score += 30;
  }
  const prepTerms = (clientProfile().travel?.prepTerms ?? []).map(escapeTerm);
  if (new RegExp(`\\b(?:${[...GENERIC_TRAVEL_PREP_TERMS, ...prepTerms].join('|')})\\b`, 'i').test(hay)) {
    score += 20;
  }
  if (item.overdue) score += 15;
  if (item.kind === 'due' || item.kind === 'delivery') score += 10;
  if (item.kind === 'project') score += 8;
  if (item.kind === 'mail') score += 6;
  if (item.kind === 'decision' && /open chat/i.test(item.displayMeta) && score === 0) {
    score -= 5;
  }
  return score;
}

export function buildPersonalHeroModel(options: {
  todayItems: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
  comingUp: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }>;
  later: HomeLaterItem[];
  mailWatch?: HomeTodoItem[];
  activeProject?: HomeActiveProject | null;
  briefingLine?: string;
  quote: PresentQuote;
  nowMs?: number;
}): PersonalHeroModel {
  const nowMs = options.nowMs ?? Date.now();
  const promotedIds = new Set(options.todayItems.filter(isPromoted).map(item => item.id));
  const later = options.later.filter(item => !promotedIds.has(item.id));
  const seenLegIds = new Set<string>();
  const rawLegs: HomeTodoItem[] = [];

  for (const item of [...options.todayItems, ...options.comingUp]) {
    if (seenLegIds.has(item.id)) continue;
    if (isTravelLegItem(item, nowMs)) {
      seenLegIds.add(item.id);
      rawLegs.push(item);
    }
  }

  rawLegs.sort((a, b) => {
    const ats = a.ts ?? Number.MAX_SAFE_INTEGER;
    const bts = b.ts ?? Number.MAX_SAFE_INTEGER;
    if (ats !== bts) return ats - bts;
    return extractTimeHM(a).localeCompare(extractTimeHM(b));
  });

  const projectBadge = options.activeProject?.badge ?? '';
  const projectImminent = /\b(?:0|1)d\b/i.test(projectBadge);
  const hasFlight = rawLegs.some(item => FLIGHT_LEG_RE.test(`${item.title} ${item.displayTitle || ''}`));
  const isTravelDay = rawLegs.length >= 2 || (rawLegs.length === 1 && hasFlight && projectImminent);

  const normalizedComingUp = options.comingUp.map(item => ({
    ...item,
    displayMeta: compactUpcomingMeta(item.displayMeta),
  }));

  if (isTravelDay) {
    const legs = rawLegs.slice(0, 4).map(formatTravelLeg);
    const legIdSet = new Set(legs.map(leg => leg.id));

    const firstLeg = legs[0];
    let dayPrefix = 'Tomorrow';
    if (typeof firstLeg?.ts === 'number' && Number.isFinite(firstLeg.ts)) {
      const diff = localDayDiff(firstLeg.ts, nowMs);
      if (diff <= 0) dayPrefix = 'Today';
      else if (diff === 1) dayPrefix = 'Tomorrow';
      else dayPrefix = new Date(firstLeg.ts * 1000).toLocaleDateString('en-US', { weekday: 'short' });
    } else if (/\btoday\b/i.test(firstLeg?.item.displayMeta || firstLeg?.item.age || '')) {
      dayPrefix = 'Today';
    }

    const tripTitle = options.activeProject?.title?.trim()
      || (legs[legs.length - 1]?.label ? `Trip · ${legs[legs.length - 1].label.split(' · ')[0]}` : 'Travel');
    const countdown = formatCountdown(firstLeg?.ts, nowMs) || (dayPrefix === 'Today' ? 'Today' : 'Tomorrow');

    // Collect pre-trip & today checkable actions inside the Hero card
    const baseActions = options.todayItems.filter(item => !legIdSet.has(item.id));
    const actionIds = new Set(baseActions.map(item => item.id));
    const briefingKeywords = extractBriefingKeywords(options.briefingLine ?? '');

    // Surface high-signal Today mailWatch items (e.g. today's insurer portal notice) as checkable pre-trip rows.
    // Never yank older multi-day mail (e.g. yesterday's 16 Dec sibling thread) out of Later & admin just
    // because a cached briefing line still mentions the same sender keyword.
    const promotedMailIds = new Set<string>();
    const promotedMail: Array<HomeTodoItem & { displayTitle: string; displayMeta: string }> = [];
    for (const mail of options.mailWatch ?? []) {
      if (actionIds.has(mail.id) || legIdSet.has(mail.id)) continue;
      const title = cleanDisplayText(mail.displayTitle || mail.title, options.activeProject?.title);
      const meta = (mail.displayMeta || mail.age || '').replace(/\s*[—–]\s*/g, ', ');
      const hay = `${title} ${mail.title}`.toLowerCase();
      const matchesBriefing = briefingKeywords.some(kw => hay.includes(kw));
      const isTodayMeta = /^today$/i.test(meta.trim());
      const isFromToday = typeof mail.ts === 'number' && Number.isFinite(mail.ts) && mail.ts > 0
        ? localDayDiff(mail.ts, nowMs) >= 0
        : isTodayMeta;
      if (isFromToday && (isTodayMeta || matchesBriefing)) {
        // Avoid duplicating near-identical mails from one profile sender in the Hero card: surface the top 1 matching mail.
        const keyStem = title.toLowerCase().replace(/\d+/g, '').replace(/\s+/g, ' ').trim().slice(0, 18);
        const alreadySimilar = promotedMail.some(existing =>
          existing.displayTitle.toLowerCase().replace(/\d+/g, '').replace(/\s+/g, ' ').trim().slice(0, 18) === keyStem
          || (clientProfile().travel?.mailDedupeTerms ?? []).some(term => {
            const pattern = termRegex([term]);
            return Boolean(pattern && pattern.test(title) && pattern.test(existing.displayTitle));
          }),
        );
        if (!alreadySimilar && promotedMail.length < 2) {
          promotedMailIds.add(mail.id);
          actionIds.add(mail.id);
          promotedMail.push({
            ...mail,
            displayTitle: title,
            displayMeta: meta || 'Today',
          });
        }
      }
    }

    const actions = [...baseActions, ...promotedMail].sort((a, b) => {
      const scoreDiff = travelActionScore(b, briefingKeywords) - travelActionScore(a, briefingKeywords);
      if (scoreDiff !== 0) return scoreDiff;
      return 0;
    });

    const nonTripComingUp = normalizedComingUp.filter(item => !legIdSet.has(item.id));
    const remainingLater = later.filter(item => !promotedMailIds.has(item.id));

    return {
      mode: 'travel',
      dayPrefix,
      tripTitle,
      countdown,
      legs,
      actions,
      nonTripComingUp,
      later: remainingLater,
    };
  }

  if (options.todayItems.length > 0) {
    return {
      mode: 'ordinary',
      todayItems: options.todayItems,
      comingUp: normalizedComingUp,
      later,
    };
  }

  return {
    mode: 'quiet',
    quote: options.quote,
    comingUp: normalizedComingUp,
    later,
  };
}

function isWorkMeetingCandidate(
  item: { title: string; displayTitle?: string; source: string; kind?: string; ts?: number; allDay?: boolean },
  nowMs: number,
): boolean {
  if (typeof item.ts !== 'number' || !Number.isFinite(item.ts) || item.ts <= 0) return false;
  if (item.allDay) return false;
  if (localDayDiff(item.ts, nowMs) !== 0) return false;
  const title = (item.displayTitle || item.title || '').trim();
  if (!title) return false;
  if (item.kind === 'event' || item.source === 'Calendar') return true;
  if (WORK_ACTION_VERB_RE.test(title)) return false;
  return WORK_MEETING_HINT_RE.test(title);
}

export function buildWorkHeroModel(options: {
  scopeData: HomeScopeData | undefined;
  workNeedsYou: WorkNeedsYouItem[];
  workLater: HomeLaterItem[];
  checkedIds: ReadonlySet<string>;
  nowMs?: number;
}): WorkHeroModel {
  const nowMs = options.nowMs ?? Date.now();
  const meetings: WorkMeetingSpotlight[] = [];
  const seenMeetingIds = new Set<string>();

  const considerMeeting = (item: {
    id: string;
    title: string;
    displayTitle?: string;
    source: string;
    kind?: string;
    prefill: string;
    sessionId?: string | null;
    ts?: number;
    allDay?: boolean;
  }) => {
    if (seenMeetingIds.has(item.id)) return;
    if (!isWorkMeetingCandidate(item, nowMs)) return;
    seenMeetingIds.add(item.id);
    const ts = item.ts!;
    meetings.push({
      id: item.id,
      title: cleanDisplayText(item.displayTitle || item.title),
      timeLabel: formatLocalHM(ts),
      countdown: formatCountdown(ts, nowMs),
      prefill: item.prefill,
      sessionId: item.sessionId,
      source: item.source,
      ts,
    });
  };

  for (const item of options.scopeData?.comingUp ?? []) considerMeeting(item);
  for (const item of options.scopeData?.todo ?? []) considerMeeting(item);
  for (const item of options.workNeedsYou) considerMeeting(item);

  meetings.sort((a, b) => (a.ts ?? 0) - (b.ts ?? 0));
  const upcomingMeetings = meetings.filter(m => (m.ts ?? 0) * 1000 >= nowMs - 15 * 60_000);
  const nextMeeting = upcomingMeetings[0] ?? null;
  const meetingCount = meetings.length;

  const waitingOnTeam = options.workNeedsYou.filter(item => item.kind === 'followup');
  const directActions = options.workNeedsYou.filter(
    item => item.kind !== 'followup' && item.id !== nextMeeting?.id,
  );

  // If no upcoming meeting and no direct actions exist, promote waitingOnTeam into Hero so it stays informative.
  const promoteWaiting = !nextMeeting && directActions.length === 0 && waitingOnTeam.length > 0;
  const heroActions = promoteWaiting ? waitingOnTeam : directActions;
  const railWaiting = promoteWaiting ? [] : waitingOnTeam;

  const uncheckedSlackActions = (options.scopeData?.slackActions ?? []).filter(
    item => !options.checkedIds.has(item.id),
  ).length;
  const metaOpenTodos = options.scopeData?.slackMeta?.openTodos ?? 0;
  const slackTodoCount = uncheckedSlackActions > 0
    ? uncheckedSlackActions
    : (options.scopeData?.slackActions?.length ?? 0) > 0
      ? 0
      : metaOpenTodos;

  return {
    nextMeeting,
    meetingCount,
    heroActions,
    waitingOnTeam: railWaiting,
    later: options.workLater,
    slackTodoCount,
  };
}

export function buildPersonalFlatActions(options: {
  dueCount: number;
  overdueCount: number;
  mailActiveCount: number;
}): HeroActionRow[] {
  const rows: HeroActionRow[] = [];
  if (options.dueCount > 0) {
    rows.push({
      id: 'due-handoff',
      title: 'Run due items',
      meta: options.overdueCount > 0 ? `${options.overdueCount} overdue` : `${options.dueCount} today`,
      text: 'Run due-handoff',
    });
  }
  if (options.mailActiveCount > 0) {
    rows.push({
      id: 'mail-orders',
      title: 'Check mail',
      meta: `${options.mailActiveCount} active`,
      text: clientProfile().prompts?.checkMail || 'Check my personal email for deliveries, returns, refunds, and urgent personal admin',
    });
  }
  return rows;
}

export function buildWorkFlatActions(options: { slackCount: number }): HeroActionRow[] {
  const rows: HeroActionRow[] = [];
  if (options.slackCount > 0) {
    rows.push({
      id: 'slack-sweep',
      title: 'Slack to-dos',
      meta: `${options.slackCount} open`,
      text: '/slack-sweep',
    });
  }
  rows.push({
    id: 'work-mail',
    title: 'Check work mail',
    meta: '',
    text: 'Check work mail for urgent messages and follow-ups',
  });
  return rows;
}

const CLEARED_LEGS_TTL_MS = 7 * 86_400_000;

export function readClearedLegs(_isoDate = '', nowMs = Date.now()): Set<string> {
  try {
    const raw = JSON.parse(localStorage.getItem(CLEARED_LEGS_KEY) || 'null') as {
      version?: unknown;
      legs?: unknown;
      date?: unknown;
      ids?: unknown;
    } | null;
    if (!raw || typeof raw !== 'object') return new Set();
    if (raw.version === 2 && raw.legs && typeof raw.legs === 'object') {
      const out = new Set<string>();
      for (const [id, meta] of Object.entries(raw.legs as Record<string, unknown>)) {
        if (!id) continue;
        const clearedAtMs = typeof meta === 'number'
          ? meta
          : (meta && typeof meta === 'object' && typeof (meta as { clearedAtMs?: unknown }).clearedAtMs === 'number'
            ? (meta as { clearedAtMs: number }).clearedAtMs
            : nowMs);
        if (nowMs - clearedAtMs <= CLEARED_LEGS_TTL_MS) {
          out.add(id);
        }
      }
      return out;
    }
    if (Array.isArray(raw.ids)) {
      return new Set(raw.ids.filter((id): id is string => typeof id === 'string' && id.length > 0));
    }
  } catch {}
  return new Set();
}

export function saveClearedLegs(_isoDate: string, ids: ReadonlySet<string>, nowMs = Date.now()): void {
  try {
    if (ids.size === 0) {
      localStorage.removeItem(CLEARED_LEGS_KEY);
      return;
    }
    let existing: Record<string, number> = {};
    try {
      const prev = JSON.parse(localStorage.getItem(CLEARED_LEGS_KEY) || 'null') as {
        version?: unknown;
        legs?: Record<string, unknown>;
      } | null;
      if (prev && prev.version === 2 && prev.legs && typeof prev.legs === 'object') {
        for (const [k, v] of Object.entries(prev.legs)) {
          if (typeof v === 'number' && Number.isFinite(v)) existing[k] = v;
        }
      }
    } catch {}
    const legs: Record<string, number> = {};
    for (const id of ids) {
      legs[id] = existing[id] ?? nowMs;
    }
    localStorage.setItem(CLEARED_LEGS_KEY, JSON.stringify({ version: 2, legs }));
  } catch {}
}
