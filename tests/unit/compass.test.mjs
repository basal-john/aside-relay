import assert from 'node:assert/strict';
import test from 'node:test';
import {
  COMPASS_CHECKIN_PROMPT,
  COMPASS_OPEN_KEY,
  parseCompass,
  readCompassOpen,
  saveCompassOpen,
} from '../../web/src/compass.ts';
import { parseHomeSnapshot } from '../../web/src/homeState.ts';

const lankaEve = {
  title: 'Tonight',
  oneMove: { text: 'After the 19:00 shutdown the laptop goes in the bag. The evening is for Jordan and Leo.', gap: '' },
  lines: [
    'If something at home breaks, fix it. Everything else waits until 4 Jan.',
    'Pebble, pb and relay wait until you\'re back. Nothing is broken.',
    'An empty hour is fine. Let it stay empty.',
    'A fourth line never shows.',
  ],
  week: 'You haven\'t told me about this week yet.',
  checkIn: { label: 'How was today?', prompt: 'Who did I spend time with today? What pulled me away? What can wait until I\'m back?', skill: 'evening-checkin' },
  mode: 'lanka',
  reportedDays: 0,
  balance: [{ key: 'child', state: 'unknown' }],
};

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

test('parseCompass keeps title, one sentence, at most three lines and the week', () => {
  const parsed = parseCompass(lankaEve);
  assert.ok(parsed);
  assert.equal(parsed.title, 'Tonight');
  assert.equal(parsed.move, lankaEve.oneMove.text);
  assert.equal(parsed.lines.length, 3);
  assert.equal(parsed.week, 'You haven\'t told me about this week yet.');
  assert.equal(parsed.checkIn.label, 'How was today?');
  assert.match(parsed.checkIn.prompt, /What can wait until I'm back\?$/);
  assert.equal(parsed.mode, 'lanka');
  assert.equal(parsed.checkIn.skill, 'evening-checkin');
});

test('parseCompass only passes a plain skill name to the check-in', () => {
  const odd = parseCompass({ oneMove: { text: 'x' }, checkIn: { skill: '../../etc' } });
  assert.equal(odd.checkIn.skill, undefined);
});

test('parseCompass hides the card without a move and defaults the rest', () => {
  assert.equal(parseCompass(null), null);
  assert.equal(parseCompass({ oneMove: { text: '' } }), null);
  const bare = parseCompass({ oneMove: { text: 'A full day — being there is enough tonight.' } });
  assert.equal(bare.title, 'Tonight');
  assert.equal(bare.move, 'A full day, being there is enough tonight.');
  assert.deepEqual(bare.lines, []);
  assert.equal(bare.checkIn.prompt, COMPASS_CHECKIN_PROMPT);
});

test('open state is remembered for the calendar day and resets closed the next day', t => {
  const store = installStorage(t);
  const morning = new Date(2027, 11, 8, 8, 0);
  const evening = new Date(2027, 11, 8, 22, 0);
  const nextDay = new Date(2027, 11, 9, 7, 0);
  assert.equal(readCompassOpen(morning), false);
  saveCompassOpen(true, morning);
  assert.equal(readCompassOpen(evening), true);
  assert.equal(readCompassOpen(nextDay), false);
  saveCompassOpen(false, evening);
  assert.equal(readCompassOpen(evening), false);
  store.set(COMPASS_OPEN_KEY, '{not json');
  assert.equal(readCompassOpen(evening), false);
});

test('home snapshot parse carries the card on Personal only', () => {
  const snapshot = parseHomeSnapshot({
    version: 5,
    scopes: {
      work: { followups: [], commitments: [], slackActions: [], oneOnOnes: [], overdue: [], needsMe: [], todo: [], counts: {} },
      personal: { overdue: [], needsMe: [], todo: [], counts: {}, compass: lankaEve },
    },
  });
  assert.equal(snapshot.scopes.personal.compass.title, 'Tonight');
  assert.equal(snapshot.scopes.work.compass, undefined);
});
