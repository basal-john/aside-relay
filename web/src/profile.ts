/**
 * The personal vocabulary and prompts the web app needs from the user's private profile
 * (~/.aside-relay/profile.json, section "web", served by GET /api/profile). Nothing personal
 * is built in: without a profile the app uses neutral defaults. The last profile is kept in
 * localStorage so the first paint already classifies chats the way the user expects.
 */
export type ScopeTermKey = 'personalPeople' | 'workPeople' | 'workTerms' | 'workTicketPrefixes' | 'personalTerms' | 'metaTerms';

export type ClientProfile = {
  /** Extra whole-word terms merged into the generic chat classifier lists. */
  scopeTerms?: Partial<Record<ScopeTermKey, string[]>>;
  /** Repository names whose "repo #123" mentions are PR-review noise on Home. */
  prNoiseRepos?: string[];
  /** PR-review channel names (without "#") whose mentions are PR-review noise on Home. */
  prReviewChannels?: string[];
  /** Starter and workflow prompts that name personal accounts, channels or people. */
  prompts?: {
    teamFollowups?: string;
    checkMail?: string;
    /** The child's school tile. Hidden when no child is configured. */
    childWeek?: { title?: string; detail?: string; text?: string };
  };
  /** The child's name, used to find their school items on the Personal rail. */
  childName?: string;
  /** Trip vocabulary for the Personal Hero rail. */
  travel?: {
    /** Extra words that mark a pre-trip action worth surfacing first. */
    prepTerms?: string[];
    /** Words in the daily lead that never count as a keyword match (the trip's place names). */
    briefingStopwords?: string[];
    /** Senders whose near-identical mails collapse to one Hero row. */
    mailDedupeTerms?: string[];
    /** Extra place name to short code mappings for travel legs (e.g. home city to its station code). */
    placeCodes?: Record<string, string>;
  };
};

export const PROFILE_STORAGE_KEY = 'asideRelayProfile';

const listeners = new Set<() => void>();
let current: ClientProfile = readStored();
let version = 0;

function storage(): Storage | undefined {
  try {
    return typeof localStorage === 'undefined' ? undefined : localStorage;
  } catch {
    return undefined;
  }
}

function readStored(): ClientProfile {
  try {
    const raw = storage()?.getItem(PROFILE_STORAGE_KEY);
    return raw ? sanitizeProfile(JSON.parse(raw)) : {};
  } catch {
    return {};
  }
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string' && item.trim() !== '').map(item => item.trim()) : [];
}

function text(value: unknown): string | undefined {
  return typeof value === 'string' && value.trim() ? value.trim() : undefined;
}

/** Keep only well-formed fields, so a bad response can never break the app. */
export function sanitizeProfile(raw: unknown): ClientProfile {
  if (!raw || typeof raw !== 'object') return {};
  const source = raw as Record<string, unknown>;
  const out: ClientProfile = {};
  const terms = source.scopeTerms;
  if (terms && typeof terms === 'object') {
    out.scopeTerms = {};
    for (const key of ['personalPeople', 'workPeople', 'workTerms', 'workTicketPrefixes', 'personalTerms', 'metaTerms'] as const) {
      const list = strings((terms as Record<string, unknown>)[key]);
      if (list.length) out.scopeTerms[key] = list;
    }
  }
  const repos = strings(source.prNoiseRepos);
  if (repos.length) out.prNoiseRepos = repos;
  const channels = strings(source.prReviewChannels);
  if (channels.length) out.prReviewChannels = channels;
  const prompts = source.prompts;
  if (prompts && typeof prompts === 'object') {
    const p = prompts as Record<string, unknown>;
    out.prompts = {};
    if (text(p.teamFollowups)) out.prompts.teamFollowups = text(p.teamFollowups);
    if (text(p.checkMail)) out.prompts.checkMail = text(p.checkMail);
    const child = p.childWeek;
    if (child && typeof child === 'object') {
      const c = child as Record<string, unknown>;
      out.prompts.childWeek = { title: text(c.title), detail: text(c.detail), text: text(c.text) };
    }
  }
  if (text(source.childName)) out.childName = text(source.childName);
  const travel = source.travel;
  if (travel && typeof travel === 'object') {
    const t = travel as Record<string, unknown>;
    const cleanTravel: NonNullable<ClientProfile['travel']> = {};
    for (const key of ['prepTerms', 'briefingStopwords', 'mailDedupeTerms'] as const) {
      const list = strings(t[key]);
      if (list.length) cleanTravel[key] = list;
    }
    const codes = t.placeCodes;
    if (codes && typeof codes === 'object' && !Array.isArray(codes)) {
      const entries = Object.entries(codes as Record<string, unknown>)
        .filter((entry): entry is [string, string] => entry[0].trim() !== '' && typeof entry[1] === 'string' && entry[1].trim() !== '')
        .map(([place, code]) => [place.trim(), code.trim()] as [string, string]);
      if (entries.length) cleanTravel.placeCodes = Object.fromEntries(entries);
    }
    if (Object.keys(cleanTravel).length) out.travel = cleanTravel;
  }
  return out;
}

export function clientProfile(): ClientProfile {
  return current;
}

/** Bumps on every change; classifiers rebuild their regexes when it moves. */
export function profileVersion(): number {
  return version;
}

export function setClientProfile(next: unknown, { persist = true }: { persist?: boolean } = {}) {
  const clean = sanitizeProfile(next);
  if (JSON.stringify(clean) === JSON.stringify(current)) return;
  current = clean;
  version += 1;
  if (persist) {
    try {
      storage()?.setItem(PROFILE_STORAGE_KEY, JSON.stringify(clean));
    } catch {
      // Private mode or a full quota: the profile still applies for this visit.
    }
  }
  for (const listener of listeners) listener();
}

export function subscribeProfile(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
