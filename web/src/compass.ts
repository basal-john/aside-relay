/** Personal home "Tonight" card: parsing and per-day open state. Work never shows it. */

export type HomeCompass = {
  title: string;
  move: string;
  lines: string[];
  week: string;
  checkIn: { label: string; prompt: string; skill?: string };
  mode: string;
  modeLabel?: string;
  reportedDays: number;
};

export const COMPASS_CHECKIN_PROMPT =
  'Who got my attention today? What pulled me away? What can I leave unfinished tomorrow?';
export const COMPASS_OPEN_KEY = 'aside-relay.compass.open';

function rec(value: unknown): Record<string, unknown> | undefined {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}
/** Plain sentences only: em and en dashes become commas. */
function str(value: unknown): string {
  return typeof value === 'string' ? value.replace(/\s*[—–]\s*/g, ', ').trim() : '';
}

/** Tolerant parse of `personal.compass`; anything unusable hides the card. */
export function parseCompass(raw: unknown): HomeCompass | null {
  const data = rec(raw);
  if (!data) return null;
  const move = str(rec(data.oneMove)?.text);
  const mode = str(data.mode);
  const modeLabel = str(data.modeLabel);
  if (!move && !modeLabel && !['ordinary', 'busy', 'travel'].includes(mode)) return null;
  const checkIn = rec(data.checkIn);
  const lines = Array.isArray(data.lines) ? data.lines.map(str).filter(Boolean).slice(0, 3) : [];
  return {
    title: str(data.title) || 'Tonight',
    move,
    lines,
    week: str(data.week),
    checkIn: {
      label: str(checkIn?.label) || 'How was today?',
      prompt: str(checkIn?.prompt) || COMPASS_CHECKIN_PROMPT,
      ...(/^[a-z0-9-]{1,64}$/.test(str(checkIn?.skill)) ? { skill: str(checkIn?.skill) } : {}),
    },
    mode: mode || 'ordinary',
    ...(modeLabel ? { modeLabel } : {}),
    reportedDays: Math.max(0, Math.floor(typeof data.reportedDays === 'number' ? data.reportedDays : 0)),
  };
}

export function localDayKey(now = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** Open/closed is remembered for the calendar day only; each new day starts closed. */
export function readCompassOpen(now = new Date()): boolean {
  try {
    const saved = rec(JSON.parse(localStorage.getItem(COMPASS_OPEN_KEY) || 'null') as unknown);
    return Boolean(saved && saved.day === localDayKey(now) && saved.open === true);
  } catch {
    return false;
  }
}

export function saveCompassOpen(open: boolean, now = new Date()) {
  try { localStorage.setItem(COMPASS_OPEN_KEY, JSON.stringify({ day: localDayKey(now), open })); } catch {}
}
