import './profile-fixture.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  SESSION_SCOPE_TERMS,
  sessionScopeTerms,
  classifySession,
  drawerHiddenKind,
  drawerUnreadCount,
  hiddenChatsLabel,
  isVisibleInDrawer,
  sessionMatchesScope,
  userWords,
} from '../../web/src/sessionScope.ts';
import { readFileSync } from 'node:fs';

const FIXTURE = JSON.parse(readFileSync(new URL('../fixtures/injected-prompts.json', import.meta.url), 'utf8'));

const chat = (title, extra = {}) => ({ title, lastPrompt: '', ...extra });
const ARLO_REVIEW = chat('Arlo year-end review status check');
const ARLO_ONE_ON_ONE = chat('Arlo one-on-one action items');
const NEUTRAL = chat('Voice: Open my calendar');
const LEO = chat("Message Leo's teacher about approved leave");
const JORDAN = chat('Confirm taxi with Jordan');

test('the two Arlo chats are work, the calendar voice chat is neutral, family chats are personal', () => {
  assert.equal(classifySession(ARLO_REVIEW), 'work');
  assert.equal(classifySession(ARLO_ONE_ON_ONE), 'work');
  assert.equal(classifySession(NEUTRAL), 'neutral');
  assert.equal(classifySession(LEO), 'personal');
  assert.equal(classifySession(JORDAN), 'personal');
});

test('every colleague name makes a chat work; family names never do', () => {
  for (const name of ['Arlo', 'Emil', 'Nolan', 'Selma', 'Sel', 'Felix', 'Mira', 'Morgan', 'Tony', 'Silas', 'Seth']) {
    assert.equal(classifySession(chat(`Notes for ${name}'s question`)), 'work', name);
  }
  for (const word of ['Slack thread recap', 'Jira cleanup', 'Review PR 412', 'Prep 1:1 agenda', 'HRTool absence request',
    'ABC weekly numbers', 'ABC-5061 status', 'Acme app crash', 'XYZ-11761 a11y']) {
    assert.equal(classifySession(chat(word)), 'work', word);
  }
  for (const name of ['Jordan', 'Leo', 'Remy', 'parents', 'Robin', 'Mom']) {
    assert.equal(classifySession(chat(`Call with ${name}`)), 'personal', name);
    // Family wins even next to a colleague or a work word.
    assert.equal(classifySession(chat(`Ask Morgan on Slack if ${name} can visit`)), 'personal', name);
  }
  const terms = sessionScopeTerms();
  assert.ok(terms.workPeople.includes('arlo'));
  assert.ok(!terms.workPeople.some(name => terms.personalPeople.includes(name)));
  // Nothing personal is built in: names come only from the profile.
  assert.deepEqual(SESSION_SCOPE_TERMS.workPeople, []);
  assert.deepEqual(SESSION_SCOPE_TERMS.workTicketPrefixes, []);
});

test('whole words only: names inside other words do not count', () => {
  assert.equal(classifySession(chat('Carlotta lasagna recipe')), 'personal'); // recipe, not "arlo"
  assert.equal(classifySession(chat('Practice prompts for the speech')), 'neutral'); // not "pr"
  assert.equal(classifySession(chat('Stonyfield fabcake options')), 'neutral'); // not "abc" or "tony"
  assert.equal(classifySession(chat('Pebble PR review')), 'personal'); // his own project
  assert.equal(classifySession(chat('aside-relay drawer fix PR')), 'personal');
});

test('the last prompt counts too', () => {
  assert.equal(classifySession(chat('Status check', { lastPrompt: 'What did Arlo say about the review?' })), 'work');
});

test('drawer: Personal hides work chats, Work hides personal chats, neutral stays in both', () => {
  const personal = { scope: 'personal' };
  const work = { scope: 'work' };
  assert.equal(isVisibleInDrawer(ARLO_REVIEW, personal), false);
  assert.equal(isVisibleInDrawer(ARLO_ONE_ON_ONE, personal), false);
  assert.equal(isVisibleInDrawer(ARLO_REVIEW, work), true);
  assert.equal(isVisibleInDrawer(ARLO_ONE_ON_ONE, work), true);
  assert.equal(isVisibleInDrawer(NEUTRAL, personal), true);
  assert.equal(isVisibleInDrawer(NEUTRAL, work), true);
  assert.equal(isVisibleInDrawer(LEO, personal), true);
  assert.equal(isVisibleInDrawer(LEO, work), false);
  assert.equal(isVisibleInDrawer({ ...LEO, isPinned: true }, work), true, 'pinned chats ignore the scope');
  assert.equal(isVisibleInDrawer(ARLO_REVIEW, {}), true, 'no scope (desktop sidebar): everything');
});

test('drawer while away: work chats are hidden in both scopes, pinned too; the rest is unchanged', () => {
  for (const scope of ['personal', 'work', undefined]) {
    const filter = { scope, workAway: true };
    assert.equal(isVisibleInDrawer(ARLO_REVIEW, filter), false, scope);
    assert.equal(isVisibleInDrawer({ ...ARLO_ONE_ON_ONE, isPinned: true }, filter), false, scope);
    assert.equal(isVisibleInDrawer(NEUTRAL, filter), true, scope);
  }
  assert.equal(isVisibleInDrawer(LEO, { scope: 'personal', workAway: true }), true);
});

test('the Chats badge counts only unread chats the drawer shows', () => {
  const sessions = [
    { ...ARLO_REVIEW, unread: true },
    { ...ARLO_ONE_ON_ONE, unread: true },
    { ...NEUTRAL, unread: true },
    { ...LEO, unread: true },
    { ...JORDAN, unread: false },
    { ...chat('Archived Leo chat'), unread: true, archived: true },
  ];
  assert.equal(drawerUnreadCount(sessions, { scope: 'personal' }), 2);
  assert.equal(drawerUnreadCount(sessions, { scope: 'work' }), 3);
  assert.equal(drawerUnreadCount(sessions, { scope: 'work', workAway: true }), 1);
  assert.equal(drawerUnreadCount(sessions, { scope: 'personal', workAway: true }), 2);
});

test('Home lists keep their strict allowlist', () => {
  assert.equal(sessionMatchesScope(ARLO_REVIEW, 'work'), true);
  assert.equal(sessionMatchesScope(NEUTRAL, 'work'), false);
  assert.equal(sessionMatchesScope(NEUTRAL, 'personal'), false);
  assert.equal(sessionMatchesScope(chat('Relay homepage redesign mockups'), 'personal'), false);
  assert.equal(sessionMatchesScope(JORDAN, 'personal'), true);
});

test('injected text in lastPrompt never decides the scope (real 16 Dec chats)', () => {
  for (const { title, oldLastPrompt, expectedPrompt, expectedKind } of FIXTURE.chats) {
    // Old bridges and cached lists still send the injected notice: the classifier ignores it.
    assert.equal(classifySession(chat(title, { lastPrompt: oldLastPrompt })), expectedKind, title);
    // New bridges send the user's words.
    assert.equal(classifySession(chat(title, { lastPrompt: expectedPrompt })), expectedKind, title);
  }
  const books = FIXTURE.chats.find(item => item.title.startsWith('Books like'));
  const attached = FIXTURE.chats.find(item => item.title === '첨부 이미지 확인 요청');
  for (const { title, oldLastPrompt } of [books, attached]) {
    assert.equal(isVisibleInDrawer(chat(title, { lastPrompt: oldLastPrompt }), { scope: 'work' }), true, title);
  }
});

test('userWords keeps only what the user typed', () => {
  for (const { text, expected } of FIXTURE.inlineWrappers) assert.equal(userWords(text), expected);
  assert.equal(userWords(FIXTURE.chats.find(item => item.title.startsWith('이미지 파일')).userMessage[1].content[0].text), 'Not seeing new chats here');
  assert.equal(userWords('Call Jordan about the Lanka trip'), 'Call Jordan about the Lanka trip');
  assert.equal(userWords(undefined), '');
});

test('the drawer names what its scope hides instead of hiding it silently', () => {
  const camera = chat('4K video conferencing camera from Lanka');
  const work = { scope: 'work' };
  assert.equal(drawerHiddenKind(camera, work), 'personal');
  assert.equal(drawerHiddenKind(NEUTRAL, work), undefined);
  assert.equal(hiddenChatsLabel([camera, NEUTRAL, ARLO_REVIEW], work), '1 personal chat hidden');
  assert.equal(hiddenChatsLabel([camera, LEO, JORDAN, NEUTRAL], work), '3 personal chats hidden');
  assert.equal(hiddenChatsLabel([ARLO_REVIEW, ARLO_ONE_ON_ONE], { scope: 'personal' }), '2 work chats hidden');
  assert.equal(hiddenChatsLabel([ARLO_REVIEW, LEO], { scope: 'work', workAway: true }), '2 chats hidden');
  assert.equal(hiddenChatsLabel([NEUTRAL, ARLO_REVIEW], work), undefined);
  assert.equal(hiddenChatsLabel([], work), undefined);
});

test('without a profile no name or ticket prefix decides the scope, and nothing crashes', async () => {
  const { setClientProfile, clientProfile } = await import('../../web/src/profile.ts');
  const saved = clientProfile();
  try {
    setClientProfile({}, { persist: false });
    assert.equal(classifySession(chat('Arlo year-end review status check')), 'work'); // "year-end review" is generic
    assert.equal(classifySession(chat('Notes for Arlo')), 'neutral');
    assert.equal(classifySession(chat('ABC-5061 status')), 'neutral');
    assert.equal(classifySession(chat('Call with Leo')), 'neutral');
    assert.equal(classifySession(chat('Call with my parents')), 'personal');
  } finally {
    setClientProfile(saved, { persist: false });
  }
});
