import assert from 'node:assert/strict';
import test from 'node:test';
import {
  PRESENT_QUOTES,
  dailyPresentQuote,
  formatQuoteAttribution,
  localDayOfYear,
} from '../../web/src/dailyQuotes.ts';
import {
  buildPersonalFlatActions,
  buildPersonalHeroModel,
  buildWorkFlatActions,
  buildWorkHeroModel,
  formatCompactDateLabel,
  formatCountdown,
  formatTravelLeg,
  isTravelLegItem,
} from '../../web/src/heroRail.ts';
import { buildPersonalToday, buildWorkNeedsYou, parseHomeSnapshot } from '../../web/src/homeState.ts';

test('daily present-moment quote pool has verified short quotes, required Stoics, and zero em-dashes', () => {
  assert.ok(PRESENT_QUOTES.length >= 30 && PRESENT_QUOTES.length <= 60);
  const texts = PRESENT_QUOTES.map(q => q.text);
  assert.ok(texts.includes('Each of us lives only now, this brief instant.'));
  assert.ok(texts.includes('Confine yourself to the present.'));
  assert.ok(texts.includes('The present alone can make no man wretched.'));
  const authors = new Set(PRESENT_QUOTES.map(q => q.author));
  for (const required of ['Marcus Aurelius', 'Seneca', 'Thich Nhat Hanh', 'Epictetus']) {
    assert.ok(authors.has(required), `missing author ${required}`);
  }
  for (const quote of PRESENT_QUOTES) {
    assert.ok(quote.text.length >= 15 && quote.text.length <= 130, `unexpected quote length: ${quote.text}`);
    assert.ok(!quote.text.includes('—'), `em-dash in quote: ${quote.text}`);
    assert.ok(!formatQuoteAttribution(quote).includes('—'));
  }
});

test('dailyPresentQuote is deterministic within a local day and advances each morning across DST', () => {
  const morning = new Date(2026, 11, 17, 6, 15, 0);
  const night = new Date(2026, 11, 17, 23, 55, 0);
  const nextMorning = new Date(2026, 11, 18, 6, 0, 0);

  assert.equal(localDayOfYear(morning), localDayOfYear(night));
  assert.equal(localDayOfYear(nextMorning), localDayOfYear(morning) + 1);
  assert.deepEqual(dailyPresentQuote(morning), dailyPresentQuote(night));
  assert.notDeepEqual(dailyPresentQuote(morning), dailyPresentQuote(nextMorning));

  // Verify DST spring-forward and fall-back days remain strictly sequential
  const beforeSpring = new Date(2026, 2, 28, 12, 0, 0);
  const afterSpring = new Date(2026, 2, 29, 12, 0, 0);
  assert.equal(localDayOfYear(afterSpring) - localDayOfYear(beforeSpring), 1);

  const beforeFall = new Date(2026, 9, 24, 12, 0, 0);
  const afterFall = new Date(2026, 9, 25, 12, 0, 0);
  assert.equal(localDayOfYear(afterFall) - localDayOfYear(beforeFall), 1);

  // ISO date string input matches local Date
  assert.deepEqual(dailyPresentQuote('2026-12-17'), dailyPresentQuote(morning));
});

test('formatCompactDateLabel and formatCountdown produce tabular Hero Rail labels', () => {
  assert.equal(formatCompactDateLabel('Thursday, Dec 17'), 'Thu, Dec 17');
  assert.equal(formatCompactDateLabel('Tuesday, Dec 15'), 'Tue, Dec 15');
  assert.equal(formatCompactDateLabel('Sat, Dec 19'), 'Sat, Dec 19');
  assert.equal(formatCompactDateLabel('', '2026-12-17'), 'Thu, Dec 17');

  const nowMs = new Date(2026, 11, 17, 10, 0, 0).getTime();
  const nowSec = Math.floor(nowMs / 1000);
  assert.equal(formatCountdown(nowSec + 40 * 60, nowMs), 'In 40m');
  assert.equal(formatCountdown(nowSec + 19 * 3600, nowMs), 'In 19h');
  assert.equal(formatCountdown(nowSec + 80 * 60, nowMs), 'In 1h 20m');
  assert.equal(formatCountdown(nowSec, nowMs), 'Now');
});

test('Personal Travel Day detects 3-leg itinerary, surfaces Singtel SIM + Insure24 checks, and separates non-trip items', () => {
  const nowMs = new Date(2026, 11, 17, 11, 0, 0).getTime();
  const nowSec = Math.floor(nowMs / 1000);
  const snapshot = parseHomeSnapshot({
    version: 5,
    date: '2026-12-17',
    dateLabel: 'Thursday, Dec 17',
    scopes: {
      personal: {
        overdue: [],
        needsMe: [
          {
            id: 'dec:singtel',
            source: 'Decision',
            title: 'Singtel short-term mobile plan recommendation',
            displayTitle: 'Check Singtel SIM validity and recharge for Singapore',
            displayMeta: 'Singtel Thanks',
            age: '4h',
            kind: 'decision',
            prefill: 'Check Singtel',
            ts: nowSec - 14400,
          },
          {
            id: 'proj:shutdown',
            source: 'Project',
            title: 'Home shutdown before 05:15 leave / 05:59 train',
            displayTitle: 'Home shutdown before 05:15 leave',
            displayMeta: 'Tonight',
            age: 'Tonight',
            kind: 'project',
            prefill: 'Home shutdown',
            ts: nowSec + 7200,
          },
        ],
        comingUp: [
          { id: 'cal:train', source: 'Calendar', title: 'Train to Frankfurt(M) Flughafen Fernbf', displayTitle: 'Take train to Frankfurt Airport', displayMeta: 'Tomorrow 05:59', age: 'Tomorrow · 05:59', kind: 'event', prefill: 'Train', ts: nowSec + 19 * 3600 },
          { id: 'cal:qr70', source: 'Calendar', title: 'Flight to Doha (QR 70)', displayTitle: 'Flight to Doha on Qatar Airways QR 70', displayMeta: 'Tomorrow 10:25', age: 'Tomorrow · 10:25', kind: 'event', prefill: 'QR 70', ts: nowSec + 23.5 * 3600 },
          { id: 'cal:qr944', source: 'Calendar', title: 'Flight to Singapore (QR 944)', displayTitle: 'Flight to Singapore on Qatar Airways QR 944', displayMeta: 'Tomorrow 19:05', age: 'Tomorrow · 19:05', kind: 'event', prefill: 'QR 944', ts: nowSec + 32 * 3600 },
          { id: 'cal:hofdienst', source: 'Calendar', title: '[Leo] Hofdienst (schoolyard duty), class 6a', displayTitle: 'Leo Hofdienst · class 6a', displayMeta: 'Sun 20 Dec', age: 'Sun 20 Dec', kind: 'event', allDay: true, prefill: 'Hofdienst', ts: nowSec + 72 * 3600 },
        ],
        mailWatch: [
          { id: 'mail:wgv1', source: 'Admin', title: 'Post von Ihrer Insure24 Versicherung (731920673)', displayTitle: 'Read new Insure24 insurance portal message', displayMeta: 'Today', age: 'Today', kind: 'mail', prefill: 'Insure24', ts: nowSec - 1800 },
        ],
        later: [
          { id: 'mail:wgv1', source: 'Admin', title: 'Post von Ihrer Insure24 Versicherung (731920673)', displayTitle: 'Read new Insure24 insurance portal message', displayMeta: 'Today', kind: 'mail', prefill: 'Insure24' },
          { id: 'mail:hm', source: 'Claim', title: 'Torn jacket claim', displayTitle: 'Torn jacket claim', displayMeta: '14 Dec', kind: 'mail', prefill: 'H&M' },
        ],
        activeProject: { title: 'Summer trip', badge: 'Summer trip · 1d', openCount: 12 },
        briefingLine: 'Summer trip starts tomorrow with the 05:59 train and flights to Singapore. Check Singtel SIM validity and your Insure24 portal messages before leaving.',
        todo: [],
        counts: {},
      },
    },
  });

  const personal = snapshot.scopes.personal;
  const todayItems = buildPersonalToday(personal, [], new Set(), nowMs);
  const comingUp = (personal.comingUp ?? []).map(item => ({
    ...item,
    displayTitle: item.displayTitle || item.title,
    displayMeta: item.displayMeta || item.age,
  }));

  // Prep task mentioning "05:59 train" is NOT classified as a travel leg
  assert.equal(isTravelLegItem(todayItems.find(i => i.id === 'proj:shutdown'), nowMs), false);
  assert.equal(formatTravelLeg(comingUp[0]).label, 'FRA Train');
  assert.equal(formatTravelLeg(comingUp[1]).label, 'DOH · QR 70');
  assert.equal(formatTravelLeg(comingUp[2]).label, 'SIN · QR 944');

  const model = buildPersonalHeroModel({
    todayItems,
    comingUp,
    later: personal.later ?? [],
    mailWatch: personal.mailWatch,
    activeProject: personal.activeProject,
    briefingLine: personal.briefingLine,
    quote: dailyPresentQuote('2026-12-17'),
    nowMs,
  });

  assert.equal(model.mode, 'travel');
  assert.equal(model.dayPrefix, 'Tomorrow');
  assert.equal(model.tripTitle, 'Summer trip');
  assert.equal(model.countdown, 'In 19h');
  assert.deepEqual(model.legs.map(l => [l.time, l.label]), [
    ['05:59', 'FRA Train'],
    ['10:25', 'DOH · QR 70'],
    ['19:05', 'SIN · QR 944'],
  ]);
  // Hero actions surface Singtel SIM + Insure24 portal check + Home shutdown
  assert.deepEqual(model.actions.map(a => a.id).sort(), ['dec:singtel', 'mail:wgv1', 'proj:shutdown']);
  // Non-trip upcoming keeps Leo Hofdienst with compact "Sun 20" meta
  assert.deepEqual(model.nonTripComingUp.map(i => [i.id, i.displayMeta]), [['cal:hofdienst', 'Sun 20']]);
  // Promoted Insure24 message is not duplicated in Later & admin
  assert.deepEqual(model.later.map(i => i.id), ['mail:hm']);
});

test('Personal Ordinary Day and Quiet Day adapt cleanly without empty Today boxes', () => {
  const nowMs = new Date(2026, 11, 15, 10, 0, 0).getTime();
  const quote = dailyPresentQuote('2026-12-15');

  const ordinary = buildPersonalHeroModel({
    todayItems: [
      { id: 'd1', source: 'Due', title: 'Send parcel return label', displayTitle: 'Send parcel return label', displayMeta: '10:00', age: '10:00', kind: 'due', prefill: 'Rug' },
    ],
    comingUp: [],
    later: [],
    quote,
    nowMs,
  });
  assert.equal(ordinary.mode, 'ordinary');
  assert.equal(ordinary.todayItems.length, 1);

  const quiet = buildPersonalHeroModel({
    todayItems: [],
    comingUp: [
      { id: 'c1', source: 'Calendar', title: 'Family lunch', displayTitle: 'Family lunch', displayMeta: 'Sun 12:30', age: 'Sun 12:30', kind: 'event', prefill: 'Lunch' },
    ],
    later: [],
    quote,
    nowMs,
  });
  assert.equal(quiet.mode, 'quiet');
  assert.deepEqual(quiet.quote, quote);
  assert.equal(quiet.comingUp.length, 1);
});

test('Work Hero model identifies Next up meeting + countdown and partitions actions, Waiting on team, and Later', () => {
  const nowMs = new Date(2026, 11, 17, 10, 20, 0).getTime();
  const nowSec = Math.floor(nowMs / 1000);
  const parsed = parseHomeSnapshot({
    version: 5,
    date: '2026-12-17',
    dateLabel: 'Thursday, Dec 17',
    scopes: {
      work: {
        followups: [
          { id: 'fu1', person: 'Arlo', summary: 'Year-end review', displayTitle: 'Check Arlo on year-end review', displayMeta: 'Arlo · Waiting', source: 'Slack', timing: 'Waiting', urgency: 'high', prefill: 'Arlo' },
        ],
        commitments: [
          { id: 'c1', title: 'Send Felix the handover', displayTitle: 'Send Felix the handover', displayMeta: '16:00', source: 'Huddle', timeline: 'Today', timelineKind: 'today', prefill: 'Felix', ts: nowSec + 5 * 3600 },
        ],
        comingUp: [
          { id: 'm1', source: 'Calendar', title: '1:1 with Morgan', displayTitle: '1:1 with Morgan', displayMeta: '11:00', age: '11:00', kind: 'event', prefill: '/one-on-one-prep Morgan', ts: nowSec + 40 * 60 },
          { id: 'm2', source: 'Calendar', title: 'QE Sprint Review', displayTitle: 'QE Sprint Review', displayMeta: '14:00', age: '14:00', kind: 'event', prefill: 'Sprint review', ts: nowSec + 220 * 60 },
          { id: 'm3', source: 'Calendar', title: 'Tech Management', displayTitle: 'Tech Management', displayMeta: '16:30', age: '16:30', kind: 'event', prefill: 'Tech mgmt', ts: nowSec + 370 * 60 },
        ],
        slackActions: [
          { id: 'sl1', source: 'Slack', title: 'Reply to Morgan on INC-242', displayTitle: 'Reply to Morgan on INC-242', displayMeta: '14m', age: '14m', kind: 'reply', prefill: 'Reply' },
        ],
        later: [
          { id: 'wl1', kind: 'commitment', title: 'Q1 brainstorm', displayTitle: 'Q1 brainstorm', displayMeta: 'Jan 2027', source: '1:1', prefill: 'Brainstorm' },
        ],
        slackMeta: { lastSweep: '17 Dec 10:00', openTodos: 2, cached: true },
        oneOnOnes: [],
        todo: [],
        counts: {},
      },
    },
  });

  const workScope = parsed.scopes.work;
  const workNeeds = buildWorkNeedsYou(workScope, [], new Set(), nowMs);
  const model = buildWorkHeroModel({
    scopeData: workScope,
    workNeedsYou: workNeeds,
    workLater: workScope.later ?? [],
    checkedIds: new Set(),
    nowMs,
  });

  assert.equal(model.meetingCount, 3);
  assert.equal(model.nextMeeting?.title, '1:1 with Morgan');
  assert.equal(model.nextMeeting?.countdown, 'In 40m');
  assert.deepEqual(model.heroActions.map(i => i.id), ['sl1', 'c1']);
  assert.deepEqual(model.waitingOnTeam.map(i => i.id), ['fu1']);
  assert.deepEqual(model.later.map(i => i.id), ['wl1']);
  assert.equal(model.slackTodoCount, 1);
});

test('Zero-count flat actions are hidden cleanly on both Personal and Work', () => {
  assert.deepEqual(buildPersonalFlatActions({ dueCount: 0, overdueCount: 0, mailActiveCount: 0 }), []);
  assert.deepEqual(
    buildPersonalFlatActions({ dueCount: 0, overdueCount: 0, mailActiveCount: 3 }).map(a => [a.title, a.meta]),
    [['Check mail', '3 active']],
  );
  assert.deepEqual(
    buildPersonalFlatActions({ dueCount: 2, overdueCount: 1, mailActiveCount: 2 }).map(a => [a.title, a.meta]),
    [['Run due items', '1 overdue'], ['Check mail', '2 active']],
  );

  assert.deepEqual(
    buildWorkFlatActions({ slackCount: 0 }).map(a => a.title),
    ['Check work mail'],
  );
  assert.deepEqual(
    buildWorkFlatActions({ slackCount: 3 }).map(a => [a.title, a.meta]),
    [['Slack to-dos', '3 open'], ['Check work mail', '']],
  );
});
