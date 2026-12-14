import type { Page } from '@playwright/test';
import { test, expect, SESSION_A, SIDECHAT } from './fixture';

const SIDECHAT_COMMAND = `/api/native/sessions/${SESSION_A}/command`;
const SIDECHAT_MESSAGES = `/api/sessions/${SIDECHAT}/messages`;
const PASSAGE = 'Hello from the assistant.';

test.beforeEach(async ({ page }) => {
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByRole('article', { name: 'Response' })).toContainText(PASSAGE);
});

async function openMessageMenu(page: Page, label: 'Your message' | 'Response', longPress = false) {
  const message = page.getByRole('article', { name: label }).first();
  if (longPress) {
    const box = await message.boundingBox();
    if (!box) throw new Error('Message is not rendered.');
    const point = { clientX: box.x + box.width / 2, clientY: box.y + box.height / 2 };
    await message.dispatchEvent('pointerdown', { pointerType: 'touch', pointerId: 7, isPrimary: true, button: 0, ...point });
    const menu = page.getByRole('menu', { name: 'Message options' });
    await expect(menu).toBeVisible();
    await message.dispatchEvent('pointerup', { pointerType: 'touch', pointerId: 7, isPrimary: true, button: 0, ...point });
    await expect(menu).toBeVisible();
    return menu;
  }
  await message.focus();
  await message.press('Shift+F10');
  const menu = page.getByRole('menu', { name: 'Message options' });
  await expect(menu).toBeVisible();
  return menu;
}

test('long press menu remains open after release and edits a user message', async ({ page, mockAside }) => {
  const menu = await openMessageMenu(page, 'Your message', true);
  await menu.getByRole('menuitem', { name: 'Edit message' }).click();
  const dialog = page.getByRole('dialog', { name: 'Edit message' });
  await dialog.getByRole('textbox', { name: 'Message' }).fill('Edited user message');
  await dialog.getByRole('button', { name: 'Save' }).click();

  await expect(page.getByText('Message updated.')).toBeVisible();
  expect(mockAside.calls.some(call => call.path === `/api/native/sessions/${SESSION_A}/command` && Reflect.get(call.body as object, 'command') === 'edit-user-message' && Reflect.get(call.body as object, 'seq') === 0)).toBe(true);
});

test('assistant actions add context and navigate turns', async ({ page }) => {
  let menu = await openMessageMenu(page, 'Response');
  await menu.getByRole('menuitem', { name: 'Add to chat' }).click();
  await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue(/> Hello from the assistant\./);

  menu = await openMessageMenu(page, 'Response');
  await menu.getByRole('menuitem', { name: /Jump to turn/ }).click();
  await expect(page.getByRole('dialog', { name: 'Jump to turn' })).toBeVisible();
  await page.getByRole('button', { name: 'Hello Aside' }).click();
});

test('the anchored passage displays draft text and sends the original Markdown as context', async ({ page, mockAside }) => {
  const body = 'Keep Tuesday focused on web checks.';
  const quote = ['Proposed reply:', '```slack-draft', JSON.stringify({ kind: 'slack', body }), '```', 'Please review.'].join('\n');
  mockAside.messages.set(SESSION_A, [{ seq: 0, ts: Date.now(), role: 'assistant', blocks: [{ type: 'text', text: quote }] }]);
  await page.reload();
  await expect(page.getByRole('article', { name: 'Response' })).toContainText(body);
  await page.getByRole('button', { name: 'Side chat', exact: true }).click();
  const split = page.getByRole('dialog', { name: 'Ask in side chat' });
  const passage = split.getByRole('blockquote', { name: 'Anchored passage' });
  await expect(passage).toHaveText('Proposed reply:\n' + body + '\nPlease review.');
  await split.getByRole('textbox', { name: 'Side chat message' }).fill('Why Tuesday?');
  await split.getByRole('button', { name: 'Send', exact: true }).click();
  await expect.poll(() => mockAside.calls).toContainEqual({ method: 'POST', path: SIDECHAT_COMMAND, body: { command: 'sidechat', prompt: 'Why Tuesday?', quote } });
});

test('long press opens an unblurred side chat and the full thread opens only on request', async ({ page, mockAside }) => {
  const menu = await openMessageMenu(page, 'Response', true);
  await menu.getByRole('menuitem', { name: 'Ask in side chat' }).click();
  const split = page.getByRole('dialog', { name: 'Ask in side chat' });
  const composer = split.getByRole('textbox', { name: 'Side chat message' });
  const context = split.getByRole('region', { name: 'Anchored passage' });
  await expect(context.getByRole('blockquote')).toHaveText(PASSAGE, { useInnerText: true });
  await expect(context.getByText('Alpha conversation')).toBeVisible();
  await expect(composer).toBeFocused();
  await expect(context.getByRole('button', { name: 'Open full thread' })).toHaveCount(0);
  const layout = await split.evaluate(dialog => {
    const pane = dialog.querySelector('section')!;
    const backdrop = getComputedStyle(dialog, '::backdrop');
    return { ratio: pane.getBoundingClientRect().height / dialog.getBoundingClientRect().height, background: backdrop.backgroundColor, filter: backdrop.backdropFilter };
  });
  expect(layout.ratio).toBeCloseTo(0.3, 2);
  expect(layout.background).toBe('rgba(0, 0, 0, 0)');
  expect(layout.filter).toBe('none');

  const releasePost = mockAside.holdNextRequest('POST', SIDECHAT_COMMAND);
  const firstPoll = page.waitForRequest(request => request.method() === 'GET' && request.url().endsWith(SIDECHAT_MESSAGES));
  await composer.fill('Side question');
  try {
    await split.getByRole('button', { name: 'Send', exact: true }).click();
    await expect(split.getByRole('article', { name: 'Side chat question' })).toHaveText('Side question');
    await expect(split.getByRole('status')).toContainText('Waiting for a reply');
    await composer.press('Escape');
    await expect(split).toBeVisible();
    await expect(page).toHaveURL(`/c/${SESSION_A}`);
    await expect.poll(() => mockAside.calls).toContainEqual({ method: 'POST', path: SIDECHAT_COMMAND, body: { command: 'sidechat', prompt: 'Side question', quote: PASSAGE } });
  } finally { releasePost(); }
  const postedAt = Date.now();
  await firstPoll;
  expect(Date.now() - postedAt).toBeGreaterThanOrEqual(1100);
  const reply = split.getByRole('article', { name: 'Side chat reply' });
  await expect(reply).toContainText('Side answer.');
  await expect(split.getByRole('article', { name: 'Side chat question' })).toHaveCount(1);
  await expect(page).toHaveURL(`/c/${SESSION_A}`);
  await reply.getByRole('button', { name: 'Open full thread' }).click();
  await expect(page).toHaveURL(`/c/${SIDECHAT}`);
  await expect(split).toBeHidden();
  await expect(page.getByRole('article', { name: 'Response' })).toContainText('Side answer.');
});

test('direct side chat distinguishes a repeated follow-up from stale answers and appends the new reply', async ({ page, mockAside }) => {
  const mainDraft = page.getByRole('textbox', { name: 'Message', exact: true });
  await mainDraft.fill('Keep this draft.');
  await page.getByRole('button', { name: 'Side chat', exact: true }).click();
  const split = page.getByRole('dialog', { name: 'Ask in side chat' });
  const composer = split.getByRole('textbox', { name: 'Side chat message' });
  const send = split.getByRole('button', { name: 'Send', exact: true });
  const questions = split.getByRole('article', { name: 'Side chat question' });
  const replies = split.getByRole('article', { name: 'Side chat reply' });
  await composer.fill('Side question');
  await send.click();
  await expect(replies).toHaveCount(1);

  const original = [...mockAside.messages.get(SIDECHAT)!];
  let followUpPolls = 0;
  let answerReady = false;
  await page.route(url => url.pathname === SIDECHAT_MESSAGES && !url.search, route => {
    if (route.request().method() !== 'GET') return route.fallback();
    const poll = ++followUpPolls;
    const [question, answer] = original;
    const committed = [...original, { ...question, seq: 2 }];
    if (answerReady) committed.push({ ...answer, seq: 3, responseId: 'side-follow-up', blocks: [{ type: 'text', text: '**Follow-up** answer.' }] });
    const messages = poll === 2 || answerReady ? committed : original;
    return route.fulfill({ json: { sessionId: SIDECHAT, messages, offset: 0, nextSeq: messages.length, running: poll === 2 } });
  });
  await composer.fill('Side question');
  await composer.press('Control+Enter');
  await expect(questions).toHaveCount(2);
  await expect.poll(() => mockAside.calls).toContainEqual({ method: 'POST', path: SIDECHAT_MESSAGES, body: { prompt: 'Side question' } });
  await expect.poll(() => followUpPolls).toBeGreaterThanOrEqual(3);
  await expect(split.getByRole('status')).toContainText('Waiting for a reply');
  const retry = split.getByRole('button', { name: 'Retry updates' });
  await expect(retry).toBeVisible({ timeout: 10_000 });
  await expect(questions).toHaveCount(2);
  await expect(replies).toHaveCount(1);
  await composer.fill('Next question');
  await expect(send).toBeDisabled();
  answerReady = true;
  await retry.click();
  await expect(replies).toHaveCount(2, { timeout: 10_000 });
  await expect(send).toBeEnabled();
  await expect(replies.last().locator('strong')).toHaveText('Follow-up');
  await expect(page).toHaveURL(`/c/${SESSION_A}`);
  await replies.last().getByRole('button', { name: 'Insert into main draft' }).click();
  await expect(split).toBeHidden();
  await expect(mainDraft).toHaveValue('Keep this draft.\n\n**Follow-up** answer.');
  await expect(mainDraft).toBeFocused();
});

test('failed side chat send restores text and Escape aborts a pending poll', async ({ page, mockAside }) => {
  const trigger = page.getByRole('button', { name: 'Side chat', exact: true });
  await trigger.focus();
  await trigger.press('Enter');
  const split = page.getByRole('dialog', { name: 'Ask in side chat' });
  const composer = split.getByRole('textbox', { name: 'Side chat message' });
  const send = split.getByRole('button', { name: 'Send', exact: true });
  const releaseError = mockAside.holdNextRequest('POST', SIDECHAT_COMMAND, 503);
  await composer.fill('  Side question  ');
  await send.click();
  releaseError();
  await expect(split.getByRole('alert')).toHaveText('Could not start the side chat. Your message is still here.');
  await expect(composer).toHaveValue('  Side question  ');
  await expect(split.getByRole('article', { name: 'Side chat question' })).toHaveCount(0);

  const releasePoll = mockAside.holdNextRequest('GET', SIDECHAT_MESSAGES);
  const activePoll = page.waitForRequest(request => request.method() === 'GET' && request.url().endsWith(SIDECHAT_MESSAGES));
  try {
    await send.click();
    const pollRequest = await activePoll;
    const aborted = page.waitForEvent('requestfailed', { predicate: request => request === pollRequest });
    await composer.press('Escape');
    await expect(split).toBeHidden();
    await aborted;
    await expect(trigger).toBeFocused();
    await expect(page).toHaveURL(`/c/${SESSION_A}`);
  } finally { releasePoll(); }
});

test('a suspended side chat resumes updates with a normalized prompt and session file links', async ({ page }) => {
  let resumed = false;
  const question = { seq: 0, ts: Date.now(), role: 'user', blocks: [{ type: 'text', text: 'Read /api/upload/report.pdf' }] };
  const answer = { seq: 1, ts: Date.now(), role: 'assistant', blocks: [{ type: 'text', text: '[Report](report.pdf) and [source](https://example.com/)' }] };
  await page.route(url => url.pathname === SIDECHAT_MESSAGES, route => {
    const messages = resumed ? [question, answer] : [question];
    return route.fulfill({ json: { sessionId: SIDECHAT, messages, offset: 0, nextSeq: messages.length, running: false } });
  });
  await page.getByRole('button', { name: 'Side chat', exact: true }).click();
  const split = page.getByRole('dialog', { name: 'Ask in side chat' });
  await split.getByRole('textbox').fill('Read /Users/example/.aside/uploads/report.pdf');
  await split.getByRole('button', { name: 'Send', exact: true }).click();
  await expect(split.getByRole('article', { name: 'Side chat question' })).toHaveText('Read /api/upload/report.pdf');
  const retry = split.getByRole('button', { name: 'Retry updates' });
  await expect(retry).toBeVisible({ timeout: 15_000 });
  resumed = true;
  await retry.click();
  const report = split.getByRole('link', { name: 'Report' });
  await expect(report).toHaveAttribute('href', `/api/sessions/${SIDECHAT}/file/report.pdf`);
  await expect(split.getByRole('link', { name: 'source' })).toHaveAttribute('target', '_blank');
  await expect(page).toHaveURL(`/c/${SESSION_A}`);
});

for (const length of [403, 5003]) {
  test(`a completed ${length}-message side chat restores its question and accepts a follow-up`, async ({ page, mockAside }) => {
    const history = Array.from({ length }, (_, seq) => ({
      seq, role: seq === 0 ? 'user' : seq === length - 1 ? 'assistant' : 'toolResult',
      blocks: [{ type: 'text', text: seq === 0 ? 'Review the report' : seq === length - 1 ? 'Review complete.' : 'Checked' }],
    }));
    const tails: number[] = [];
    await page.route(url => url.pathname === SIDECHAT_MESSAGES, route => {
      if (route.request().method() !== 'GET') return route.fallback();
      const tail = Number(new URL(route.request().url()).searchParams.get('tail') || 400);
      tails.push(tail);
      const messages = history.slice(-tail);
      return route.fulfill({ json: { sessionId: SIDECHAT, messages, offset: 0, nextSeq: length, running: false } });
    });
    await page.getByRole('button', { name: 'Side chat', exact: true }).click();
    const split = page.getByRole('dialog', { name: 'Ask in side chat' });
    const composer = split.getByRole('textbox');
    const send = split.getByRole('button', { name: 'Send', exact: true });
    await composer.fill('Review the report');
    await send.click();
    await expect(split.getByRole('article', { name: 'Side chat reply' })).toHaveText(/Review complete\./);
    await expect(split.getByRole('article', { name: 'Side chat question' })).toHaveText('Review the report');
    expect(tails).toEqual([400, Math.min(5000, length)]);
    await composer.fill('What next?');
    await send.click();
    await expect.poll(() => mockAside.calls).toContainEqual({ method: 'POST', path: SIDECHAT_MESSAGES, body: { prompt: 'What next?' } });
  });
}
