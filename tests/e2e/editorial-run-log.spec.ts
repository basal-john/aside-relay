import { expect, minimizeBrowserPreview, SESSION_A, test } from './fixture';

test.use({ serviceWorkers: 'block' });

test('a completed turn keeps recovered failures in a filterable run log', async ({ page, mockAside }) => {
  const ts = Date.now();
  const reply = 'The draft passed after retrying.\n\n**Skills:** review';
  const result = (seq: number, toolCallId: string, text: string, isError = false, mediaId?: string) => ({
    seq, ts, role: 'toolResult' as const, toolCallId, isError,
    blocks: [{ type: 'text', text }, ...(mediaId ? [{ type: 'image', mediaId }] : [])],
  });
  mockAside.messages.set(SESSION_A, [
    { seq: 0, ts, role: 'user', blocks: [{ type: 'text', text: 'Check the draft and update the report' }] },
    { seq: 1, ts, role: 'assistant', blocks: [
      { type: 'thinking', text: '**Draft review**\nValidate the revised draft.' },
      { type: 'toolCall', id: 'check-1', name: 'bash', args: { title: 'Validate draft', command: 'python3 /scripts/draft-check.py draft.txt' } },
      { type: 'toolCall', id: 'browser-1', name: 'browser_click', args: { title: 'Confirm preview', ref: 'b17', code: 'await page.getByText("Preview").click()' } },
      { type: 'toolCall', id: 'edit-1', name: 'edit_file', args: { path: '/drafts/report.md', old_string: 'Pending', new_string: 'Verified' } },
      { type: 'toolCall', id: 'check-2', name: 'bash', args: { command: 'python3 /scripts/verify-report.py report.md' } },
      { type: 'toolCall', id: 'read-1', name: 'read_file', args: { path: '/drafts/README.md' } },
    ] },
    result(2, 'check-1', 'draft-check.py exited with code 1\nMissing approval line.', true),
    result(3, 'browser-1', 'RefStaleError: preview refreshed\nReference expired.', true, 'preview-shot'),
    result(4, 'edit-1', 'Wrote report.md'),
    result(5, 'check-2', 'Validation passed'),
    result(6, 'read-1', 'Review checklist'),
    { seq: 7, ts, role: 'assistant', blocks: [{ type: 'text', text: reply }] },
  ]);
  await page.route('**/api/media/preview-shot', route => route.fulfill({
    contentType: 'image/svg+xml',
    body: '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="32"><rect width="48" height="32" fill="#222"/></svg>',
  }));
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText: async (text: string) => sessionStorage.setItem('test-copy', text) },
  }));
  await page.goto(`/c/${SESSION_A}`);
  await minimizeBrowserPreview(page);

  const tabs = page.getByRole('tablist', { name: 'Turn view' });
  const answerTab = tabs.getByRole('tab', { name: 'Answer' });
  const logTab = tabs.getByRole('tab', { name: 'Run log (5)' });
  const answer = page.getByRole('tabpanel', { name: 'Answer' });
  const log = page.getByRole('tabpanel', { name: 'Run log (5)' });
  await expect(answerTab).toHaveAttribute('aria-selected', 'true');
  await expect(logTab).toHaveAttribute('tabindex', '-1');
  await expect(answer).toContainText('The draft passed after retrying.');
  await expect(answer.locator('summary')).toHaveText('1 skill');
  await expect(log).toBeHidden();
  await expect(page.getByText(/Failed|RefStaleError|draft-check\.py|thought ▾|Ran commands/).filter({ visible: true })).toHaveCount(0);

  await answer.getByRole('group', { name: 'Response actions' }).getByRole('button', { name: 'Copy' }).click();
  await expect(page.getByText('Copied to clipboard', { exact: true })).toBeVisible();
  expect(await page.evaluate(() => sessionStorage.getItem('test-copy'))).toBe(reply);
  await answer.getByRole('article', { name: 'Response' }).press('Shift+F10');
  await expect(page.getByRole('menuitem', { name: 'Ask in side chat' })).toBeVisible();
  await page.keyboard.press('Escape');

  await answerTab.press('ArrowRight');
  await expect(logTab).toBeFocused();
  await expect(logTab).toHaveAttribute('aria-selected', 'true');
  await expect(answerTab).toHaveAttribute('tabindex', '-1');
  await expect(log).toBeVisible();
  const filters = log.getByRole('group', { name: 'Run log filters' });
  const all = filters.getByRole('button', { name: 'All (5)' });
  const retried = filters.getByRole('button', { name: 'Retried (2)' });
  const python = filters.getByRole('button', { name: 'Python (2)' });
  const steps = log.getByRole('list', { name: 'Run steps' });
  const rows = steps.getByRole('listitem');
  await expect(all).toHaveAttribute('aria-pressed', 'true');
  await expect(rows).toHaveCount(5);
  await expect(rows).toContainText(['Recovered', 'Recovered', 'Edited', 'Done', 'Done']);
  await expect(steps.getByText('draft-check.py draft.txt', { exact: true })).toBeVisible();
  const diff = steps.getByLabel('Diff for report.md, 1 added, 1 removed');
  await diff.click();
  await expect(steps.getByText('+Verified', { exact: true })).toBeVisible();

  await retried.click();
  await expect(retried).toHaveAttribute('aria-pressed', 'true');
  await expect(rows).toHaveText([/Recovered.*draft-check\.py/, /Recovered.*RefStaleError/]);
  await expect(diff).toHaveCount(0);
  await python.click();
  await expect(python).toHaveAttribute('aria-pressed', 'true');
  await expect(rows).toHaveText([/Recovered.*draft-check\.py/, /Done.*verify-report\.py/]);
  await all.click();
  await expect(rows).toHaveCount(5);
  await expect(log.getByText('Validate the revised draft.', { exact: false })).toBeHidden();
  await log.getByText('thought ▾', { exact: true }).click();
  await expect(log.getByText('Draft review', { exact: true })).toBeVisible();
  const activity = log.getByRole('group', { name: 'Tool activity' });
  const raw = activity.getByRole('region', { name: 'Confirm preview' });
  await expect(raw).toHaveCount(0);
  await activity.locator('summary').click();
  await expect(raw.getByRole('button', { name: 'View activity screenshot' })).toBeVisible();
  await raw.getByText('Technical details', { exact: true }).click();
  await expect(raw).toContainText('"ref": "b17"');
  await expect(raw).toContainText('await page.getByText("Preview").click()');
  await expect(raw).toContainText('Reference expired.');

  await logTab.press('Home');
  await expect(answerTab).toBeFocused();
  await expect(answer).toBeVisible();
  await expect(log).toBeHidden();
});

test('thinking-only replies have an unnumbered run log and prior tool-only turns stay separate', async ({ page, mockAside }) => {
  const ts = Date.now();
  mockAside.messages.set(SESSION_A, [
    { seq: 0, ts, role: 'user', blocks: [{ type: 'text', text: 'Read the report' }] },
    { seq: 1, ts, role: 'assistant', blocks: [{ type: 'toolCall', name: 'read_file', args: { path: '/drafts/report.md' } }] },
    { seq: 2, ts, role: 'user', blocks: [{ type: 'text', text: 'Summarize what to do' }] },
    { seq: 3, ts, role: 'assistant', blocks: [
      { type: 'thinking', text: '**Summary**\nConsider the remaining work.' },
      { type: 'text', text: 'Review the report.' },
    ] },
  ]);
  await page.goto(`/c/${SESSION_A}`);
  await minimizeBrowserPreview(page);
  await expect(page.getByText('Read a file', { exact: true })).toBeVisible();
  const answer = page.getByRole('tabpanel', { name: 'Answer' });
  await expect(answer).toContainText('Review the report.');
  await page.getByRole('tab', { name: 'Run log', exact: true }).click();
  const log = page.getByRole('tabpanel', { name: 'Run log' });
  await expect(log.getByRole('group', { name: 'Run log filters' })).toHaveCount(0);
  const thought = log.getByText('thought ▾', { exact: true });
  const pill = (await thought.boundingBox())!;
  expect(pill.height).toBeLessThanOrEqual(32);
  expect(pill.width).toBeGreaterThan(pill.height * 2);
  const target = thought.locator('..');
  expect((await target.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await target.click();
  await expect(log.getByText('Summary', { exact: true })).toBeVisible();
});

for (const state of ['running', 'stopped', 'errored']) {
  test(`a ${state} turn keeps its tool activity out of the recovered run log`, async ({ page, mockAside }) => {
    const ts = Date.now();
    const update = {
      seq: 2, ts, role: 'assistant' as const, isError: state === 'errored',
      stopReason: state === 'stopped' ? 'aborted' : undefined,
      blocks: [{ type: 'text', text: 'Draft validation in progress.' }],
    };
    mockAside.messages.set(SESSION_A, [
      { seq: 0, ts, role: 'user', blocks: [{ type: 'text', text: 'Validate draft' }] },
      { seq: 1, ts, role: 'assistant', blocks: [{ type: 'toolCall', id: 'check', name: 'bash', args: { command: 'python draft-check.py' } }] },
      update,
    ]);
    if (state === 'running') mockAside.running.add(SESSION_A);
    await page.goto(`/c/${SESSION_A}`);
    await minimizeBrowserPreview(page);
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Draft validation in progress.');
    await expect(page.getByRole('tablist', { name: 'Turn view' })).toHaveCount(0);
    if (state === 'running') await expect(page.getByRole('group', { name: 'Response actions' })).toHaveCount(0);
  });
}
