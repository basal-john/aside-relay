import assert from 'node:assert/strict';
import test from 'node:test';
import {
  WORK_AWAY_WINDOW_KEY,
  berlinDay,
  dismissWelcomeBack,
  isWelcomeBackDismissed,
  isWorkAwayToday,
  parseWorkAway,
  parseWorkAwayWindow,
  rememberWorkAwayWindow,
} from '../../web/src/workAway.ts';
import { parseHomeSnapshot, readPlaybookSet, savePlaybookSet } from '../../web/src/homeState.ts';

export const AWAY = {
  state: 'away',
  date: '2027-12-10',
  from: '2027-12-10',
  until: '2028-01-04',
  headline: 'Work can wait until 4 Jan.',
  line: 'The team has it. Enjoy Galle with Jordan, Leo and your parents.',
  actions: [{ label: 'What happened at work today?', prompt: 'Give me a short summary of what happened at work today.' }],
};

const WINDOW = { from: '2027-12-10', until: '2028-01-04' };
const at = iso => new Date(iso);

function installStorage(t) {
  const store = new Map();
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    get: () => ({
      getItem: key => (store.has(key) ? store.get(key) : null),
      setItem: (key, value) => { store.set(key, String(value)); },
      removeItem: key => { store.delete(key); },
    }),
  });
  t.after(() => {
    if (descriptor) Object.defineProperty(globalThis, 'localStorage', descriptor);
    else delete globalThis.localStorage;
  });
  return store;
}

test('parseWorkAway keeps the away screen and drops anything unusable', () => {
  const away = parseWorkAway(AWAY);
  assert.equal(away.state, 'away');
  assert.equal(away.headline, 'Work can wait until 4 Jan.');
  assert.equal(away.actions.length, 1);
  assert.equal(parseWorkAway(null), null);
  assert.equal(parseWorkAway({ state: 'holiday', headline: 'x' }), null);
  assert.equal(parseWorkAway({ state: 'away' }), null);
  const many = parseWorkAway({ ...AWAY, actions: [...AWAY.actions, { label: 'b', prompt: 'b' }, { label: 'c', prompt: 'c' }, { label: '' }] });
  assert.equal(many.actions.length, 2);
});

test('home snapshot parse carries workAway and its window, null when Work is as usual', () => {
  const parsed = parseHomeSnapshot({ scopes: {}, workAway: AWAY, workAwayWindow: WINDOW });
  assert.equal(parsed.workAway.state, 'away');
  assert.deepEqual(parsed.workAwayWindow, WINDOW);
  assert.equal(parseHomeSnapshot({ scopes: {} }).workAway, null);
  assert.equal(parseHomeSnapshot({ scopes: {} }).workAwayWindow, null);
});

test('parseWorkAwayWindow accepts only ordered ISO days', () => {
  assert.deepEqual(parseWorkAwayWindow(WINDOW), WINDOW);
  assert.equal(parseWorkAwayWindow({ from: '2028-01-04', until: '2027-12-10' }), null);
  assert.equal(parseWorkAwayWindow({ from: '10 Dec', until: '2028-01-04' }), null);
  assert.equal(parseWorkAwayWindow(null), null);
});

test('berlinDay uses the Berlin calendar wherever the device is', () => {
  assert.equal(berlinDay(at('2027-12-09T22:59:00Z')), '2027-12-09'); // 23:59 Berlin
  assert.equal(berlinDay(at('2027-12-09T23:00:00Z')), '2027-12-10'); // 00:00 Berlin, 04:30 in Galle
});

test('first open on 10 Dec picks Personal before any snapshot loads, from the window saved earlier', t => {
  const store = installStorage(t);
  savePlaybookSet('Work'); // last choice was Work, and a Friday morning would normally open Work
  // 8 Dec: a snapshot already carried the upcoming window.
  rememberWorkAwayWindow(WINDOW);
  assert.equal(readPlaybookSet(at('2027-12-09T22:59:00Z')), 'Work');      // 9 Dec 23:59 Berlin
  assert.equal(readPlaybookSet(at('2027-12-09T23:00:00Z')), 'Personal');  // 10 Dec 00:00 Berlin
  assert.equal(readPlaybookSet(at('2027-12-10T09:00:00Z')), 'Personal');
  assert.equal(readPlaybookSet(at('2028-01-03T22:59:00Z')), 'Personal');  // 3 Jan 23:59 Berlin
  assert.equal(readPlaybookSet(at('2028-01-03T23:00:00Z')), 'Work');      // 4 Jan: back to normal
  assert.equal(isWorkAwayToday(at('2027-12-12T12:00:00Z')), true);
  rememberWorkAwayWindow(null);
  assert.equal(store.has(WORK_AWAY_WINDOW_KEY), false);
  assert.equal(readPlaybookSet(at('2027-12-10T09:00:00Z')), 'Work');
  store.set(WORK_AWAY_WINDOW_KEY, '{broken');
  assert.equal(isWorkAwayToday(at('2027-12-10T09:00:00Z')), false);
});

test('welcome back is dismissed for its own day only', t => {
  installStorage(t);
  const back = parseWorkAway({ ...AWAY, state: 'welcomeBack', date: '2028-01-04', headline: 'Welcome back.' });
  assert.equal(isWelcomeBackDismissed(back), false);
  dismissWelcomeBack(back);
  assert.equal(isWelcomeBackDismissed(back), true);
  assert.equal(isWelcomeBackDismissed({ ...back, date: '2028-01-05' }), false);
});
