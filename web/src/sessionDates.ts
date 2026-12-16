const MS_PER_DAY = 86_400_000;

function localDayIndex(date: Date): number {
  return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / MS_PER_DAY);
}

/** Calendar-day difference in the user's local timezone (0 = today, 1 = yesterday). */
export function localCalendarDayDiff(seconds: number, now: Date = new Date()): number {
  const date = new Date(seconds * 1000);
  if (!Number.isFinite(seconds) || !Number.isFinite(date.getTime())) return Number.NaN;
  return localDayIndex(now) - localDayIndex(date);
}

/** Group heading for a conversation timestamp, aligned with local calendar days across DST and midnight. */
export function dateGroup(seconds: number, now: Date = new Date()): string {
  const date = new Date(seconds * 1000);
  if (!Number.isFinite(seconds) || !Number.isFinite(date.getTime())) return 'Today';
  const dayDiff = localDayIndex(now) - localDayIndex(date);
  if (dayDiff <= 0) return 'Today';
  if (dayDiff === 1) return 'Yesterday';
  if (dayDiff <= 6) return 'Previous 7 days';
  return date.toLocaleDateString('en-US', {
    month: 'long',
    year: date.getFullYear() === now.getFullYear() ? undefined : 'numeric',
  });
}

/** Compact row timestamp consistent with dateGroup() across local midnight and DST boundaries. */
export function formatSessionTime(seconds: number, now: Date = new Date()): string | null {
  const date = new Date(seconds * 1000);
  if (!seconds || !Number.isFinite(seconds) || !Number.isFinite(date.getTime())) return null;
  const dayDiff = localDayIndex(now) - localDayIndex(date);
  if (dayDiff <= 0) return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  if (dayDiff === 1) return 'Yesterday';
  if (dayDiff <= 6) return date.toLocaleDateString([], { weekday: 'short' });
  return date.toLocaleDateString([], { month: 'short', day: 'numeric' });
}

export function dateSeconds(value: unknown): number {
  if (typeof value === 'number' && Number.isFinite(value)) {
    if (value <= 0) return 0;
    if (value >= 1e17) return value / 1e9;
    if (value >= 1e14) return value / 1e6;
    return value >= 1e11 ? value / 1000 : value;
  }
  const milliseconds = typeof value === 'string' && value.trim() ? Date.parse(value) : Number.NaN;
  return Number.isFinite(milliseconds) && milliseconds > 0 ? milliseconds / 1000 : 0;
}

function latestRunActivitySeconds(run: unknown): number {
  if (typeof run !== 'object' || run === null) return 0;
  const candidates = [
    dateSeconds(Reflect.get(run, 'finishedAt')),
    dateSeconds(Reflect.get(run, 'abortedAt')),
    dateSeconds(Reflect.get(run, 'lastMessageTimestamp')),
    dateSeconds(Reflect.get(run, 'startedAt')),
  ];
  for (const key of ['finalAssistantMessage', 'userMessage']) {
    const message = Reflect.get(run, key);
    if (typeof message === 'object' && message !== null) {
      candidates.push(dateSeconds(Reflect.get(message, 'timestamp')));
    }
  }
  return Math.max(0, ...candidates);
}

/** Resolve the effective conversation activity timestamp for a native preview item. */
export function resolveNativeSessionActivity(item: object): { mtime: number; updatedAt: string } {
  const explicitMtime = dateSeconds(Reflect.get(item, 'mtime'));
  const rawUpdatedAt = Reflect.get(item, 'updatedAt');
  const updatedString = typeof rawUpdatedAt === 'string' ? rawUpdatedAt : '';
  if (explicitMtime > 0) {
    return { mtime: explicitMtime, updatedAt: updatedString || new Date(explicitMtime * 1000).toISOString() };
  }
  const status = Reflect.get(item, 'status');
  const runSeconds = latestRunActivitySeconds(Reflect.get(item, 'latestRun'));
  const createdSeconds = dateSeconds(Reflect.get(item, 'createdAt'));
  const updatedSeconds = dateSeconds(updatedString);
  const seconds = status === 'running'
    ? Math.max(runSeconds, updatedSeconds, createdSeconds)
    : runSeconds || createdSeconds || updatedSeconds;
  return {
    mtime: seconds,
    updatedAt: seconds > 0 ? new Date(seconds * 1000).toISOString() : updatedString || new Date(0).toISOString(),
  };
}
