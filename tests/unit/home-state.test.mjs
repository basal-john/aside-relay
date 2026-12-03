import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { scheduledSet, readPlaybookSet, savePlaybookSet, liveAndReady, promptTitle } from '../../web/src/homeState.ts';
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
  assert.equal(tabDomain('https://example.atlassian.net/browse/QE-123'), 'JIRA');
  assert.equal(tabDomain('https://www.x.com/'), 'X.COM');
  assert.equal(tabDomain('about:blank'), 'TAB');
});
