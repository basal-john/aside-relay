/** Work away mode: the server decides the window (work_away.py); the app only renders it. */

export type WorkAwayAction = { label: string; prompt: string };
export type WorkAway = {
  state: 'away' | 'welcomeBack';
  date: string;
  until: string;
  headline: string;
  line: string;
  actions: WorkAwayAction[];
};
/** Berlin dates, `from` inclusive and `until` exclusive. */
export type WorkAwayWindow = { from: string; until: string };

export const WORK_AWAY_WINDOW_KEY = 'asideRelayWorkAwayWindow';
export const WELCOME_BACK_KEY = 'asideRelayWelcomeBackDismissed';
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

function rec(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}
function str(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

export function parseWorkAway(raw: unknown): WorkAway | null {
  const data = rec(raw);
  const state = str(data?.state);
  if (!data || (state !== 'away' && state !== 'welcomeBack')) return null;
  const headline = str(data.headline);
  if (!headline) return null;
  const actions = (Array.isArray(data.actions) ? data.actions : [])
    .map(rec)
    .map(action => ({ label: str(action?.label), prompt: str(action?.prompt) }))
    .filter(action => action.label && action.prompt)
    .slice(0, 2);
  return { state, date: str(data.date), until: str(data.until), headline, line: str(data.line), actions };
}

export function parseWorkAwayWindow(raw: unknown): WorkAwayWindow | null {
  const data = rec(raw);
  const from = str(data?.from);
  const until = str(data?.until);
  return ISO_DAY.test(from) && ISO_DAY.test(until) && from < until ? { from, until } : null;
}

/** Today's date in Berlin (the window's calendar), as YYYY-MM-DD. */
export function berlinDay(now = new Date()): string {
  return new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Berlin', year: 'numeric', month: '2-digit', day: '2-digit' }).format(now);
}

/** Keep the server's next away window, so the first open on day one already starts on Personal. */
export function rememberWorkAwayWindow(window: WorkAwayWindow | null) {
  try {
    localStorage.removeItem('asideRelayWorkAway'); // day flag from the first version
    if (window) localStorage.setItem(WORK_AWAY_WINDOW_KEY, JSON.stringify(window));
    else localStorage.removeItem(WORK_AWAY_WINDOW_KEY);
  } catch {}
}

/** Decided before first paint from the saved window and the local clock; no network needed. */
export function isWorkAwayToday(now = new Date()): boolean {
  try {
    const window = parseWorkAwayWindow(JSON.parse(localStorage.getItem(WORK_AWAY_WINDOW_KEY) || 'null'));
    if (!window) return false;
    const day = berlinDay(now);
    return window.from <= day && day < window.until;
  } catch {
    return false;
  }
}

/** The welcome-back banner is dismissed for its own day only. */
export function isWelcomeBackDismissed(away: WorkAway): boolean {
  try { return localStorage.getItem(WELCOME_BACK_KEY) === away.date; } catch { return false; }
}

export function dismissWelcomeBack(away: WorkAway) {
  try { localStorage.setItem(WELCOME_BACK_KEY, away.date); } catch {}
}
