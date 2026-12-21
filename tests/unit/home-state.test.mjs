import './profile-fixture.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import {
  scheduledSet,
  readPlaybookSet,
  savePlaybookSet,
  liveAndReady,
  promptTitle,
  parseHomeSnapshot,
  mergeWorkCommitments,
  mergeNeedsYou,
  splitPersonalItems,
  buildWorkNeedsYou,
  buildPersonalToday,
  cleanDisplayText,
  fallbackBriefingLine,
  isPrReviewText,
  formatSweepAge,
  nextChildDetail,
  v5Workflows,
} from '../../web/src/homeState.ts';
import { swipeVisibility } from '../../web/src/swipeState.ts';
import { tabDomain } from '../../web/src/browser.ts';

function installStorage(t, getter) {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get: getter });
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis, 'localStorage', descriptor);
    else delete globalThis.localStorage;
  });
}

const monday = hour => new Date(2026, 10, 23, hour);
test('office hours include 08:00 and end at 17:00 on local weekdays', () => {
  assert.deepEqual([7, 8, 16, 17].map(hour => scheduledSet(monday(hour))), ['Personal', 'Work', 'Work', 'Personal']);
  assert.equal(scheduledSet(new Date(2026, 10, 22, 12)), 'Personal');
});

test('both explicit sets survive reload and override the schedule', t => {
  const { window } = new JSDOM('', { url: 'https://example.test' });
  t.after(() => window.close());
  installStorage(t, () => window.localStorage);
  assert.equal(readPlaybookSet(monday(18)), 'Personal');
  savePlaybookSet('Work');
  assert.equal(readPlaybookSet(monday(18)), 'Work');
  savePlaybookSet('Personal');
  assert.equal(readPlaybookSet(monday(9)), 'Personal');
  window.localStorage.setItem(window.localStorage.key(0), 'stale');
  assert.equal(readPlaybookSet(monday(9)), 'Work');
});

test('blocked storage still provides working scheduled defaults', t => {
  installStorage(t, () => { throw new Error('Storage disabled'); });
  assert.doesNotThrow(() => savePlaybookSet('Work'));
  assert.equal(readPlaybookSet(monday(18)), 'Personal');
});

test('waiting and suspended take precedence, followed by running and unread, newest first', () => {
  const session = (id, status, mtime, extra = {}) => ({ id, status, mtime, ...extra });
  const sessions = [
    session('unread', 'idle', 50, { unread: true }), session('old run', 'running', 10),
    session('done', 'idle', 100), session('waiting', 'waiting', 14, { unread: true }),
    session('new run', 'running', 20, { unread: true }), session('approval', 'suspended', 11),
    session('archived', 'running', 120, { archived: true }), session('gate', 'running', 22, { suspensionKind: 'approval' }),
  ];
  assert.deepEqual(liveAndReady(sessions).map(({ session, badge }) => [session.id, badge]), [
    ['gate', 'ACT'], ['waiting', 'ACT'], ['approval', 'ACT'], ['new run', 'LIVE'], ['old run', 'LIVE'], ['unread', 'READY'],
  ]);
  assert.equal(sessions[0].id, 'unread');
});

test('Home has no attention cards for an empty or settled list', () => {
  assert.deepEqual(liveAndReady([]), []);
  assert.deepEqual(liveAndReady([{ status: 'idle' }, { status: 'waiting', archived: true }]), []);
});

test('swipe trays are invisible at rest and remain visible until closing finishes', () => {
  assert.equal(swipeVisibility(false, false, false), 'hidden');
  for (const [open, dragging, closing] of [[false, true, false], [true, false, false], [true, true, false], [false, false, true]]) {
    assert.equal(swipeVisibility(open, dragging, closing), 'visible');
  }
});

test('prompt titles remove leading context references before truncation and preserve ordinary links', () => {
  const text = 'Read [the notes](https://example.test) and compare the two recommendations in detail.';
  const tab = '[@tab "A \\"quoted\\" title"]' + '(https://example.test/a\\)b)';
  assert.equal(promptTitle([tab, '[@file](/a (copy)/b)', '', text].join('\n')), text.slice(0, 72));
  assert.equal(promptTitle(tab + ' ' + text), text.slice(0, 72));
  assert.equal(promptTitle(tab), '');
  assert.equal(promptTitle(tab.slice(0, -3)), '');
  assert.equal(promptTitle('[@tab "Incomplete title'), '');
  assert.equal(promptTitle('Compare ' + tab), 'Compare ' + tab);
});

test('tab source labels handle app hosts, other websites and missing URLs', () => {
  assert.equal(tabDomain('https://app.slack.com/client/T/C'), 'SLACK');
  assert.equal(tabDomain('https://example.atlassian.net/browse/ABC-123'), 'JIRA');
  assert.equal(tabDomain('https://www.x.com/'), 'X.COM');
  assert.equal(tabDomain('about:blank'), 'TAB');
});

test('isPrReviewText identifies PR review noise and keeps leadership items', () => {
  assert.equal(isPrReviewText('Review core-lib#27035 (ABC-5135)'), true);
  assert.equal(isPrReviewText('acme-app#4275 PR open REVIEW_REQUIRED'), true);
  assert.equal(isPrReviewText('Run pr-review-sweep'), true);
  assert.equal(isPrReviewText('Posted in #test-team-pr-reviews'), true);
  assert.equal(isPrReviewText('Could you review this PR?'), true);
  assert.equal(isPrReviewText('Please do code owners review'), true);
  assert.equal(isPrReviewText('Reply to Morgan on INC-100 staging DB'), false);
  assert.equal(isPrReviewText('DM Felix the handover before leaving Friday'), false);
});

test('parseHomeSnapshot parses work leadership pillars, filters PR noise, and ignores removed log fields', () => {
  assert.equal(parseHomeSnapshot(null), undefined);
  assert.equal(parseHomeSnapshot('bad'), undefined);
  const parsed = parseHomeSnapshot({
    version: 2,
    generatedAt: '2026-12-15T09:30:00+01:00',
    generatedAtEpoch: 1797323400,
    date: '2026-12-15',
    dateLabel: 'Tuesday, Dec 15',
    stale: false,
    refreshing: false,
    scope: 'work',
    followups: [
      { id: 'f1', person: 'Arlo', summary: 'Year-end review checkmark', source: 'Slack', timing: 'Promised 10 Dec', nudged: true, nudgedLabel: 'Nudged W50', urgency: 'high', prefill: 'Check Arlo' },
      { id: 'f-pr', person: 'Selma', summary: 'review of core-lib#27035 PR open', source: 'Slack', timing: '10 Dec' },
    ],
    commitments: [
      { id: 'c1', title: 'DM Felix the handover before Friday', source: 'Huddle', timeline: 'Due Fri', timelineKind: 'soon', prefill: 'DM Felix' },
      { id: 'c-pr', title: 'Re-review core-lib#27069', source: 'Daily', timeline: 'Overdue', timelineKind: 'overdue' },
    ],
    slackActions: [
      { id: 's1', source: 'Slack', title: 'Reply to Morgan on INC-100', age: '14m', kind: 'reply', prefill: 'Draft reply' },
    ],
    slackMeta: { lastSweep: '15 Dec 09:20', openTodos: 1, cached: true },
    oneOnOnes: [
      { id: '1on1:nolan', person: 'Nolan', role: 'Direct', openItems: 3, lastDate: '10 Dec', prefill: '/one-on-one-prep Nolan' },
      { id: '1on1:emil', person: 'Emil', role: 'Direct', openItems: 2, lastDate: '1 Dec', away: 'Away until 15 Jan', prefill: '/one-on-one-prep Emil' },
    ],
    done: [
      { id: 'd1', time: '09:05', agent: 'Aside', title: 'Replied in INC-100', person: 'Morgan', initials: 'MK' },
    ],
    dailySummary: { date: '2026-12-15', dateLabel: '15 Dec', title: 'Daily', summary: 'Aligned handover.' },
  });
  assert.ok(parsed);
  const work = parsed.scopes.work;
  assert.ok(work);
  assert.equal(work.followups.length, 1);
  assert.equal(work.commitments.length, 1);
  assert.equal(work.slackActions.length, 1);
  assert.equal(work.oneOnOnes.length, 2);
  assert.equal('done' in work, false);
  assert.equal('dailySummary' in work, false);
  assert.equal(work.counts.oneOnOnes, 1); // Emil is away
  assert.equal('pr' in work.counts, false);
  assert.equal('done' in work.counts, false);
  assert.equal('brief' in work.counts, false);
});

test('mergeWorkCommitments ranks Due today, recent overdue <=3d, and due within 48h/week ahead of stale overdue', () => {
  const nowMs = new Date(2026, 11, 15, 10, 30, 0).getTime();
  const daySec = 86400;
  const baseTs = Math.floor(nowMs / 1000);
  const snapshotCommitments = [
    { id: 'c-stale-ov', title: 'Old meeting item', source: 'Daily', timeline: 'Overdue · 8 Dec', timelineKind: 'overdue', prefill: 'old', ts: baseTs - 7 * daySec },
    { id: 'c-week', title: 'Morgan prep', source: 'Meeting', timeline: 'Due 18 Dec', timelineKind: 'soon', prefill: 'm', ts: baseTs + 3 * daySec },
    { id: 'c-48h', title: 'Set work OOO', source: 'Reminder', timeline: 'Due 16 Dec', timelineKind: 'soon', prefill: 'OOO', ts: baseTs + daySec },
    { id: 'c-recent-ov', title: 'Yesterday item', source: 'Reminder', timeline: 'Overdue · 14 Dec', timelineKind: 'overdue', prefill: 'y', ts: baseTs - daySec },
    { id: 'aside:s1', title: 'Existing session', source: 'Chat', timeline: 'Needs reply', timelineKind: 'today', prefill: '', sessionId: 's1', ts: baseTs - 300 },
  ];
  const sessions = [
    { id: 's1', title: 'Existing session', status: 'suspended', suspensionKind: 'approval', mtime: baseTs - 300 },
    { id: 's2', title: 'QE team handover note', status: 'waiting', mtime: baseTs - 120 },
    { id: 's3', title: 'Run pr-review-sweep on core-lib#27069', status: 'waiting', mtime: baseTs - 60 },
    { id: 's4', title: 'Lanka trip flight check', status: 'waiting', mtime: baseTs - 30 },
  ];
  const merged = mergeWorkCommitments(snapshotCommitments, sessions, nowMs);
  assert.deepEqual(
    merged.map(c => c.id),
    ['aside:s1', 'aside:s2', 'c-recent-ov', 'c-48h', 'c-week', 'c-stale-ov'],
  );

  const personal = mergeNeedsYou([], sessions, 'personal', nowMs);
  assert.deepEqual(personal.map(item => item.id), ['aside:s4']);
});

test('splitPersonalItems splits past days and earlier-today timed reminders into Overdue vs Needs me', () => {
  const now = new Date(2026, 11, 15, 11, 15, 0);
  const nowMs = now.getTime();
  const pastDayTs = new Date(2026, 11, 14, 18, 0, 0).getTime() / 1000;
  const earlierTodayTs = new Date(2026, 11, 15, 10, 0, 0).getTime() / 1000;
  const laterTodayTs = new Date(2026, 11, 15, 18, 0, 0).getTime() / 1000;
  const allDayTodayTs = new Date(2026, 11, 15, 0, 0, 0).getTime() / 1000;

  const parsed = parseHomeSnapshot({
    version: 3,
    date: '2026-12-15',
    scope: 'personal',
    overdue: [
      { id: 'ov-day', source: 'Due', title: 'Yesterday bill', age: 'Overdue · 14 Dec', kind: 'due', overdue: true, ts: pastDayTs },
    ],
    needsMe: [
      // Cached before 10:00, now 11:15 -> dynamically promoted to Overdue · 10:00!
      { id: 'ov-time', source: 'Due', title: 'Rug return label', age: '10:00', kind: 'due', overdue: false, allDay: false, ts: earlierTodayTs },
      { id: 'up-1', source: 'Due', title: 'Pack Lankan SIM', age: '18:00', kind: 'due', overdue: false, allDay: false, ts: laterTodayTs },
      { id: 'up-allday', source: 'Due', title: 'Undated all-day task', age: 'Today', kind: 'due', overdue: false, allDay: true, ts: allDayTodayTs },
    ],
  });
  const split = splitPersonalItems(parsed?.scopes.personal, [], nowMs);
  assert.deepEqual(split.overdue.map(i => [i.id, i.age]), [
    ['ov-day', 'Overdue · 14 Dec'],
    ['ov-time', 'Overdue · 10:00'],
  ]);
  assert.deepEqual(split.needsMe.map(i => [i.id, i.age]), [
    ['up-allday', 'Today'],
    ['up-1', '18:00'],
  ]);
});

test('formatSweepAge formats relative update ages cleanly', () => {
  const nowMs = 1797262200_000;
  assert.equal(formatSweepAge(0, nowMs), '—');
  assert.equal(formatSweepAge(nowMs / 1000 - 20, nowMs), 'just now');
  assert.equal(formatSweepAge(nowMs / 1000 - 240, nowMs), '4m ago');
  assert.equal(formatSweepAge(nowMs / 1000 - 7200, nowMs), '2h ago');
});

test('v5Workflows renders 4 plain-English Work and Personal quick actions', () => {
  const cachedWorkTiles = v5Workflows('work', {
    followupsCount: 12,
    slackCount: 2,
    slackCached: true,
    slackLastSweep: '15 Dec 08:30',
  });
  assert.deepEqual(
    cachedWorkTiles.map(tile => [tile.title, tile.detail, tile.text]),
    [
      ['Check Slack', '2 open', '/slack-sweep'],
      ['Team follow-ups', '12 waiting', 'Check direct report follow-ups and unanswered asks in #team-alpha'],
      ['1:1 prep', 'Directs & Mgr', '/one-on-one-prep'],
      ['Daily brief', 'Summarize day', 'brief me'],
    ],
  );
  assert.equal(cachedWorkTiles.some(tile => /\bpr\b|sweep/i.test(tile.title) || /pr-review/i.test(tile.text)), false);

  const uncachedWorkTiles = v5Workflows('work', {
    followupsCount: 12,
    slackCount: 0,
    slackCached: false,
    slackLastSweep: '11 Dec 07:45',
  });
  assert.equal(uncachedWorkTiles[0].detail, 'Last 11 Dec');
  assert.equal(uncachedWorkTiles[3].detail, 'Summarize day');

  const cachedEmptyWorkTiles = v5Workflows('work', {
    followupsCount: 12,
    slackCount: 0,
    slackCached: true,
    slackLastSweep: '15 Dec 09:00',
  });
  assert.equal(cachedEmptyWorkTiles[0].detail, 'All clear');

  const personalTiles = v5Workflows('personal', {
    overdueCount: 1,
    todayCount: 3,
    mailActiveCount: 2,
    childDetail: 'Deutsch test',
  });
  assert.deepEqual(
    personalTiles.map(tile => [tile.title, tile.detail, tile.text]),
    [
      ['Run due items', '1 overdue', 'Run due-handoff'],
      ['Check mail', '2 active', 'Check alex@example.com and alex.family@example.com for deliveries, returns, refunds, and urgent personal admin'],
      ["Leo's week", 'Deutsch test', 'Check [Leo] school digest, upcoming tests, and the learn.example.com study plan'],
      ['Discord news', 'Catch up', 'Discord sweep'],
    ],
  );
  const personalTodayTiles = v5Workflows('personal', {
    overdueCount: 0,
    todayCount: 2,
    mailActiveCount: 0,
  });
  assert.equal(personalTodayTiles[0].detail, '2 today');
  assert.equal(personalTodayTiles[1].detail, '0 active');
  assert.equal(personalTodayTiles[2].detail, 'School & Homework');
});

test('V6.1 buildWorkNeedsYou, buildPersonalToday, cleanDisplayText, and fallbackBriefingLine', () => {
  assert.equal(cleanDisplayText('Deine Bestellung ist abholbereit'), 'dm order ready for pickup');
  assert.equal(cleanDisplayText('[Leo] Medienprävention (6. Klasse), 08:45'), 'Leo Medienprävention (6. Klasse)');
  assert.equal(cleanDisplayText('Lanka trip: Pack cabin bags (see trip.md)', 'Lanka trip'), 'Pack cabin bags');
  assert.equal(cleanDisplayText('Taxi booking — Confirm van'), 'Taxi booking, Confirm van');

  const parsedWork = parseHomeSnapshot({
    version: 6,
    date: '2026-12-15',
    scope: 'work',
    briefingLine: 'Two team follow-ups and one handover before Friday.',
    slackActions: [
      { id: 'sl1', source: 'Slack', title: 'Reply to Morgan', displayTitle: 'Reply to Morgan on staging DB', displayMeta: '14m', age: '14m', kind: 'reply', prefill: 'Reply' },
    ],
    followups: [
      { id: 'fu1', person: 'Nolan', summary: 'Check flake', displayTitle: 'Nolan on staging flake', displayMeta: 'Nolan · Since 12 Dec', source: 'Slack', timing: 'Since 12 Dec', urgency: 'normal', prefill: 'Check Nolan' },
    ],
    commitments: [
      { id: 'cm1', title: 'DM Felix handover', displayTitle: 'Send Felix the handover', displayMeta: 'Due Fri', source: 'Huddle', timeline: 'Due Fri', timelineKind: 'soon', prefill: 'DM Felix' },
    ],
    later: [
      { id: 'cm-far', kind: 'commitment', title: 'Mira probation check-in', displayTitle: 'Mira probation check-in', displayMeta: 'Due 24 Mar', source: 'Reminder', prefill: 'Review Mira' },
    ],
  });
  const work = parsedWork?.scopes.work;
  assert.ok(work);
  assert.equal(work.briefingLine, 'Two team follow-ups and one handover before Friday.');
  assert.equal(work.later?.length, 1);
  assert.equal(work.later?.[0].displayMeta, 'Due 24 Mar');
  const workNeeds = buildWorkNeedsYou(work, [], new Set());
  assert.deepEqual(
    workNeeds.map(i => [i.id, i.displayTitle, i.displayMeta]),
    [
      ['sl1', 'Reply to Morgan on staging DB', '14m'],
      ['fu1', 'Nolan on staging flake', 'Nolan · Since 12 Dec'],
      ['cm1', 'Send Felix the handover', 'Due Fri'],
    ],
  );

  const parsedPersonal = parseHomeSnapshot({
    version: 6,
    date: '2026-12-15',
    scope: 'personal',
    overdue: [
      { id: 'ov1', source: 'Due', title: 'Rug return label', displayTitle: 'Send parcel return label', displayMeta: 'Overdue · 10:00', age: 'Overdue · 10:00', kind: 'due', overdue: true, prefill: 'Rug' },
    ],
    needsMe: [
      { id: 'dec1', source: 'Decision', title: 'Taxi booking — Confirm van', displayTitle: 'Confirm Springfield taxi van', displayMeta: 'Open chat', age: '12m', kind: 'decision', sessionId: 's-1', prefill: '' },
    ],
    activeProject: { title: 'Lanka trip', badge: 'Lanka trip · 3d', openCount: 5 },
  });
  const pToday = buildPersonalToday(parsedPersonal?.scopes.personal, [], new Set());
  assert.deepEqual(
    pToday.map(i => [i.id, i.displayTitle, i.displayMeta, Boolean(i.overdue)]),
    [
      ['ov1', 'Send parcel return label', 'Overdue · 10:00', true],
      ['dec1', 'Confirm Springfield taxi van', 'Open chat', false],
    ],
  );
  assert.equal(
    fallbackBriefingLine('personal', { openCount: 2, comingUpCount: 3, activeProjectBadge: 'Lanka trip · 3d' }),
    '3 days to Lanka. 2 things to handle today.',
  );
});

test('parseHomeSnapshot parses Personal V6 buckets (comingUp, routines, mailWatch, activeProject, agentReady) and nextChildDetail', () => {
  const parsed = parseHomeSnapshot({
    version: 5,
    date: '2026-12-15',
    scope: 'personal',
    overdue: [],
    needsMe: [
      { id: 'dec:1', source: 'Decision', title: 'Taxi booking — Confirm van', age: '5m', kind: 'decision', sessionId: 's-taxi', prefill: '' },
      { id: 'deliv:1', source: 'Delivery', title: 'Out for delivery: CeraVe', age: 'Today', kind: 'delivery', prefill: 'Check tracking' },
    ],
    comingUp: [
      { id: 'due:1', source: 'Due', title: 'Gulf Air check-in opens (ABCXYZ)', age: 'Thu 17 Dec · 10:25', kind: 'due', agentReady: true, prefill: 'Prepare check-in' },
      { id: 'cal:1', source: 'Calendar', title: '[Leo] Medienprävention (6. Klasse), 08:45', age: 'Tomorrow · 08:45', kind: 'event', prefill: 'Check digest' },
    ],
    routines: [
      { id: 'due:pill', source: 'Routine', title: 'Pill', age: '22:00', kind: 'routine', prefill: 'Mark Pill done' },
    ],
    mailWatch: [
      { id: 'mail:1', source: 'Claim', title: 'Reklamation: H&M Jeans', age: '14 Dec', kind: 'mail', agentReady: true, account: 'alex@example.com', prefill: 'Check Gmail' },
    ],
    activeProject: { title: 'Lanka trip', badge: 'Lanka trip · 3d', openCount: 9, path: '/tmp/Lanka Trip Dec 2026.md' },
  });
  const personal = parsed?.scopes.personal;
  assert.ok(personal);
  assert.equal(personal.needsMe[0].kind, 'decision');
  assert.equal(personal.needsMe[0].sessionId, 's-taxi');
  assert.equal(personal.needsMe[1].kind, 'delivery');
  assert.equal(personal.comingUp?.length, 2);
  assert.equal(personal.comingUp?.[0].agentReady, true);
  assert.equal(personal.routines?.length, 1);
  assert.equal(personal.mailWatch?.length, 1);
  assert.equal(personal.mailWatch?.[0].account, 'alex@example.com');
  assert.equal(personal.activeProject?.badge, 'Lanka trip · 3d');
  assert.equal(personal.counts.comingUp, 2);
  assert.equal(personal.counts.routines, 1);
  assert.equal(personal.counts.mailWatch, 1);
  assert.equal(nextChildDetail(personal.comingUp ?? []), 'Medienprävention');
  assert.equal(nextChildDetail([]), 'School & Homework');
});

test('proactive snapshot cards require usable data and tolerate invalid optional fields', () => {
  const inspiration = {
    title: 'Read a page', detail: 'Pick a short essay', modality: 'read', domain: 'Ideas',
    fit: 3, fitLabel: 'Good fit', reason: 'A short wait', prompt: 'Find an essay',
    generatedAt: '2026-12-21T12:00:00Z', nextModality: 'watch', nextDomain: 'Nature',
  };
  const todayLine = { text: 'Notice the light', author: 'Test Author', prompt: 'Find one example', bridge: 'A quiet day' };
  const parse = (fields) => parseHomeSnapshot({ version: 5, scope: 'personal', ...fields }).scopes.personal;
  assert.deepEqual(parse({ inspiration }).inspiration, inspiration);
  assert.deepEqual(parse({ inspiration: { ...inspiration, id: "card-1" } }).inspiration, { ...inspiration, id: "card-1" });
  assert.deepEqual(parse({ inspiration: { ...inspiration, id: 17 } }).inspiration, inspiration);
  assert.deepEqual(parse({ todayLine }).todayLine, todayLine);
  assert.deepEqual(parse({ inspiration: { ...inspiration, duration: 7, nextModality: 'listen' } }).inspiration,
    Object.fromEntries(Object.entries(inspiration).filter(([key]) => key !== 'nextModality')));
  assert.equal(parse({ inspiration: { ...inspiration, fit: 2.5 } }).inspiration, null);
  assert.equal(parse({ inspiration: { ...inspiration, generatedAt: 'last night' } }).inspiration, null);
  assert.equal(parse({ todayLine: { ...todayLine, prompt: '' } }).todayLine, null);
  assert.deepEqual(parse({ todayLine: { ...todayLine, source: [], bridge: null } }).todayLine, { ...todayLine, bridge: '' });
  assert.equal(parse({}).inspiration, null);
  assert.equal(parse({}).todayLine, null);
});

test('adds vetted mail and promotion aliases to Personal today without duplicating existing tasks', () => {
  const mail = (id, title, fields) => ({ id, title, source: 'Mail', kind: 'mail', ...fields });
  const scope = parseHomeSnapshot({
    version: 5, scope: 'personal',
    needsMe: [mail('existing', 'Reply to the hotel', { prefill: 'Use this original context' })],
    mailWatch: [
      mail('existing', 'Reply to the hotel', { vettedOpen: true, actionLabel: ' Draft ' }),
      mail('promoted', 'Check a booking', { promoted: true, actionLabel: 'Review' }),
      mail('alias', 'Answer a message', { needsAttention: true }),
      mail('unvetted', 'Monthly newsletter', { vettedOpen: 'true', actionLabel: 'Draft' }),
      mail('bad-label', 'Long label', { actionLabel: 'A very long label' }),
    ],
  }).scopes.personal;
  const items = buildPersonalToday(scope, [], new Set());
  assert.deepEqual(items.map(item => item.id).sort(), ['alias', 'existing', 'promoted']);
  const existing = items.find(item => item.id === 'existing');
  assert.equal(existing.vettedOpen, true);
  assert.equal(existing.actionLabel, 'Draft');
  assert.equal(existing.prefill, 'Use this original context');
  assert.equal(items.find(item => item.id === 'alias').promoted, true);
  assert.equal(scope.mailWatch.find(item => item.id === 'bad-label').actionLabel, undefined);
});

test('mergeWorkCommitments and splitPersonalItems deduplicate by normalized title and strip PR noise', () => {
  const now = new Date('2026-12-15T10:00:00Z').getTime();
  const merged = mergeWorkCommitments(
    [
      {
        id: 'com:1',
        title: 'Lanka trip: Set work out-of-office & finish team handover',
        source: 'Reminder',
        timeline: 'Due 16 Dec',
        timelineKind: 'soon',
        prefill: 'Review',
        ts: now / 1000 + 3600,
      },
      {
        id: 'com:1-dup',
        title: 'Lanka trip — Set work out-of-office & finish team handover!',
        source: 'Slack',
        timeline: 'Due 16 Dec',
        timelineKind: 'soon',
        prefill: 'Review',
        ts: now / 1000 + 3600,
      },
    ],
    [
      {
        id: 'sess-dup',
        title: 'Lanka trip: Set work out-of-office & finish team handover',
        status: 'running',
        mtime: now / 1000,
      },
    ],
    now,
  );
  assert.equal(merged.length, 1);

  const personal = splitPersonalItems(
    {
      overdue: [
        {
          id: 'due:1',
          source: 'Due',
          title: 'Renew passport',
          age: 'Overdue · 14 Dec',
          kind: 'due',
          overdue: true,
          prefill: 'Review',
          ts: now / 1000 - 3600,
        },
      ],
      needsMe: [
        {
          id: 'due:2',
          source: 'Due',
          title: 'Renew passport!',
          age: '18:00',
          kind: 'due',
          overdue: false,
          prefill: 'Review',
          ts: now / 1000 + 3600,
        },
      ],
    },
    [],
    now,
  );
  assert.equal(personal.overdue.length, 1);
  assert.equal(personal.needsMe.length, 0);
});

test('sessionMatchesScope allowlists work sessions and keeps shopping/meta chats out of Work and Personal Today cards', () => {
  const nowMs = new Date('2026-12-15T10:30:00Z').getTime();
  const baseTs = Math.floor(nowMs / 1000);
  const sessions = [
    { id: 's-water', title: 'Amazon Lanka empty 1.5L water bottles search', lastPrompt: 'Find empty 1.5L water bottles on Amazon Lanka', status: 'running', mtime: baseTs - 30 },
    { id: 's-meta', title: 'Relay homepage redesign mockups', lastPrompt: 'Update aside-relay homepage mockups', status: 'running', mtime: baseTs - 60 },
    { id: 's-arbitrary', title: 'Random brainstorming chat', lastPrompt: 'Help me compare two ideas', status: 'waiting', mtime: baseTs - 90 },
    { id: 's-1on1', title: 'Prep 1:1 with Morgan', lastPrompt: 'Prep 1:1 with Morgan', status: 'waiting', mtime: baseTs - 120 },
    { id: 's-qe', title: 'ABC-5061 status check', lastPrompt: 'Check ABC-5061', status: 'running', mtime: baseTs - 150 },
    { id: 's-personal', title: 'Confirm taxi with Jordan', lastPrompt: 'Confirm Springfield taxi with Jordan', status: 'waiting', mtime: baseTs - 180 },
  ];

  const workNeeds = buildWorkNeedsYou(undefined, sessions, new Set(), nowMs);
  assert.deepEqual(
    workNeeds.map(item => item.sessionId),
    // s-qe is a Work chat but running, so it needs nothing from the user yet (rule d).
    ['s-1on1'],
  );

  const personalToday = buildPersonalToday(undefined, sessions, new Set(), nowMs);
  assert.deepEqual(
    personalToday.map(item => item.sessionId),
    ['s-personal', 's-water'],
  );
  assert.equal(personalToday.some(item => item.sessionId === 's-meta'), false);
});

test('Work Needs you lists only chats waiting on the user, never finished or running ones (rule d)', () => {
  const nowMs = new Date(2026, 11, 16, 17, 48, 0).getTime();
  const nowSec = Math.floor(nowMs / 1000);
  const sessions = [
    { id: 'retro', title: 'Aside Retro skill review', status: 'idle', statusLabel: 'Completed', unread: true, mtime: nowSec - 600 },
    { id: 'run', title: 'QE nightly triage', status: 'running', unread: true, mtime: nowSec - 60 },
    { id: 'wait', title: 'Approve the QE backlog cleanup', status: 'waiting', suspensionKind: 'approval', mtime: nowSec - 30 },
    { id: 'was-waiting', title: 'Deploy check', status: 'idle', unread: true, mtime: nowSec - 900 },
  ];
  const work = {
    followups: [],
    slackActions: [],
    commitments: [
      // Built while the chat still waited; the live list now says it finished.
      { id: 'aside:was-waiting', title: 'Deploy check', source: 'Chat', timeline: 'Needs reply', timelineKind: 'today', prefill: '', sessionId: 'was-waiting', ts: nowSec - 900 },
      // Paused follow-up queues still need the user whatever the chat status is.
      { id: 'followup:run', title: 'Follow-up paused: rerun', source: 'Chat', timeline: 'Paused', timelineKind: 'today', prefill: '', sessionId: 'run', ts: nowSec },
    ],
  };
  const items = buildWorkNeedsYou(work, sessions, new Set(), nowMs);
  assert.deepEqual(items.map(item => item.id), ['aside:wait', 'followup:run']);
});
