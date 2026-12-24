import type { Locator } from '@playwright/test';
import { test, expect, SESSION_A, type MockAside } from './fixture';

declare const process: { env: Record<string, string | undefined> };

const themeText = { light: 'rgb(27, 25, 22)', dark: 'rgb(240, 235, 225)' };

async function expectProse(prose: Locator, color: string) {
  await expect(prose).toHaveCSS('color', color);
  await expect(prose).toHaveCSS('font-size', '16px');
  await expect(prose).toHaveCSS('font-weight', '400');
  await expect(prose).toHaveCSS('line-height', '25.6px');
}

async function expectRightMessage(message: Locator, color: string, replyLeft: number, right: number) {
  await expect(message).toHaveCSS('text-align', 'left');
  await expectProse(message, color);
  await expect(message).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
  await expect(message).toHaveCSS('border-top-width', '0px');
  await expect(message).toHaveCSS('border-left-width', '0px');
  const box = (await message.boundingBox())!;
  expect(box.x).toBeGreaterThan(replyLeft);
  expect(Math.abs(box.x + box.width - right)).toBeLessThanOrEqual(1);
  return box;
}

for (const theme of ['light', 'dark'] as const) {
  test(`grouped conversation and typing in ${theme} mode`, async ({ page, mockAside }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
    await page.addInitScript(value => localStorage.setItem('asideTheme', value), theme);
    mockAside.sessions[0].title = 'A picnic by the river';
    mockAside.sessions[0].status = 'running';
    mockAside.running.add(SESSION_A);
    mockAside.workspace = { status: 'running', agents: [], todos: [], outputs: [] };
    const lines = [
      { role: 'user', text: 'Picnic by the river tomorrow?' },
      { role: 'assistant', provider: 'claude-code', text: '```js\nconst picnic = [\'blanket\', \'thermos\'];\n```' },
      { role: 'assistant', provider: 'google', text: '| Forecast | Plan |\n| --- | --- |\n| Sunny | Riverside |' },
      { role: 'user', text: 'And if it rains?' },
      { role: 'assistant', provider: 'openai-codex', text: 'Take the picnic indoors.' },
    ] as const;
    mockAside.messages.set(SESSION_A, lines.map((line, seq) => ({
      ...line, seq, ts: Date.now() + seq, blocks: [{ type: 'text', text: line.text }],
    })));
    await page.goto(`/c/${SESSION_A}`);
    const history = page.getByRole('region', { name: 'Conversation', exact: true });
    const typing = history.getByRole('status', { name: 'Aside is typing…' });
    await expect(typing).toBeInViewport();
    const code = history.getByRole('region', { name: 'js code' });
    const table = history.getByRole('table');
    const codeWidth = (await code.boundingBox())!.width;
    const tableWidth = (await table.boundingBox())!.width;
    console.log(`390×844 ${theme} pre=${codeWidth} table=${tableWidth}`);
    expect(codeWidth).toBeGreaterThanOrEqual(330);
    await expect(history.getByText('Aside', { exact: true })).toHaveCount(2);
    const userHeaders = history.getByText('Basal', { exact: true }).locator('..');
    const userDots = userHeaders.locator('.user-dot');
    await expect(userHeaders).toHaveCount(2);
    await expect(typing.locator('.assistant-dot')).toHaveCount(0);
    await expect(history.locator('.assistant-dot')).toHaveCount(2);
    for (const provider of ['Claude', 'Gemini', 'ChatGPT']) {
      await expect(history.getByText(provider, { exact: true })).toBeInViewport();
    }
    await expect(history.getByText(lines[0].text)).toBeInViewport();
    const users = history.getByRole('article', { name: 'Your message' });
    const replies = history.getByRole('article', { name: 'Response' });
    await expect(replies.first()).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    const left = (await replies.first().boundingBox())!.x;
    expect(left).toBe(20);
    expect((await typing.getByText('Aside is typing', { exact: true }).boundingBox())!.x).toBe(left);
    expect((await table.boundingBox())!.x).toBe(left);
    expect(tableWidth).toBe(350);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    if (process.env.BUBBLE_SHOTS && testInfo.project.name === 'mobile-webkit') {
      await page.screenshot({ path: `${process.env.BUBBLE_SHOTS}/typing-continued-${theme}.png`, scale: 'css' });
    }

    for (const width of [390, 1440]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await expect(history.getByText('B', { exact: true })).toHaveCount(0);
      await expect(userDots).toHaveCount(2);
      await expect(users).toHaveCount(2);
      const replyBox = (await replies.first().boundingBox())!;
      const right = width === 390 ? 370 : replyBox.x + replyBox.width;
      await expectProse(replies.last().getByText(lines[4].text, { exact: true }), themeText[theme]);
      for (const [i, user] of (await users.all()).entries()) {
        const dot = userDots.nth(i);
        await expect(dot).toHaveCSS('background-color', themeText[theme]);
        const dotBox = (await dot.boundingBox())!;
        expect([dotBox.width, dotBox.height]).toEqual([6, 6]);
        expect(Math.abs(dotBox.x + dotBox.width - right)).toBeLessThanOrEqual(1);
        await expectRightMessage(user, themeText[theme], replyBox.x, right);
      }
    }
  });

  test(`long and short prompts hug the right edge on mobile in ${theme} mode`, async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.addInitScript(value => localStorage.setItem('asideTheme', value), theme);
    const longPrompt = [
      'Please review the mobile chat changes before I share the build. Open a conversation with a long prompt and check where each new line starts.',
      'Replay the send with docs/releases/mobile-quiet-chat-attachment-overflow-regression-acceptance.md attached so we can see how the filename wraps.',
      'Let me know which checks passed and include the commit SHA in your reply.',
    ].join('\n\n');
    const shortPrompt = 'Push it to fork.';
    const messages = mockAside.messages.get(SESSION_A)!;
    for (const [index, text] of [longPrompt, shortPrompt].entries()) {
      messages.push({ seq: index + 2, ts: Date.now() + index, role: 'user', blocks: [{ type: 'text', text }] });
    }

    await page.goto(`/c/${SESSION_A}`);
    const history = page.getByRole('region', { name: 'Conversation', exact: true });
    const reply = history.getByRole('article', { name: 'Response' });
    await expectProse(reply.locator('.markdown'), themeText[theme]);
    const replyBox = (await reply.boundingBox())!;
    const users = history.getByRole('article', { name: 'Your message' });
    const long = users.filter({ hasText: 'Please review the mobile chat changes' });
    await expectRightMessage(long, themeText[theme], replyBox.x, 370);
    expect(await long.textContent()).toBe(longPrompt);
    expect(await long.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);

    const short = users.filter({ hasText: shortPrompt });
    const shortBox = await expectRightMessage(short, themeText[theme], replyBox.x, 370);
    expect(shortBox.width).toBeLessThan(200);
  });
}

function appendToolActivity(mockAside: MockAside) {
  mockAside.messages.get(SESSION_A)!.push({
    seq: 2, role: 'assistant', ts: Date.now(),
    blocks: [{ type: 'toolCall', id: 'read-plan', name: 'read_file', args: { path: 'plan.md' } }],
  });
}

const activityTitle = 'Verifying BeamOS TestFlight status…';

/** Recreates the phone conversation with a tool call before Aside has written any text. */
function activityFirstConversation(mockAside: MockAside, includeReply = true) {
  const ts = Date.now();
  mockAside.sessions[0].title = 'BeamOS TestFlight';
  mockAside.sessions[0].status = 'running';
  mockAside.running.add(SESSION_A);
  mockAside.workspace = { status: 'running', agents: [], todos: [], outputs: [] };
  mockAside.messages.set(SESSION_A, [
    { seq: 0, ts, role: 'user', blocks: [{ type: 'text', text: 'Is the new BeamOS build ready?' }] },
    { seq: 1, ts, role: 'user', blocks: [{ type: 'text', text: 'Check TestFlight too.' }] },
    { seq: 2, ts, role: 'assistant', blocks: [{ type: 'toolCall', id: 'check-build', name: 'read_file', args: { title: activityTitle } }] },
  ]);
  if (includeReply) mockAside.messages.get(SESSION_A)!.push({
    seq: 3, ts, role: 'assistant', provider: 'claude-code',
    blocks: [{ type: 'text', text: 'The build is available in TestFlight.' }],
  });
}

test('one Basal header and consecutive user messages share the right edge', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  activityFirstConversation(mockAside);
  await page.goto(`/c/${SESSION_A}`);
  const history = page.getByRole('region', { name: 'Conversation', exact: true });
  const name = history.getByText('Basal', { exact: true });
  const dot = name.locator('..').locator('.user-dot');
  const messages = history.getByRole('article', { name: 'Your message' });
  await expect(name).toHaveCount(1);
  await expect(dot).toHaveCount(1);
  await expect(messages).toHaveCount(2);
  await expect(name).toBeInViewport();
  const nameBox = (await name.boundingBox())!;
  const dotBox = (await dot.boundingBox())!;
  const right = dotBox.x + dotBox.width;
  const centerOffset = (nameBox.y + nameBox.height / 2) - (dotBox.y + dotBox.height / 2);
  expect.soft(Math.abs(centerOffset)).toBeLessThanOrEqual(2);
  expect(nameBox.x + nameBox.width).toBeLessThan(dotBox.x);
  expect(Math.abs(right - 370)).toBeLessThanOrEqual(1);
  for (const message of await messages.all()) {
    const box = (await message.boundingBox())!;
    expect.soft(Math.abs(right - (box.x + box.width))).toBeLessThanOrEqual(1);
    expect(box.y).toBeGreaterThan(dotBox.y + dotBox.height);
  }
});

for (const theme of ['light', 'dark'] as const) {
  for (const width of [390, 1440]) {
    test(`a pending message keeps its styling and size when sent at ${width}px in ${theme} mode`, async ({ page, mockAside }) => {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.addInitScript(value => localStorage.setItem('asideTheme', value), theme);
      mockAside.pauseRuns = true;
      await page.goto(`/c/${SESSION_A}`);
      const history = page.getByRole('region', { name: 'Conversation', exact: true });
      const reply = history.getByRole('article', { name: 'Response' });
      await expectProse(reply.locator('.markdown'), themeText[theme]);
      const replyBox = (await reply.boundingBox())!;
      const right = width === 390 ? 370 : replyBox.x + replyBox.width;
      const prompt = 'Please check the release notes:\ndocs/releases/2026-12-08/mobile-quiet-chat-acceptance.md';
      await page.getByRole('textbox', { name: 'Message' }).fill(prompt);
      await page.getByRole('button', { name: 'Send message' }).click();

      const pending = history.getByRole('article', { name: 'Sending message' });
      await expect(pending).toContainText(prompt);
      const pendingBox = await expectRightMessage(pending, themeText[theme], replyBox.x, right);

      await expect.poll(() => mockAside.socketMessages.some(message => message.op === 'continue')).toBe(true);
      mockAside.releaseRun();
      await expect(pending).toHaveCount(0);
      const sent = history.getByRole('article', { name: 'Your message' }).last();
      await expect(sent).toContainText(prompt);
      const sentBox = await expectRightMessage(sent, themeText[theme], replyBox.x, right);
      expect([sentBox.x, sentBox.width, sentBox.height]).toEqual([pendingBox.x, pendingBox.width, pendingBox.height]);
    });
  }
}

for (const theme of ['light', 'dark'] as const) {
  test(`Aside header precedes opening activity in ${theme} mode`, async ({ page, mockAside }, testInfo) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.emulateMedia({ colorScheme: theme, reducedMotion: 'reduce' });
    await page.addInitScript(value => localStorage.setItem('asideTheme', value), theme);
    activityFirstConversation(mockAside);
    await page.goto(`/c/${SESSION_A}`);
    const history = page.getByRole('region', { name: 'Conversation', exact: true });
    const header = history.getByText('Aside', { exact: true });
    const activity = history.getByText(activityTitle, { exact: true });
    await expect(header).toHaveCount(1);
    await expect(activity).toBeInViewport();
    const headerBox = (await header.boundingBox())!;
    expect(headerBox.y + headerBox.height).toBeLessThan((await activity.boundingBox())!.y);
    await expect(history.getByText('Claude', { exact: true })).toHaveCount(1);
    await expect(history.getByText(/^(Aside|Claude|Verifying BeamOS TestFlight status…)$/)).toHaveText(['Aside', 'Claude', activityTitle]);
    await expect(history.getByRole('article', { name: 'Response' })).toBeInViewport();
    await expect(history.getByRole('status', { name: 'Aside is typing…' })).toBeInViewport();
    await expect(history.locator('.assistant-dot')).toHaveCount(1);
    await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    if (process.env.USER_HEADER_SHOTS && testInfo.project.name === 'mobile-webkit') {
      await page.screenshot({ path: `${process.env.USER_HEADER_SHOTS}/user-header-${theme}.png`, scale: 'css' });
    }
  });
}

for (const hasUser of [true, false]) {
  test(`activity followed by typing shares one assistant mark ${hasUser ? 'after Basal' : 'at the start of history'}`, async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    activityFirstConversation(mockAside, false);
    if (!hasUser) {
      const activity = mockAside.messages.get(SESSION_A)!.at(-1)!;
      mockAside.messages.set(SESSION_A, [{ ...activity, seq: 0 }]);
    }
    await page.goto(`/c/${SESSION_A}`);
    const history = page.getByRole('region', { name: 'Conversation', exact: true });
    const typing = history.getByRole('status', { name: 'Aside is typing…' });
    await expect(history.getByText(/^(Aside|GPT-6.1 Sol|Verifying BeamOS TestFlight status…)$/)).toHaveText(['Aside', 'GPT-6.1 Sol', activityTitle]);
    await expect(typing).toBeInViewport();
    await expect(typing.locator('.assistant-dot')).toHaveCount(0);
    await expect(history.locator('.assistant-dot')).toHaveCount(1);
  });
}

for (const messageCount of [0, 1]) {
  test(`typing shows Aside’s assistant mark after ${messageCount ? 'a user message' : 'an empty history'}`, async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    mockAside.messages.set(SESSION_A, mockAside.messages.get(SESSION_A)!.slice(0, messageCount));
    mockAside.running.add(SESSION_A);
    await page.goto(`/c/${SESSION_A}`);
    const history = page.getByRole('region', { name: 'Conversation', exact: true });
    await expect(history.getByRole('article', { name: 'Your message' })).toHaveCount(messageCount);
    const typing = history.getByRole('status', { name: 'Aside is typing…' });
    await expect(typing.locator('.assistant-dot')).toBeInViewport();
  });
}

test('typing after an Aside reply and tool activity skips the assistant mark', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  appendToolActivity(mockAside);
  mockAside.running.add(SESSION_A);
  await page.goto(`/c/${SESSION_A}`);
  const history = page.getByRole('region', { name: 'Conversation', exact: true });
  await expect(history.getByRole('article', { name: 'Response' })).toBeVisible();
  await expect(history.getByText('Read a file', { exact: true })).toBeVisible();
  const typing = history.getByRole('status', { name: 'Aside is typing…' });
  await expect(typing).toBeInViewport();
  await expect(typing.locator('.assistant-dot')).toHaveCount(0);
});

for (const [provider, label] of [['claude-code', 'Claude'], ['google', 'Gemini']] as const) {
  test(`tool activity between Claude and ${label} replies keeps one header and labels provider changes`, async ({ page, mockAside }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    const messages = mockAside.messages.get(SESSION_A)!;
    messages[1].provider = 'claude-code';
    delete messages[1].model;
    appendToolActivity(mockAside);
    messages.push({
      seq: 3, role: 'assistant', ts: Date.now(), provider,
      blocks: [{ type: 'text', text: 'The plan is ready.' }],
    });
    await page.goto(`/c/${SESSION_A}`);
    const history = page.getByRole('region', { name: 'Conversation', exact: true });
    await expect(history.getByRole('tab', { name: 'Answer' })).toHaveAttribute('aria-selected', 'true');
    await expect(history.getByRole('tab', { name: 'Run log (1)' })).toBeVisible();
    await expect(history.getByRole('article', { name: 'Response' })).toHaveCount(2);
    await expect(history.getByText('Aside', { exact: true })).toHaveCount(1);
    const labels = history.getByText(/^(Claude|Gemini)$/);
    await expect(labels).toHaveText(label === 'Claude' ? ['Claude'] : ['Claude', 'Gemini']);
  });
}

test('a chat photo survives a reload as a local 128 pixel avatar', async ({ page }) => {
  await page.goto('/settings');
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await settings.getByLabel('Chat photo').setInputFiles('web/icons/icon-512.png');
  await expect(settings.locator('img[src^="data:image/png;base64,"]')).toBeVisible();
  await page.goto(`/c/${SESSION_A}`);
  const header = page.locator('#messages').getByText('Basal', { exact: true }).locator('..');
  const photo = header.locator('img[src^="data:image/png;base64,"]');
  await expect(photo).toBeVisible();
  await expect(header.locator('.user-dot')).toHaveCount(0);
  expect(await photo.evaluate(async node => {
    const image = node as HTMLImageElement;
    await image.decode();
    return [image.naturalWidth, image.naturalHeight];
  })).toEqual([128, 128]);
});

test('a live reply uses the selected provider while history keeps its own', async ({ page }) => {
  let stream: (() => void) | undefined;
  await page.routeWebSocket('**/ws', socket => {
    socket.send(JSON.stringify({ op: 'hello', running: [] }));
    stream = () => socket.send(JSON.stringify({
      op: 'msg.delta', sessionId: SESSION_A, runId: 'live-run', streamId: 'live-reply',
      revision: 1, text: 'Still writing', done: false,
    }));
  });
  await page.goto(`/c/${SESSION_A}`);
  await page.getByRole('button', { name: 'Model, GPT-6.1 Sol · High', exact: true }).click();
  const models = page.getByRole('dialog', { name: 'Models' });
  await models.getByRole('region', { name: 'Favorites' }).getByRole('button', { name: /^Claude Opus 5\.6 Claude Code/ }).click();
  await models.getByRole('button', { name: 'Done', exact: true }).click();
  await expect(models).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Model, Claude Opus/ })).toBeVisible();
  stream!();
  const history = page.getByRole('region', { name: 'Conversation', exact: true });
  await expect(history.getByText('Still writing')).toBeVisible();
  const phone = await page.evaluate(() => matchMedia('(max-width: 820px)').matches);
  await expect(history.getByText(phone ? 'Claude Opus 5.6' : 'Claude', { exact: true })).toBeVisible();
  await expect(history.getByText(phone ? 'GPT-6.1 Sol' : 'ChatGPT', { exact: true })).toBeVisible();
  await expect(history.getByText('Aside', { exact: true })).toHaveCount(1);
});

test('draft cards fit the reply and still prefill the composer', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const draft = { subject: 'Picnic', body: 'Meet by the river.' };
  mockAside.messages.get(SESSION_A)!.push({
    seq: 2, role: 'assistant', ts: Date.now(), provider: 'aside',
    blocks: [{ type: 'text', text: ['```gmail-draft', JSON.stringify(draft), '```'].join('\n') }],
  });
  await page.goto(`/c/${SESSION_A}`);
  const card = page.getByRole('region', { name: 'Email draft' });
  await card.getByRole('button', { name: 'Show draft source' }).click();
  await expect(card.getByRole('region', { name: 'Draft source' })).toContainText(draft.subject);
  const buttons = card.locator('footer button');
  await expect(buttons).toHaveCount(4);
  expect(await buttons.evaluateAll(items => items.every(button => button.scrollWidth <= button.clientWidth + 1))).toBe(true);
  expect(await buttons.locator('svg').evaluateAll(icons => icons.map(icon => Math.round(icon.getBoundingClientRect().width)))).toEqual([16, 16, 16, 16]);
  await card.getByRole('button', { name: 'Edit', exact: true }).click();
  await expect(page.getByRole('textbox', { name: 'Message' })).toHaveValue('Change the draft: ');
});
