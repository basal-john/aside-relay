import type { Locator, Page } from '@playwright/test';
import { expect, SESSION_A, SESSION_B, test, minimizeBrowserPreview, isPhoneLayout } from './fixture';

test.use({ serviceWorkers: 'block' });

const UNREAD_SESSION = 'sessioncharlie03';
const READ_SESSION = 'sessiondelta004';
const AGENT_ALPHA = 'agentalpha001';
const AGENT_BRAVO = 'agentbravo002';
const WEB_ACTION_TITLE = 'Read browser reference';
const WEB_PAGE_TITLE = 'Browser Reference';
const WEB_PAGE_URL = 'https://example.com/browser';

async function conversations(page: Page) {
  const open = page.getByRole('button', { name: 'Open conversations' });
  if (await open.isVisible()) await open.click();
  return page.getByRole('complementary', { name: 'Conversations' });
}

async function iconMetadata(section: Locator) {
  return section.locator('svg').first().evaluate(svg => {
    const path = svg.querySelector('path');
    const gradients = [...svg.querySelectorAll('linearGradient')];
    return {
      path: path?.getAttribute('d') ?? '',
      pathClass: path?.getAttribute('class') ?? '',
      fill: path?.getAttribute('fill') ?? '',
      colors: gradients.map(gradient => gradient.querySelector('stop')?.getAttribute('stop-color') ?? ''),
    };
  });
}

test('conversation status shows unread completed, prioritizes running, and leaves read completed clear', async ({ page, mockAside }) => {
  const unread = mockAside.sessions.find(session => session.id === UNREAD_SESSION)!;
  Object.assign(unread, { status: 'idle', statusLabel: 'Completed', unread: true, suspensionKind: undefined });
  const running = mockAside.sessions.find(session => session.id === SESSION_B)!;
  Object.assign(running, { status: 'running', statusLabel: 'Working', unread: true, suspensionKind: 'approval' });
  const read = mockAside.sessions.find(session => session.id === READ_SESSION)!;
  Object.assign(read, { status: 'idle', statusLabel: 'Completed', unread: false, suspensionKind: undefined });
  mockAside.running.add(SESSION_B);

  await page.goto('/');
  const sidebar = await conversations(page);
  const unreadRow = sidebar.locator(`button[data-session-id="${UNREAD_SESSION}"]`);
  const runningRow = sidebar.locator(`button[data-session-id="${SESSION_B}"]`);
  const readRow = sidebar.locator(`button[data-session-id="${READ_SESSION}"]`);

  const unreadStatus = unreadRow.getByRole('img', { name: 'Unread' });
  await expect(unreadStatus).toBeVisible();
  await expect(unreadRow.getByRole('img', { name: 'Running' })).toHaveCount(0);
  await expect.poll(() => unreadStatus.evaluate(status => {
    const dot = status.firstElementChild;
    if (!(dot instanceof HTMLElement)) return false;
    const probe = document.createElement('span');
    probe.style.backgroundColor = getComputedStyle(document.documentElement).getPropertyValue('--primary');
    document.body.append(probe);
    const matches = getComputedStyle(dot).backgroundColor === getComputedStyle(probe).backgroundColor;
    probe.remove();
    return matches;
  })).toBe(true);

  await expect(runningRow.getByRole('img', { name: 'Running' })).toBeVisible();
  await expect(runningRow.getByRole('img', { name: 'Unread' })).toHaveCount(0);
  await expect(runningRow.getByRole('img', { name: 'Working' })).toHaveCount(0);

  await expect(readRow.getByRole('img', { name: /Running|Unread|Needs attention|Task failed/ })).toHaveCount(0);
  await expect(unreadRow).toHaveAttribute('data-unread', 'true');
  await expect(readRow).not.toHaveAttribute('data-unread', 'true');
});

test('unread completed chats stay high-contrast and visually distinct from read chats even with a low-contrast custom accent', async ({ page, mockAside }) => {
  await page.addInitScript(() => {
    localStorage.setItem('asideTheme', 'dark');
    localStorage.setItem('asideRelayAppearance', JSON.stringify({ darkPreset: 'codex-dark', accent: '#1e1b18' }));
  });
  const unread = mockAside.sessions.find(session => session.id === UNREAD_SESSION)!;
  Object.assign(unread, { status: 'idle', statusLabel: 'Completed', unread: true, suspensionKind: undefined });
  const read = mockAside.sessions.find(session => session.id === READ_SESSION)!;
  Object.assign(read, { status: 'idle', statusLabel: 'Completed', unread: false, suspensionKind: undefined });

  await page.goto('/');
  const sidebar = await conversations(page);
  const unreadRow = sidebar.locator(`button[data-session-id="${UNREAD_SESSION}"]`);
  const readRow = sidebar.locator(`button[data-session-id="${READ_SESSION}"]`);

  const unreadStyle = await unreadRow.evaluate((button, expectedTitle) => {
    const dot = button.querySelector('[aria-label="Unread"] > span') as HTMLElement | null;
    const title = [...button.querySelectorAll('span')].find(el => el.textContent === expectedTitle && el.children.length === 0) as HTMLElement | null;
    const time = button.querySelector('time') as HTMLElement | null;
    const sidebarBg = getComputedStyle(button.closest('aside')!).backgroundColor;
    const parse = (rgb: string) => (rgb.match(/\d+/g) ?? ['0', '0', '0']).slice(0, 3).map(Number);
    const lum = ([r, g, b]: number[]) => [r, g, b].map(v => {
      const n = v / 255;
      return n <= 0.04045 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    }).reduce((acc, v, i) => acc + v * [0.2126, 0.7152, 0.0722][i], 0);
    const contrast = (a: string, b: string) => {
      const l1 = lum(parse(a)), l2 = lum(parse(b));
      return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    };
    const dotColor = dot ? getComputedStyle(dot).backgroundColor : '';
    return {
      dotWidth: dot ? dot.getBoundingClientRect().width : 0,
      dotContrast: dot ? contrast(dotColor, sidebarBg) : 0,
      titleWeight: title ? Number(getComputedStyle(title).fontWeight) : 0,
      titleColor: title ? getComputedStyle(title).color : '',
      timeWeight: time ? Number(getComputedStyle(time).fontWeight) : 0,
    };
  }, unread.title);
  const readStyle = await readRow.evaluate((button, expectedTitle) => {
    const title = [...button.querySelectorAll('span')].find(el => el.textContent === expectedTitle && el.children.length === 0) as HTMLElement | null;
    const time = button.querySelector('time') as HTMLElement | null;
    return {
      titleWeight: title ? Number(getComputedStyle(title).fontWeight) : 0,
      titleColor: title ? getComputedStyle(title).color : '',
      timeWeight: time ? Number(getComputedStyle(time).fontWeight) : 0,
    };
  }, read.title);

  expect(unreadStyle.dotWidth).toBeGreaterThanOrEqual(8);
  expect(unreadStyle.dotContrast).toBeGreaterThanOrEqual(4.5);
  expect(unreadStyle.titleWeight).toBeGreaterThan(readStyle.titleWeight);
  expect(unreadStyle.titleColor).not.toBe(readStyle.titleColor);
  expect(unreadStyle.timeWeight).toBeGreaterThan(readStyle.timeWeight);
});

test('activity keeps distinct stable subagent identities and meaningful web, code, and file rows', async ({ page, mockAside }) => {
  mockAside.workspace = {
    status: 'running',
    children: [
      { id: AGENT_ALPHA, title: 'Compare sources', status: 'running' },
      { id: AGENT_BRAVO, title: 'Inspect markup', status: 'idle' },
    ],
    subagents: [
      { sessionId: AGENT_ALPHA, description: 'Compare sources', isRunning: true, model: { modelId: 'gpt-6.1-sol', thinkingLevel: 'high' } },
      { sessionId: AGENT_BRAVO, description: 'Inspect markup', isRunning: false, model: { modelId: 'gpt-6.1-sol', thinkingLevel: 'low' } },
    ],
    todos: [],
    outputs: [],
  };
  const now = Date.now();
  const calls = [
    { type: 'toolCall', id: 'call-agent-alpha', name: 'subagent', args: { action: 'spawn', description: 'Compare sources', session_id: AGENT_ALPHA } },
    { type: 'toolCall', id: 'call-agent-bravo', name: 'subagent', args: { action: 'spawn', description: 'Inspect markup', session_id: AGENT_BRAVO } },
    { type: 'toolCall', id: 'call-web', name: 'webfetch', args: { title: WEB_ACTION_TITLE, url: WEB_PAGE_URL } },
    { type: 'toolCall', id: 'call-code', name: 'repl', args: { title: 'Executed DOM probe', code: 'document.querySelector("main")' } },
    { type: 'toolCall', id: 'call-file', name: 'read_file', args: { path: `/Users/mj/.aside/u/0/sessions/2026_${SESSION_A}/src/activity.ts` } },
  ];
  const result = (seq: number, toolCallId: string, text: string) => Object.assign({
    seq,
    role: 'toolResult' as const,
    ts: now + seq,
    blocks: [{ type: 'text', text }],
  }, { toolCallId });
  mockAside.messages.set(SESSION_A, [
    { seq: 0, role: 'user', ts: now, blocks: [{ type: 'text', text: 'Run a mixed activity task' }] },
    { seq: 1, role: 'assistant', ts: now + 1, responseId: 'activity-response', model: 'gpt-6.1-sol', provider: 'openai-codex', blocks: calls },
    result(2, 'call-agent-alpha', `session_id: ${AGENT_ALPHA}\nmodel: gpt-6.1-sol · high`),
    result(3, 'call-agent-bravo', `session_id: ${AGENT_BRAVO}\nmodel: gpt-6.1-sol · low`),
    result(4, 'call-web', `→ ${WEB_PAGE_TITLE} (${WEB_PAGE_URL})`),
    result(5, 'call-code', 'DOM probe completed.'),
    result(6, 'call-file', 'export function Activity() {}'),
  ]);

  await page.goto(`/c/${SESSION_A}`);
  await minimizeBrowserPreview(page);
  await expect(page.getByRole('button', { name: 'Open agents, 1 active, 1 complete, 0 failed' })).toBeVisible();
  await expect(page.getByRole('tablist', { name: 'Turn view' })).toHaveCount(0);
  const activitySummary = page.getByText('Used subagents, browsed the web, ran actions +1 more', { exact: true });
  await activitySummary.click();

  const alpha = page.getByRole('region', { name: 'Compare sources' });
  const bravo = page.getByRole('region', { name: 'Inspect markup' });
  await expect(alpha).toBeVisible();
  await expect(bravo).toBeVisible();
  const firstAlpha = await iconMetadata(alpha);
  const firstBravo = await iconMetadata(bravo);
  expect(firstAlpha.path).toMatch(/^M6\.90986 2\.73871/);
  expect(firstBravo.path).toBe(firstAlpha.path);
  expect(firstAlpha.pathClass).toMatch(/^subagent-icon-/);
  expect(firstBravo.pathClass).toMatch(/^subagent-icon-/);
  expect(firstAlpha.fill).toMatch(/^url\(#subagent-light-/);
  expect(firstBravo.fill).toMatch(/^url\(#subagent-light-/);
  expect(firstAlpha.colors).toHaveLength(2);
  expect(firstBravo.colors).toHaveLength(2);
  expect(firstAlpha.colors[0]).not.toBe(firstBravo.colors[0]);

  await page.getByRole('button', { name: 'Open agents, 1 active, 1 complete, 0 failed' }).click();
  const agents = page.getByRole('dialog', { name: 'Agents' });
  const agentAlpha = agents.locator('article').filter({ hasText: 'Compare sources' });
  const agentBravo = agents.locator('article').filter({ hasText: 'Inspect markup' });
  await expect(agentAlpha).toBeVisible();
  await expect(agentBravo).toBeVisible();
  expect((await iconMetadata(agentAlpha)).colors).toEqual(firstAlpha.colors);
  expect((await iconMetadata(agentBravo)).colors).toEqual(firstBravo.colors);
  await agents.getByRole('button', { name: 'Close', exact: true }).click();

  const web = page.getByRole('region', { name: WEB_ACTION_TITLE });
  await expect(web.locator('svg').first()).toHaveClass(/lucide-globe/);
  await expect(web.getByRole('link', { name: new RegExp(WEB_PAGE_TITLE) })).toHaveAttribute('href', WEB_PAGE_URL);
  const code = page.getByRole('region', { name: 'Executed DOM probe' });
  await expect(code.locator('svg').first()).toHaveClass(/lucide-code-xml/);
  await code.getByText('Technical details', { exact: true }).click();
  await expect(code).toContainText('document.querySelector("main")');
  const file = page.getByRole('region', { name: 'Read file' });
  await expect(file.locator('svg').first()).toHaveClass(/lucide-file/);
  await expect(file.getByRole('link', { name: /2026_sessionalpha01 \/ src \/ activity\.ts/ })).toHaveAttribute('href', `/api/sessions/${SESSION_A}/file/src/activity.ts`);

  await activitySummary.click();
  await activitySummary.click();
  const secondAlpha = await iconMetadata(page.getByRole('region', { name: 'Compare sources' }));
  const secondBravo = await iconMetadata(page.getByRole('region', { name: 'Inspect markup' }));
  expect(secondAlpha.colors).toEqual(firstAlpha.colors);
  expect(secondBravo.colors).toEqual(firstBravo.colors);
  expect(secondAlpha.path).toBe(firstAlpha.path);
  expect(secondBravo.path).toBe(firstBravo.path);
  expect(secondAlpha.pathClass).toMatch(/^subagent-icon-/);
  expect(secondBravo.pathClass).toMatch(/^subagent-icon-/);
});

test('completed replies fold only trailing provenance and keep the full text selectable and copyable', async ({ page, mockAside }) => {
  const footer = '**10x:** Checked both outputs.\n\n**For Basal**\nDone: compared the outputs.\nKnow: both match.\nRemember: keep both files.\n\n**Checked:** both reports.\n\n**Sources:**\n\n- [Notes](https://example.com/notes)\n- `report.csv`\n\n**Skills:** review → files';
  const reply = '> Ready to share.\n\n[report.zip](outputs/report.zip) and [external.pdf](https://example.com/external.pdf)\n\n' + footer;
  mockAside.messages.set(SESSION_A, [
    { seq: 0, role: 'assistant', ts: Date.now(), blocks: [{ type: 'text', text: '```md\n**Skills:** example\n```\n\n**Sources:** an ordinary paragraph.\n\nMore discussion follows.' }] },
    { seq: 1, role: 'assistant', ts: Date.now(), blocks: [{ type: 'text', text: reply }] },
  ]);
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
    writeText: (text: string) => { sessionStorage.setItem('test-copy', text); return Promise.resolve(); },
  } }));
  await page.goto(`/c/${SESSION_A}`);
  await minimizeBrowserPreview(page);
  const title = page.locator('#header button[aria-haspopup="menu"]');
  if (await isPhoneLayout(page)) await expect(title).toHaveText('Alpha conversationGPT-6.1 Sol · High');
  else {
    await expect(title).toHaveText('Alpha conversation');
    const model = page.locator('#header').getByRole('button', { name: 'Model, GPT-6.1 Sol · High', exact: true });
    await expect(model).toHaveText('GPT-6.1 Sol · High');
    expect((await title.boundingBox())!.y).toBeLessThan((await model.boundingBox())!.y);
  }
  const response = page.locator('article[data-message-id="1"]');
  await expect(page.locator('article[data-message-id="0"] details')).toHaveCount(0);
  await expect(response.getByRole('link', { name: 'report.zip' })).toHaveAttribute('href', `/api/sessions/${SESSION_A}/file/outputs/report.zip`);
  await expect(response.getByRole('link', { name: 'report.zip' }).locator('svg')).toHaveCount(1);
  await expect(response.getByRole('link', { name: 'external.pdf' }).locator('svg')).toHaveCount(0);
  const summary = response.locator('summary');
  await expect(summary).toHaveText('2 sources · 2 skills · 10x');
  const fullFooter = response.locator('details > div');
  await expect(fullFooter).toBeHidden();
  await summary.click();
  expect(await fullFooter.textContent()).toBe(footer);
  await summary.click();
  await response.press('Shift+F10');
  await page.getByRole('menuitem', { name: 'Copy', exact: true }).click();
  expect(await page.evaluate(() => sessionStorage.getItem('test-copy'))).toBe(reply);
  await response.press('Shift+F10');
  await page.getByRole('menuitem', { name: 'Select text' }).click();
  await expect.poll(() => page.evaluate(() => window.getSelection()?.toString().trim())).toBe(reply);
});

test('settled thoughts and file changes move into the run log and 100x provenance stays in the answer', async ({ page, mockAside }) => {
  const ts = Date.now();
  const footer = '**10x:** Checked the changes.\n\n**100x:** Reused the test runner.';
  mockAside.messages.set(SESSION_A, [
    { seq: 0, role: 'user', ts, blocks: [{ type: 'text', text: 'Update the script' }] },
    { seq: 1, role: 'assistant', ts, blocks: [
      { type: 'thinking', text: '**Planning**\nCheck the script first.' },
      { type: 'toolCall', name: 'edit_file', args: { path: '/Users/test/.aside/u/0/sessions/fixture/script.py', old_string: 'old', new_string: 'new' } },
    ] },
    { seq: 2, role: 'assistant', ts, blocks: [{ type: 'text', text: 'Updated the script.\n\n' + footer }] },
  ]);
  await page.goto('/c/' + SESSION_A);
  await minimizeBrowserPreview(page);
  const answer = page.getByRole('tabpanel', { name: 'Answer' });
  const provenance = answer.locator('summary');
  await expect(provenance).toHaveText('100x');
  await provenance.click();
  expect(await answer.locator('details > div').textContent()).toBe(footer);
  await provenance.click();

  const runLogTab = page.getByRole('tab', { name: 'Run log (1)' });
  await runLogTab.click();
  const log = page.getByRole('tabpanel', { name: 'Run log (1)' });
  const thought = log.getByText('thought ▾', { exact: true });
  const activity = log.getByText('Edited a file', { exact: true });
  const diff = log.getByLabel('Diff for script.py, 1 added, 1 removed', { exact: true });
  await expect(answer).toBeHidden();
  await expect(thought).toBeVisible();
  await expect(activity).toBeVisible();
  await expect(diff).toBeVisible();
  expect((await thought.boundingBox())!.y).toBeLessThan((await diff.boundingBox())!.y);
  expect((await diff.boundingBox())!.y).toBeLessThan((await activity.boundingBox())!.y);
  await thought.click();
  await expect(page.getByText('Planning', { exact: true })).toBeVisible();
  await expect(page.getByText('**Planning**', { exact: false })).toHaveCount(0);
});

test('at 390px a long diff filename leaves room for large counts and changed lines keep their colors', async ({ page, mockAside }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const ts = Date.now();
  const file = 'annotated-platform-rollout-checklist-and-approval-artifact-for-phone-review.md';
  mockAside.messages.set(SESSION_A, [
    { seq: 0, role: 'user', ts, blocks: [{ type: 'text', text: 'Update the checklist' }] },
    { seq: 1, role: 'assistant', ts, blocks: [{ type: 'toolCall', name: 'edit_file', args: {
      path: '/Users/test/.aside/u/0/sessions/fixture/rollout-plans/verified/' + file,
      old_string: '-- removed line\n' + 'old\n'.repeat(499),
      new_string: '++ added line\n' + 'new\n'.repeat(999),
    } }] },
    { seq: 2, role: 'assistant', ts, blocks: [{ type: 'text', text: 'Updated the checklist.' }] },
  ]);
  await page.goto('/c/' + SESSION_A);
  await minimizeBrowserPreview(page);
  await page.getByRole('tab', { name: 'Run log (1)' }).click();
  const summary = page.getByLabel('Diff for ' + file + ', 1000 added, 500 removed', { exact: true });
  await expect(summary).toBeVisible();
  const fits = await summary.evaluate(element => {
    const rightEdge = element.getBoundingClientRect().right - Number.parseFloat(getComputedStyle(element).paddingRight);
    return element.lastElementChild!.getBoundingClientRect().right <= rightEdge + 1;
  });
  expect(fits).toBe(true);
  await summary.click();
  const preview = summary.locator('..').locator('pre');
  const header = preview.getByText('--- /Users/test/.aside/u/0/sessions/fixture/rollout-plans/verified/' + file, { exact: true });
  const colors = await Promise.all([header, preview.getByText('--- removed line', { exact: true }), preview.getByText('+++ added line', { exact: true })].map(
    line => line.evaluate(element => getComputedStyle(element).backgroundColor),
  ));
  expect(colors[0]).toBe('rgba(0, 0, 0, 0)');
  expect(new Set(colors).size).toBe(3);
});

test('streamed footers remain inline until the response is complete', async ({ page }) => {
  let stream: ((done: boolean) => void) | undefined;
  await page.routeWebSocket('**/ws', socket => {
    socket.send(JSON.stringify({ op: 'hello', running: [] }));
    stream = done => socket.send(JSON.stringify({
      op: 'msg.delta', sessionId: SESSION_A, runId: 'live-run', streamId: 'live-footer',
      responseId: 'live-response', revision: done ? 2 : 1, done,
      text: 'Ready.\n\n**Sources:** none, UNVERIFIED from memory.\n**Skills:** review',
    }));
  });
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByRole('article', { name: 'Response' })).toBeVisible();
  stream!(false);
  const live = page.locator('article[data-message-id="live-footer"]');
  const liveActions = live.locator('..').getByRole('group', { name: 'Response actions' });
  await expect(live).toHaveAttribute('aria-busy', 'true');
  await expect(live).toContainText('UNVERIFIED from memory.');
  await expect(live.locator('summary')).toHaveCount(0);
  await expect(liveActions).toHaveCount(0);
  stream!(true);
  await expect(live.locator('summary')).toHaveText('0 sources · 1 skill');
  await expect(liveActions.getByRole('button', { name: 'Side chat' })).toBeVisible();
});
