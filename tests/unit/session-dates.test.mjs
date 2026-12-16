import assert from 'node:assert/strict';
import test from 'node:test';
import {
  dateGroup,
  dateSeconds,
  formatSessionTime,
  localCalendarDayDiff,
  resolveNativeSessionActivity,
} from '../../web/src/sessionDates.ts';

function localSec(year, month, day, hour = 0, minute = 0, second = 0) {
  return new Date(year, month - 1, day, hour, minute, second).getTime() / 1000;
}

test('dateGroup and formatSessionTime stay consistent across local midnight boundaries', () => {
  const now = new Date(2026, 11, 15, 10, 57, 0); // Tue Dec 15 2026, 10:57 local

  // Exact local midnight today must be Today (not Yesterday)
  const midnightToday = localSec(2026, 12, 15, 0, 0, 0);
  assert.equal(localCalendarDayDiff(midnightToday, now), 0);
  assert.equal(dateGroup(midnightToday, now), 'Today');
  assert.equal(formatSessionTime(midnightToday, now), '00:00');

  // 23:59:59 yesterday is Yesterday
  const lateYesterday = localSec(2026, 12, 14, 23, 59, 59);
  assert.equal(localCalendarDayDiff(lateYesterday, now), 1);
  assert.equal(dateGroup(lateYesterday, now), 'Yesterday');
  assert.equal(formatSessionTime(lateYesterday, now), 'Yesterday');

  // 00:00:00 yesterday is Yesterday
  const earlyYesterday = localSec(2026, 12, 14, 0, 0, 0);
  assert.equal(localCalendarDayDiff(earlyYesterday, now), 1);
  assert.equal(dateGroup(earlyYesterday, now), 'Yesterday');
  assert.equal(formatSessionTime(earlyYesterday, now), 'Yesterday');

  // Yesterday afternoon ("Whether to keep or sell the flat" at 13:28 on Dec 14)
  const flatChat = localSec(2026, 12, 14, 13, 28, 56);
  assert.equal(dateGroup(flatChat, now), 'Yesterday');
  assert.equal(formatSessionTime(flatChat, now), 'Yesterday');

  // 2..6 days ago are Previous 7 days and show a short weekday
  const sixDaysAgo = localSec(2026, 12, 9, 8, 15, 0);
  assert.equal(localCalendarDayDiff(sixDaysAgo, now), 6);
  assert.equal(dateGroup(sixDaysAgo, now), 'Previous 7 days');
  assert.notEqual(formatSessionTime(sixDaysAgo, now), 'Yesterday');

  // 7 days ago rolls into Month name
  const sevenDaysAgo = localSec(2026, 12, 8, 23, 59, 0);
  assert.equal(localCalendarDayDiff(sevenDaysAgo, now), 7);
  assert.equal(dateGroup(sevenDaysAgo, now), 'December');

  // Previous year includes year in group heading
  const lastYear = localSec(2025, 11, 20, 12, 0, 0);
  assert.equal(dateGroup(lastYear, now), 'November 2025');
});

test('dateGroup and formatSessionTime handle DST fall-back and spring-forward days cleanly', () => {
  // European DST fall-back is Oct 25 2026 (25-hour day); US DST fall-back is Nov 1 2026.
  // Checking 00:15 the day before on both dates ensures calendar-day math never slips across 25h days.
  for (const [year, month, day] of [[2026, 10, 26], [2026, 11, 2], [2026, 3, 30], [2026, 3, 9]]) {
    const now = new Date(year, month - 1, day, 9, 0, 0);
    const prevDate = new Date(year, month - 1, day - 1, 0, 15, 0);
    const prevSec = prevDate.getTime() / 1000;
    assert.equal(dateGroup(prevSec, now), 'Yesterday');
    assert.equal(formatSessionTime(prevSec, now), 'Yesterday');
  }
});

test('resolveNativeSessionActivity prefers backend mtime and falls back to latestRun/createdAt', () => {
  // 1) Explicit mtime from patched backend wins directly
  const explicitTs = Date.parse('2026-12-14T12:28:56Z') / 1000;
  const fromBackend = resolveNativeSessionActivity({
    id: 'GbrJC6DAIFuzghK5',
    status: 'idle',
    mtime: explicitTs,
    updatedAt: '2026-12-14T12:28:56Z',
  });
  assert.equal(fromBackend.mtime, explicitTs);
  assert.equal(fromBackend.updatedAt, '2026-12-14T12:28:56Z');

  // 2) Defensive fallback when mtime is absent and updatedAt was bumped today by a closed-tab notice
  const fallbackIdle = resolveNativeSessionActivity({
    id: 'GbrJC6DAIFuzghK5',
    status: 'idle',
    createdAt: '2026-12-14T09:26:07.000Z',
    updatedAt: '2026-12-15T09:13:05.000Z',
    latestRun: {
      startedAt: '2026-12-14T12:28:13.000Z',
      finishedAt: '2026-12-14T12:28:56.000Z',
    },
  });
  assert.equal(fallbackIdle.mtime, explicitTs);
  assert.equal(fallbackIdle.updatedAt, '2026-12-14T12:28:56.000Z');

  // 3) Running session advances with updatedAt
  const running = resolveNativeSessionActivity({
    id: 'RUNNINGCHAT00001',
    status: 'running',
    createdAt: '2026-12-15T09:00:00.000Z',
    updatedAt: '2026-12-15T09:59:38.000Z',
    latestRun: { startedAt: '2026-12-15T09:55:07.000Z', finishedAt: null },
  });
  assert.equal(running.mtime, Date.parse('2026-12-15T09:59:38.000Z') / 1000);

  // 4) Old empty chat renamed today keeps createdAt
  const oldEmpty = resolveNativeSessionActivity({
    id: 'OLDEMPTY00000001',
    status: 'idle',
    createdAt: '2026-11-04T10:35:43.000Z',
    updatedAt: '2026-12-15T09:50:00.000Z',
    latestRun: null,
  });
  assert.equal(oldEmpty.mtime, Date.parse('2026-11-04T10:35:43.000Z') / 1000);

  // 5) Legacy minimal item with only updatedAt still works
  const minimal = resolveNativeSessionActivity({
    id: 'MINIMAL000000001',
    status: 'idle',
    updatedAt: '2026-12-15T08:00:00.000Z',
  });
  assert.equal(minimal.mtime, Date.parse('2026-12-15T08:00:00.000Z') / 1000);
});

test('dateSeconds normalizes seconds, milliseconds, microseconds, nanoseconds, and ISO strings', () => {
  const sec = 1_797_251_336;
  assert.equal(dateSeconds(sec), sec);
  assert.equal(dateSeconds(sec * 1_000), sec);
  assert.equal(dateSeconds(sec * 1_000_000), sec);
  assert.equal(dateSeconds(sec * 1_000_000_000), sec);
  assert.equal(dateSeconds('2026-12-14T12:28:56.000Z'), sec);
  assert.equal(dateSeconds(0), 0);
  assert.equal(dateSeconds(''), 0);
  assert.equal(dateSeconds(null), 0);
});
