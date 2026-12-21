import { test, expect, SESSION_A, minimizeBrowserPreview } from './fixture';

test.use({ serviceWorkers: 'block' });

test('light usage details show the fill and elapsed-time marker against the panel', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('asideTheme', 'light'));
  await page.route('**/api/usage?*', route => route.fulfill({ json: {
    providerId: 'openai-codex', windows: [{
      kind: 'five_hour', label: '5h', usedPercent: 25, resetsAt: new Date(Date.now() + 2 * 3600_000).toISOString(),
    }],
  } }));
  await page.goto('/');
  await page.getByRole('button', { name: 'Usage, 25% 5h' }).click();
  const panel = page.getByRole('dialog', { name: 'Usage details' });
  const tick = panel.getByTitle(/of this window's time has gone/);
  await expect(panel).toHaveCSS('background-color', 'rgb(253, 252, 249)');
  await expect(tick).toHaveCSS('background-color', 'rgb(27, 25, 22)');
  expect(await tick.evaluate(marker => getComputedStyle(marker.previousElementSibling!).backgroundColor)).toBe('rgb(108, 102, 93)');
});

test('appearance responds immediately, persists fonts and colors and syncs the HTML preview', async ({ page, mockAside }) => {
  mockAside.messages.get(SESSION_A)!.push({ seq: 2, role: 'assistant', ts: Date.now(), responseId: 'appearance-visual', blocks: [{ type: 'text', text: '```visual\n<html><body><h1>Theme preview</h1></body></html>\n```' }] });
  await page.goto(`/c/${SESSION_A}`);
  await expect(page.getByTitle('HTML visual')).toBeVisible();
  await minimizeBrowserPreview(page);
  const drawer = page.getByRole('button', { name: 'Open conversations' });
  if (await drawer.isVisible()) await drawer.click();
  await page.getByRole('button', { name: /Settings/ }).click();
  const settings = page.getByRole('dialog', { name: 'Settings' });
  await expect(settings.getByLabel('Primary color', { exact: true })).toHaveValue('#1f5c43');
  await expect(settings.getByRole('button', { name: 'Primary color #1f5c43' })).toBeVisible();
  await settings.getByRole('radiogroup', { name: 'Theme mode' }).getByRole('radio', { name: 'Dark' }).click();
  await expect(settings.getByLabel('Primary color', { exact: true })).toHaveValue('#d9a052');
  await settings.getByLabel('Dark theme', { exact: true }).selectOption('dracula-dark');
  await settings.getByRole('button', { name: 'Primary color #f0b429', exact: true }).click();
  await settings.getByLabel('UI font', { exact: true }).selectOption('inter');
  await settings.getByLabel('Content font', { exact: true }).selectOption('noto-serif-kr');
  await settings.getByLabel('Code font', { exact: true }).selectOption('jetbrains-mono');
  await expect.poll(() => page.evaluate(() => document.querySelector('meta[name="theme-color"]')?.getAttribute('content'))).toBe('#282a36');
  await expect.poll(() => page.getByTitle('HTML visual').contentFrame().locator('h1').evaluate(element => getComputedStyle(element).fontFamily)).toContain('Noto Serif KR');
  await expect.poll(() => page.getByTitle('HTML visual').contentFrame().locator('html').evaluate(element => getComputedStyle(element).getPropertyValue('--primary').trim())).toBe('#f0b429');
  await expect.poll(() => page.evaluate(() => getComputedStyle(document.body).fontFamily)).toContain('Inter');
  await page.reload();
  await expect(settings.getByLabel('Dark theme', { exact: true })).toHaveValue('dracula-dark');
  await expect(settings.getByLabel('Code font', { exact: true })).toHaveValue('jetbrains-mono');
  await expect(settings.getByLabel('Primary color', { exact: true })).toHaveValue('#f0b429');
  await settings.getByRole('button', { name: 'Theme default', exact: true }).click();
  await expect(settings.getByLabel('Primary color', { exact: true })).toHaveValue('#ff79c6');
  await settings.getByLabel('Dark theme', { exact: true }).selectOption('relay');
  await settings.getByRole('radiogroup', { name: 'Theme mode' }).getByRole('radio', { name: 'System' }).click();
  await page.emulateMedia({ colorScheme: 'light' });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('Nocturne uses warm ink, paper and an amber Send button', async ({ page }, testInfo) => {
  await page.addInitScript(() => localStorage.setItem('asideTheme', 'dark'));
  await page.goto('/');
  const form = page.locator('#composer form');
  if (testInfo.project.name === 'mobile-webkit') {
    await expect(page.locator('[data-chat-view="start"]')).toHaveCSS('background-color', 'rgb(5, 5, 7)');
    await expect(form).toHaveCSS('background-color', 'rgb(19, 19, 22)');
    await page.getByRole('button', { name: 'Open conversations' }).click();
    await page.getByRole('dialog', { name: 'Conversation menu' }).getByRole('button', { name: 'Alpha conversation', exact: true }).click();
    await expect(page.getByRole('article', { name: 'Response' })).toContainText('Hello from the assistant.');
  }
  await expect(form).toHaveCSS('background-color', testInfo.project.name === 'mobile-webkit' ? 'rgb(38, 34, 29)' : 'rgb(30, 27, 24)');
  await expect(form).toHaveCSS('border-radius', '28px');
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(20, 18, 16)');
  if (testInfo.project.name === 'desktop-chromium') {
    await expect(page.getByRole('heading', { name: 'What can I help with?' })).toHaveCSS('color', 'rgb(240, 235, 225)');
    await expect(page.getByText('Tell me what you want me to get done.')).toHaveCSS('color', 'rgb(161, 153, 140)');
  }
  await expect(page.locator('#send')).toHaveCSS('background-color', 'rgb(44, 40, 34)');
  await page.getByRole('textbox', { name: 'Message' }).fill('Hello');
  await expect(page.locator('#send')).toHaveCSS('background-color', 'rgb(217, 160, 82)');
  await expect(page.locator('#send')).toHaveCSS('color', 'rgb(20, 18, 16)');
  await page.getByRole('button', { name: 'Add to message' }).click();
  const surface = page.getByRole('dialog', { name: 'Add to message' }).locator('[data-dialog-surface]');
  await expect(surface).toHaveCSS('background-color', 'rgb(28, 25, 22)');
  await expect(surface).toHaveCSS('border-top-color', 'rgba(240, 235, 225, 0.11)');
});
